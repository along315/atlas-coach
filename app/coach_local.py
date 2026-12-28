"""本地题源的独立待审区，只有审核通过才会在正式题库中产生可组卷的记录。"""

import os
import re
import unicodedata
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .coach_sources import guard_catalog, sensitive
from .coach_store import Catalog, Source, SourceSubmission, now, uid
from .core import Actor, audit, db, require

router = APIRouter()
Database = Annotated[Session, Depends(db)]
Manager = Annotated[Actor, Depends(require("operator", "reviewer"))]
Reviewer = Annotated[Actor, Depends(require("reviewer"))]
Product = Annotated[str, StringConstraints(pattern=r"^[\w-]{1,100}$")]


class SubmissionInput(BaseModel):
    """仅接受题源材料及请求标识，店铺、提交人、审核状态和发布版本由服务端决定。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)
    product_id: Product
    source: str = Field(min_length=1, max_length=200)
    kind: Literal["article", "chunk"] = "article"
    scene: str = Field(min_length=1, max_length=100)
    confidence: float = Field(ge=0, le=1)
    question: str = Field(min_length=1, max_length=1000)
    body: str = Field(min_length=1, max_length=5000)
    request_id: str = Field(default_factory=uid, pattern=r"^[\w:-]{1,100}$")


class DecisionInput(BaseModel):
    """审核人只能提交当前版本、明确的通过或驳回决定和审核意见，不能替换送审原文。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    version: int = Field(ge=1, le=2_147_483_647)
    approved: bool
    reason: str = Field(min_length=1, max_length=500)


def validate_material(material: dict) -> None:
    """复核题源材料 material（dict）中的敏感内容及答案泄漏，正常返回 None，违规抛 HTTPException。"""
    public = [material[k] for k in ("source", "scene", "question", "product_id")]
    if any(sensitive(text) for text in [*public, material["body"]]):
        raise HTTPException(422, "题源中不能包含具体金额、联系方式或密钥")
    # 公开元数据及题干会在交卷前显示，不能借来源名称、标点或全角变体直接暴露回答。
    answer = re.sub(r"\W", "", unicodedata.normalize("NFKC", material["body"])).casefold()
    if not answer or any(answer in re.sub(r"\W", "", unicodedata.normalize("NFKC", text)).casefold()
                         for text in public):
        raise HTTPException(422, "请填写有效参考回答，并从题干和公开来源中移除完整答案")


def local_catalog(session: Session, me: Actor, product_id: str) -> Catalog:
    """为身份 me（Actor）的商品 product_id（str）获取本地目录，使用 session（Session），返回 Catalog，切库或并发初始化抛 409。"""
    catalog = session.get(Catalog, (me.shop_id, product_id))
    if catalog is None:
        catalog = Catalog(shop_id=me.shop_id, product_id=product_id, mode="local")
        session.add(catalog)
        try:
            session.flush()
        except IntegrityError as error:
            session.rollback()
            raise HTTPException(409, "题库已由其他人初始化，请刷新后重试") from error
    if catalog.mode != "local":
        raise HTTPException(409, "该商品正在使用对话数据工坊，请到来源端维护资料")
    return catalog


def submission_view(row: SourceSubmission) -> dict:
    """将授权后读取的送审记录 row（SourceSubmission）转换为管理页面字典，不含服务凭据，无预期异常。"""
    return {
        **row.material, "id": row.id, "status": row.status, "version": row.version,
        "author": row.author, "author_id": row.author_id, "created_at": row.created_at,
        "reviewer": row.reviewer, "reviewed_at": row.reviewed_at, "reason": row.reason,
        "source_id": row.source_id,
    }


@router.get("/sources/local")
def submissions(session: Database, me: Manager, product_id: Product,
                status: Literal["pending", "approved", "rejected"] | None = None,
                limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict:
    """按身份 me、商品 product_id、可选状态 status 和整数 limit、offset 分页，使用 session 返回送审记录字典，鉴权失败抛 403。"""
    filters = [SourceSubmission.shop_id == me.shop_id, SourceSubmission.product_id == product_id]
    if me.role == "operator":
        filters.append(SourceSubmission.author_id == me.user_id)
    if status:
        filters.append(SourceSubmission.status == status)
    rows = session.scalars(select(SourceSubmission).where(*filters)
                           .order_by(SourceSubmission.created_at.desc(), SourceSubmission.id.desc())
                           .offset(offset).limit(limit))
    total = session.scalar(select(func.count()).select_from(SourceSubmission).where(*filters))
    return {"items": [submission_view(row) for row in rows], "total": total}


@router.post("/sources/local", status_code=201)
def submit_source(body: SubmissionInput, session: Database, me: Manager) -> dict:
    """将管理者 me 的 body（SubmissionInput）用 session 送审，返回记录字典，敏感输入抛 422，冲突抛 409。"""
    material = body.model_dump(exclude={"request_id"})
    validate_material(material)
    existing = session.scalar(select(SourceSubmission).where(
        SourceSubmission.shop_id == me.shop_id, SourceSubmission.author_id == me.user_id,
        SourceSubmission.request_id == body.request_id,
    ))
    if existing:
        if existing.material != material:
            raise HTTPException(409, "请求标识已用于不同的送审内容")
        return submission_view(existing)
    catalog = local_catalog(session, me, body.product_id)
    # 待审内容不影响已入选的题源，取得目录锁防止切换为 P02，但不让在途组卷无故失效。
    guard_catalog(session, me, body.product_id, catalog.revision, False)
    row = SourceSubmission(id=uid(), shop_id=me.shop_id, product_id=body.product_id,
                           author_id=me.user_id, author=me.name, request_id=body.request_id, material=material)
    session.add(row)
    audit(session, me, "coach.sources.submit", row.id, {"kind": body.kind})
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(409, "同一请求正在处理，请刷新送审记录") from error
    return submission_view(row)


@router.post("/sources/local/{submission_id}/review")
def review_source(submission_id: str, body: DecisionInput, session: Database, me: Reviewer) -> dict:
    """在 session 由审核身份 me 按 submission_id（str）及 body（DecisionInput）作出决定，返回材料字典，越界、过期或违规抛 403、404、409 或 422。"""
    row = session.scalar(select(SourceSubmission).where(
        SourceSubmission.id == submission_id, SourceSubmission.shop_id == me.shop_id))
    if not row:
        raise HTTPException(404, "未找到本店送审记录")
    if (me.role != "admin" or os.getenv("ATLAS_ENV") == "production") and row.author_id == me.user_id:
        raise HTTPException(403, "请由另一位主管或管理员审核本人提交的题源")
    if row.version != body.version or row.status != "pending":
        raise HTTPException(409, "该记录已处理或版本已变更")
    if sensitive(body.reason) or sensitive(me.name):
        raise HTTPException(422, "请检查审核意见和审核人显示名称中的敏感内容")
    catalog = local_catalog(session, me, row.product_id)
    guard_catalog(session, me, row.product_id, catalog.revision, body.approved)
    source_id = uid() if body.approved else None
    stamp = now()
    status = "approved" if body.approved else "rejected"
    # 审核结论和正式题源共用一个事务。即使两个审核人同时提交，也只有一个能命中待审版本。
    resolved = session.execute(update(SourceSubmission).where(
        SourceSubmission.shop_id == me.shop_id, SourceSubmission.id == row.id,
        SourceSubmission.status == "pending", SourceSubmission.version == body.version,
    ).values(status=status, version=body.version + 1, reviewer_id=me.user_id, reviewer=me.name,
             reviewed_at=stamp, reason=body.reason, source_id=source_id))
    if resolved.rowcount != 1:
        raise HTTPException(409, "题源已由其他审核人处理")
    if body.approved:
        validate_material(row.material)
        session.add(Source(id=source_id, shop_id=me.shop_id, mode="local", article_id=row.id,
                           chunk_id=uid(), reviewer=me.name, published_at=stamp, version=1, **row.material))
    audit(session, me, "coach.sources.review", row.id, {"status": status, "source_id": source_id})
    session.commit()
    return submission_view(row)
