"""按批准版本维护语义索引，用本店目录修订号阻止迟到的嵌入覆盖已撤回资料。"""

import json
import math
import os
import re
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import and_, case, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .coach_ai import model_config
from .coach_sources import guard_catalog, sensitive
from .coach_store import Catalog, Source, SourceVector
from .core import Actor, audit, db, require

router = APIRouter()
Database = Annotated[Session, Depends(db)]
Reader = Annotated[Actor, Depends(require("operator", "agent", "reviewer"))]
Manager = Annotated[Actor, Depends(require("operator", "reviewer"))]
Product = Annotated[str, StringConstraints(pattern=r"^[\w-]{1,100}$")]
DIMENSION = 1024


class IndexInput(BaseModel):
    """限制显式建索引请求的商品和批量大小，模型地址、权限和来源只能由服务端选择。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    product_id: Product
    limit: int = Field(default=32, ge=1, le=128)


def production() -> bool:
    """识别正式环境。无参数，返回布尔值，无业务异常。"""
    return os.getenv("ATLAS_ENV") == "production"


def retrieval_mode() -> str:
    """按部署选择检索方式。无参数，返回模式字符串，非法配置抛 503。"""
    mode = os.getenv("COACH_RETRIEVAL_MODE", "semantic" if production() else "lexical")
    if mode not in {"semantic", "lexical"} or (production() and mode != "semantic"):
        raise HTTPException(503, "正式考核需要语义检索，请检查题库检索配置")
    return mode


def catalog_state(session: Session, shop: str, product: str) -> tuple[Catalog | None, bool]:
    """读取目录和数据用途。session 为会话，shop、product 为店铺和商品字符串，返回目录与样本标志，数据库异常透传。"""
    catalog = session.get(Catalog, (shop, product))
    if not catalog or catalog.mode != "local" or production():
        return catalog, False
    # 即使最后一条自有资料已撤回，也不能重新露出演示记录。
    first = session.scalar(select(Source.is_sample).where(
        Source.shop_id == shop, Source.product_id == product, Source.mode == "local"
    ).order_by(Source.is_sample.asc()).limit(1))
    return catalog, bool(first)


def pool_scope(shop: str, product: str, mode: str, sample: bool) -> list:
    """绑定可用题源。shop、product、mode 为店铺、商品与模式，sample 为样本标志，返回 SQL 条件列表，无业务异常。"""
    return [Source.shop_id == shop, Source.product_id == product, Source.mode == mode,
            Source.is_sample.is_(sample and not production()), Source.active.is_(True), Source.withdrawn.is_(False)]


@router.get("/products")
def products(session: Database, me: Reader, limit: int = Query(100, ge=1, le=200),
             offset: int = Query(0, ge=0)) -> dict:
    """分页发现商品。session 为会话，me 为登录身份，limit 与 offset 为分页整数，返回商品及可用题量字典，配置异常抛 503。"""
    scope = [Catalog.shop_id == me.shop_id]
    match = and_(Source.shop_id == Catalog.shop_id, Source.product_id == Catalog.product_id,
                 Source.mode == Catalog.mode)
    if production():
        match = and_(match, Source.is_sample.is_(False))
    real = func.sum(case((Source.is_sample.is_(False), 1), else_=0))
    active = and_(Source.active.is_(True), Source.withdrawn.is_(False))
    own_count = func.sum(case((and_(active, Source.is_sample.is_(False)), 1), else_=0))
    sample_count = func.sum(case((and_(active, Source.is_sample.is_(True)), 1), else_=0))
    visible = case((real > 0, own_count), else_=sample_count)
    # 使用窗口计数避免把所有商品编号加载到应用内，按同一目录决定样本与正式材料互斥。
    statement = select(Catalog.product_id, Catalog.mode, visible, real, func.count().over()).outerjoin(
        Source, match).where(*scope).group_by(Catalog.product_id, Catalog.mode)
    if me.role == "agent":
        statement = statement.having(visible > 0)
    rows = session.execute(statement.order_by(Catalog.product_id).limit(limit).offset(offset)).all()
    total = rows[0][4] if rows else 0
    if not rows and offset:
        head = session.execute(statement.limit(1)).first()
        total = head[4] if head else 0
    return {"items": [{"product_id": product, "mode": mode, "active": count,
                       "sample": bool(not own and count)} for product, mode, count, own, _ in rows],
            "total": total, "model_mode": model_config()[0], "retrieval_mode": retrieval_mode(),
            "production": production()}


def embedding_request(path: str, body: dict | None = None) -> dict:
    """请求指定部署的 Ollama。path 为固定接口字符串，body 为可选 POST 字典，返回响应字典，配置、超时或协议异常抛 HTTPException。"""
    base = os.getenv("COACH_EMBED_BASE_URL", os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")).rstrip("/")
    try:
        parts = urlsplit(base)
        if (not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or parts.path
                or not (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in
                                                    {"127.0.0.1", "localhost", "::1", "ollama"}))):
            raise ValueError
    except ValueError as error:
        raise HTTPException(503, "嵌入服务地址不满足隔离要求") from error
    try:
        with httpx.Client(timeout=httpx.Timeout(120, connect=5), trust_env=False, follow_redirects=False) as client:
            with client.stream("POST" if body else "GET", base + path, json=body) as response:
                if response.status_code != 200:
                    raise HTTPException(502, f"嵌入服务请求失败（HTTP {response.status_code}）")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > 6_000_000:
                        raise HTTPException(502, "嵌入服务响应过大")
                    raw.extend(chunk)
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ValueError
                return result
    except httpx.HTTPError as error:
        raise HTTPException(503, "嵌入服务暂时不可用，请稍后重试") from error
    except (ValueError, RecursionError) as error:
        raise HTTPException(502, "嵌入服务响应结构错误") from error


def embedding_key() -> str:
    """确认本地模型权重版本。无参数，返回名称与摘要组成的向量空间标识，未安装或不匹配时抛 HTTPException。"""
    model = os.getenv("COACH_EMBED_MODEL", "bge-m3:latest")
    if not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,120}", model) or model.endswith((":cloud", "-cloud")):
        raise HTTPException(503, "请配置已安装的本地嵌入模型")
    if ":" not in model:
        model += ":latest"
    available = embedding_request("/api/tags").get("models")
    if isinstance(available, list):
        for entry in available:
            if not isinstance(entry, dict) or entry.get("name") != model or entry.get("remote_host"):
                continue
            digest = entry.get("digest")
            if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
                return model + "@" + digest
    raise HTTPException(503, "未找到带权重摘要的嵌入模型，请核对模型部署")


def normalized_vector(values: object) -> list[float]:
    """校验并归一化 values 的 1024 个浮点分量，返回单位向量列表，结构、数值或范数无效抛 502。"""
    if (not isinstance(values, list) or len(values) != DIMENSION
            or any(type(v) not in (int, float) or not -1e10 < v < 1e10 for v in values)):
        raise HTTPException(502, "嵌入向量维度或分量无效")
    norm = math.hypot(*values)
    if norm < 1e-10:
        raise HTTPException(502, "嵌入向量范数为零")
    return [v / norm for v in values]


def embed(texts: list[str], model_key: str) -> list[list[float]]:
    """编码 texts 文本列表，model_key 为固定模型指纹，返回对应的单位向量列表，敏感、超量或模型漂移抛 HTTPException。"""
    if not texts or len(texts) > 128 or any(not text.strip() or sensitive(text) for text in texts):
        raise HTTPException(422, "请核对待编码材料的数量与敏感信息")
    model = model_key.split("@", 1)[0]
    payload = embedding_request("/api/embed", {"model": model, "input": texts, "truncate": False})
    vectors = payload.get("embeddings")
    if payload.get("model") != model or not isinstance(vectors, list) or len(vectors) != len(texts):
        raise HTTPException(502, "嵌入模型或返回数量与请求不一致")
    if embedding_key() != model_key:
        raise HTTPException(409, "嵌入模型已更换，请重新构建索引")
    return [normalized_vector(vector) for vector in vectors]


def vector_link(key: str):
    """为指定模型指纹 key（字符串）建立发布版本关联，返回 SQL 连接条件，无预期异常。"""
    return and_(SourceVector.source_id == Source.id, SourceVector.shop_id == Source.shop_id,
                SourceVector.product_id == Source.product_id, SourceVector.version == Source.version,
                SourceVector.model_key == key)


def counts(session: Session, scope: list, key: str) -> tuple[int, int]:
    """统计覆盖率。session 为会话，scope 为题源条件，key 为向量模型字符串，返回总数和就绪数，数据库异常透传。"""
    return tuple(session.execute(select(func.count(Source.id), func.count(SourceVector.source_id))
                                 .outerjoin(SourceVector, vector_link(key)).where(*scope)).one())


def index_result(session: Session, shop: str, product: str, key: str | None) -> dict:
    """读取进度。session 为会话，shop、product 为店铺和商品字符串，key 为可选模型指纹，返回索引进度字典，数据库异常透传。"""
    catalog, sample = catalog_state(session, shop, product)
    scope = pool_scope(shop, product, catalog.mode if catalog else "local", sample)
    total, indexed = counts(session, scope, key or "")
    return {"product_id": product, "mode": retrieval_mode(), "model": key.split("@")[0] if key else None,
            "dimensions": DIMENSION if key else None, "total": total, "indexed": indexed,
            "pending": total - indexed if key else 0, "sample": sample}


@router.get("/sources/index")
def index_status(product_id: Product, session: Database, me: Reader) -> dict:
    """读取当前商品索引。product_id 为商品编号，session 为会话，me 为身份，返回进度字典，配置或上游异常抛 HTTPException。"""
    return index_result(session, me.shop_id, product_id, embedding_key() if retrieval_mode() == "semantic" else None)


@router.post("/sources/index")
def build_index(body: IndexInput, session: Database, me: Manager) -> dict:
    """按缺失版本建立一批语义向量。body 为批量参数，session 为会话，me 为管理身份，返回进度，发布或权重变化、编码失败抛 HTTPException。"""
    if retrieval_mode() != "semantic":
        raise HTTPException(409, "当前部署使用词面检索，未启用语义索引")
    key = embedding_key()
    catalog, sample = catalog_state(session, me.shop_id, body.product_id)
    if not catalog:
        raise HTTPException(404, "请先发布该商品的题源")
    revision = catalog.revision
    scope = pool_scope(me.shop_id, body.product_id, catalog.mode, sample)
    rows = list(session.scalars(select(Source).outerjoin(SourceVector, vector_link(key)).where(
        *scope, SourceVector.source_id.is_(None)).order_by(Source.id).limit(body.limit)))
    if not rows:
        return index_result(session, me.shop_id, body.product_id, key) | {"processed": 0}
    session.commit()
    # 下游编码只需要审核场景和客户问法，参考答案与内部标识不参与向量构建。
    vectors = embed([row.scene + " " + row.question for row in rows], key)
    guard_catalog(session, me, body.product_id, revision, False)
    ids = [row.id for row in rows]
    # 同一行可能已经被另一请求完成，写入时重新检查版本，避免将迟到请求重复记账。
    pending = set(session.scalars(select(Source.id).outerjoin(SourceVector, vector_link(key)).where(
        *scope, Source.id.in_(ids), SourceVector.source_id.is_(None))))
    session.execute(delete(SourceVector).where(
        SourceVector.shop_id == me.shop_id, SourceVector.product_id == body.product_id,
        SourceVector.source_id.in_(pending)))
    for row, vector in zip(rows, vectors, strict=True):
        if row.id in pending:
            session.add(SourceVector(source_id=row.id, shop_id=me.shop_id, product_id=body.product_id,
                                     version=row.version, model_key=key, embedding=vector))
    audit(session, me, "coach.index.build", body.product_id, {"processed": len(pending), "revision": revision})
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(409, "题源索引已被另一请求更新，请刷新进度") from error
    return index_result(session, me.shop_id, body.product_id, key) | {"processed": len(pending)}
