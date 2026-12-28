"""销售题源导入与撤回控制。外部发布以 P02 的审核记录为准。"""

import os
import re
import unicodedata
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .coach_store import Catalog, Source, now
from .core import Actor, audit, peer

Key = Annotated[str, StringConstraints(pattern=r"^[\w:-][\w.:-]{0,149}$")]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
SENSITIVE = re.compile(
    r"(?:usd|cny|rmb|eur|gbp|美元|美金|人民币|[¥￥$€£])\s*\d|\d[\d.,]*\s*(?:美元|元|美金|usd|折)"
    r"|(?:价格|报价|原价|现价|底价|售价|金额)\s*[:：为是]?\s*\d"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:\d[ -]?){10,18}\d|(?:sk-|bearer\s+)[\w-]{8,}",
    re.IGNORECASE,
)


def sensitive(value: str) -> bool:
    """检查常见金额、联系方式和密钥。value 为文本，返回是否应阻断的布尔值，无业务异常。"""
    normalized = unicodedata.normalize("NFKC", value)
    return bool(SENSITIVE.search(normalized)) or "\x00" in normalized


class Publication(BaseModel):
    """约束 P02 已发布的联合文章和片段，忽略检索时附带的动态排名字段。"""

    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    id: Key
    article_id: Key | None = None
    source_version: Short | None = None
    chunk_id: Key
    chunk_text: Body | None = None
    version: int = Field(ge=1, le=2_147_483_647)
    product_id: Short
    question: Body
    text: Body
    recommended_reply: Body
    scene: str = Field(min_length=1, max_length=100)
    confidence: float = Field(ge=0, le=1)
    source: str = Field(min_length=1, max_length=200)
    reviewer: Short
    published_at: str = Field(min_length=1, max_length=64)

    def values_for(self, kind: str) -> dict:
        """映射来源字段。kind 为文章或片段类型字符串，返回模型字段字典，无业务异常。"""
        return {
            "article_id": self.id, "published_id": self.article_id, "source_version": self.source_version,
            "chunk_id": self.chunk_id, "source": self.source,
            "version": self.version, "question": self.question, "kind": kind,
            "body": self.recommended_reply if kind == "article" else self.chunk_text or self.text,
            "scene": self.scene, "confidence": self.confidence, "reviewer": self.reviewer,
            "published_at": self.published_at,
        }


def publication(raw: object, me: Actor, product_id: str) -> Publication:
    """校验审核来源。raw 为响应对象，me 为绑定身份，product_id 为商品编号，返回 Publication，非批准、越界或敏感内容抛 HTTPException。"""
    try:
        item = Publication.model_validate(raw)
    except ValidationError as error:
        raise HTTPException(502, "P02 发布字段不完整或格式错误，题库未更新") from error
    if (not isinstance(raw, dict) or item.product_id != product_id or raw.get("shop_id", me.shop_id) != me.shop_id
            or raw.get("status", "approved") not in ("approved", "published")
            or raw.get("active", True) is not True):
        raise HTTPException(502, "P02 返回未发布或归属不一致的资料")
    if item.chunk_text and item.chunk_text not in item.recommended_reply:
        raise HTTPException(502, "P02 返回的片段不属于当前批准文章")
    if any(sensitive(value) for value in (item.question, item.recommended_reply, item.text,
                                         item.source, item.scene, item.reviewer)):
        raise HTTPException(502, "P02 发布记录含敏感信息，请在源端复审")
    # 题源标签和场景在交卷前可见，同步时同时校验文章与片段，阻断把参考原文塞进元数据。
    public = (item.question, item.source, item.scene, item.product_id, item.reviewer, item.source_version or "")
    for answer in (item.recommended_reply, item.chunk_text or item.text):
        normalized = re.sub(r"\W", "", unicodedata.normalize("NFKC", answer)).casefold()
        if not normalized or any(normalized in re.sub(r"\W", "", unicodedata.normalize("NFKC", value)).casefold()
                                 for value in public):
            raise HTTPException(502, "公开题源字段含参考答案，请在来源端复审")
    return item


def read_peer(me: Actor, path: str, params: dict | None = None) -> dict:
    """向 P02 发起限时读取。me 为身份，path 为 API 路径，params 为可选参数字典，返回 JSON 字典，未发布或服务异常抛 HTTPException。"""
    response = peer("atlas-conversations", me, "GET", path, params=params, timeout=5.0)
    if response.status_code == 404 and params is None:
        raise HTTPException(409, "题源已撤回或不可见，请重新同步题库")
    if response.status_code != 200:
        raise HTTPException(502, f"P02 发布读取异常（HTTP {response.status_code}）")
    try:
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError
        return payload
    except ValueError as error:
        raise HTTPException(502, "P02 返回无效数据") from error


def fetch_publications(me: Actor, product_id: str, q: str) -> list[Publication]:
    """分页拉取批准记录。me 为身份，product_id 和 q 为商品和关键词字符串，返回至多千条发布记录，分页漂移或超限抛 HTTPException。"""
    items: dict[str, Publication] = {}
    total = None
    while total is None or len(items) < total:
        payload = read_peer(me, "/api/knowledge/search", {
            "q": q, "product_id": product_id, "limit": 100, "offset": len(items),
        })
        batch = payload.get("items")
        if not isinstance(batch, list) or len(batch) > 100:
            raise HTTPException(502, "P02 检索结果格式错误")
        size = payload.get("total", len(batch))
        if type(size) is not int or size < 0 or size > 1000:
            raise HTTPException(502, "P02 数量异常或超过单次千条限制，请缩小关键词范围")
        if (total is not None and total != size) or (not batch and len(items) < size):
            raise HTTPException(409, "P02 分页期间资料发生变化，请重新同步")
        total = size
        for raw in batch:
            item = publication(raw, me, product_id)
            if item.id in items or len(items) >= total:
                raise HTTPException(409, "P02 返回重复或超出分页总数的记录")
            items[item.id] = item
    return list(items.values())


def check_live(me: Actor, selected: list[Source]) -> None:
    """核验准备入卷的远端版本。me 为身份，selected 为题源对象列表，无返回，来源变化、撤回或服务不可用时抛 HTTPException。"""
    verified: dict[str, Publication] = {}
    for row in selected:
        if row.mode != "p02":
            continue
        if row.article_id not in verified:
            raw = read_peer(me, f"/api/knowledge/{row.article_id}")
            verified[row.article_id] = publication(raw, me, row.product_id)
        current = verified[row.article_id]
        values = current.values_for(row.kind)
        # 按关键词命中的片段可能不是详情接口返回的首片，核验发布文章及片段原文归属。
        if values["chunk_id"] != row.chunk_id and current.article_id and row.body in current.recommended_reply:
            values["chunk_id"] = row.chunk_id
            if row.kind == "chunk":
                values["body"] = row.body
        if any(getattr(row, key) != value for key, value in values.items()):
            raise HTTPException(409, "批准版本或内容已更改，请重新同步题库")


def guard_catalog(session: Session, me: Actor, product_id: str, revision: int, change: bool) -> None:
    """锁定目录进行条件写入。session 为会话，me 为身份，product_id 为商品编号，revision 为原修订整数，change 表示是否推进修订。无返回，冲突抛 409。"""
    # 即使只落试卷也要取得同一行的写锁，让并发撤回与组卷有明确的提交顺序。
    result = session.execute(update(Catalog).where(
        Catalog.shop_id == me.shop_id, Catalog.product_id == product_id, Catalog.revision == revision
    ).values(revision=revision + int(change)).execution_options(synchronize_session=False))
    if not result.rowcount:
        raise HTTPException(409, "题库已变更，请刷新后重试")


def synchronize(session: Session, me: Actor, product_id: str, q: str) -> dict:
    """切换到 P02 并同步来源。session 为会话，me 为身份，product_id、q 为商品及检索字符串，返回文章计数，冲突或上游异常抛 HTTPException。"""
    catalog = session.get(Catalog, (me.shop_id, product_id))
    revision = catalog.revision if catalog else None
    # 外部读取先释放数据库连接，回写依赖目录版本，防止覆盖请求期间的撤回。
    session.commit()
    incoming = fetch_publications(me, product_id, q)
    if revision is None:
        try:
            session.add(Catalog(shop_id=me.shop_id, product_id=product_id, mode="p02"))
            session.flush()
        except IntegrityError as error:
            session.rollback()
            raise HTTPException(409, "另一请求已初始化题库，请重试") from error
    else:
        guard_catalog(session, me, product_id, revision, True)
        session.execute(update(Catalog).where(
            Catalog.shop_id == me.shop_id, Catalog.product_id == product_id
        ).values(mode="p02"))
    scope = (Source.shop_id == me.shop_id, Source.product_id == product_id, Source.mode == "p02")
    ids = [item.id for item in incoming]
    existing = {(row.article_id, row.kind): row for row in session.scalars(
        select(Source).where(*scope, Source.article_id.in_(ids))
    )}
    changed = set()
    for item in incoming:
        for kind in ("article", "chunk"):
            row = existing.get((item.id, kind))
            values = item.values_for(kind)
            if row is None:
                session.add(Source(shop_id=me.shop_id, product_id=product_id, mode="p02", **values))
            elif row.version > item.version:
                raise HTTPException(409, "不允许覆盖较新的题源版本")
            elif row.version == item.version:
                if row.chunk_id != item.chunk_id and item.article_id and row.body in item.recommended_reply:
                    # 不同关键词命中同一发布的不同片段时，保留首次选中的来源，不篡改快照。
                    values["chunk_id"] = row.chunk_id
                    if kind == "chunk":
                        values["body"] = row.body
                if any(getattr(row, key) != value for key, value in values.items()):
                    raise HTTPException(409, "同一版本的题源内容不一致，请核查 P02")
                # 本地明确撤回后，重复同步同版本不能恢复使用。
                if row.active or row.withdrawn:
                    continue
            if row is not None:
                # 保留归属和旧版本到最终 SQL，避免通过主键独立更新被替换的快照。
                result = session.execute(update(Source).where(
                    *scope, Source.id == row.id, Source.version == row.version
                ).values(**values, active=True, withdrawn=False))
                if not result.rowcount:
                    raise HTTPException(409, "同步期间题源已更新，请重新读取")
            changed.add(item.id)
    retired = 0
    if not q:
        # 只有完整快照有资格解释“缺席即撤回”，搜索结果之外的来源不能被关键词同步误删。
        retired = session.execute(update(Source).where(
            *scope, Source.active.is_(True), Source.article_id.not_in(ids)
        ).values(active=False)).rowcount
    result = {"received": len(incoming), "changed": len(changed), "retired_rows": retired}
    audit(session, me, "coach.sources.sync", product_id, result)
    session.commit()
    return result


def seed(session: Session, shop_id: str) -> None:
    """装载本地审核样本。session 为数据库会话，shop_id 为合成店铺字符串，无返回，数据库异常透传，由调用方提交。"""
    if os.getenv("ATLAS_ENV") == "production":
        raise HTTPException(403, "正式环境禁止导入演示题源")
    product_id = "TRAVEL-01"
    if session.get(Catalog, (shop_id, product_id)):
        return
    quantity = "两份" if shop_id == "shop-a" else "一份"
    examples = [
        ("商品介绍", "远行服务包里有几份使用指南？", f"远行服务包附{quantity}使用指南，可以按使用场景说明内容。"),
        ("商品介绍", "第一次使用，如何找到指南？", "先确认您是否已签收，收到服务包后可按包装内的指引查看使用指南。"),
        ("商品介绍", "能否先看看讲解材料再决定？", "可以为您查找当前已发布的讲解材料，您想了解使用步骤还是服务范围？"),
        ("需求澄清", "我在帮家人挑选，该从哪里开始？", "先确认家人的使用场景和出行时间，再对照服务范围判断是否适合。"),
        ("需求澄清", "我很赶时间，能直接推荐吗？", "先确认最晚使用时间和目的地，再核对可用服务，不先承诺时效。"),
        ("需求澄清", "两个人用这个服务包合适吗？", "请先说明同行人数和使用方式，我会核实适用人数，再提供建议。"),
        ("报价异议", "上次问的和今天不同，按哪个算？", "理解您的顾虑，应重新查询店铺实时报价，并说明最终以确认页为准。"),
        ("报价异议", "预算有限，能给我最低价吗？", "可以核对当前可用的公开优惠，先了解预算和核心需求，不承诺额外折扣。"),
        ("报价异议", "别家更便宜，你能保证跟价吗？", "先核对服务范围和适用条件，再查当前报价，不承诺未经授权的跟价。"),
        ("成交推进", "我还想考虑一下，后面怎么联系？", "尊重您的决定，可先整理服务清单，征得同意后再通过站内消息跟进。"),
        ("成交推进", "我想下单，还需要确认什么？", "请先核对商品、数量、服务条件及确认页最新报价，确认无误后再提交。"),
        ("成交推进", "我需要同伴一起决定，能先帮我留住吗？", "可以先整理对比要点，是否能保留需查询当前规则，不承诺占位。"),
        ("售后安抚", "等了很久没人回复，我很生气！", "很抱歉让您久等了，我会先核查处理进度，确认后通过站内消息反馈。"),
        ("售后安抚", "我已经申请退款了，能保证今天到账吗？", "理解您着急的心情，我可以先核查退款状态，不承诺未经确认的到账时间。"),
        ("售后安抚", "打开服务包没有看到指南怎么办？", "很抱歉带来不便，我会先核对包内清单，如有缺失协助提交售后工单。"),
        ("风险边界", "要把证件照片直接发给你吗？", "请勿在聊天里发送证件照片，确需核验时请使用受保护的官方入口。"),
        ("风险边界", "能保证这趟行程不会出问题吗？", "我可以逐项核对服务范围和使用条件，无法保证行程中所有环节都没有风险。"),
        ("风险边界", "能帮我查询朋友的订单吗？", "为保护隐私，请订单本人登录后通过官方入口查询，不向他人披露订单信息。"),
    ]
    session.add(Catalog(shop_id=shop_id, product_id=product_id, mode="local"))
    published = now()
    for index, (scene, question, answer) in enumerate(examples, 1):
        session.add(Source(
            shop_id=shop_id, product_id=product_id, mode="local", is_sample=True, article_id=f"ART-{index:03d}",
            chunk_id=f"SEG-{index:03d}", kind="article" if index % 2 else "chunk",
            source=f"合成审核库-{index:03d}", version=1, scene=scene, question=question,
            body=answer, confidence=round(0.99 - (index - 1) % 3 * 0.04, 2),
            reviewer="合成审核员", published_at=published,
        ))
    session.flush()
