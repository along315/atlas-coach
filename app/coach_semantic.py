"""由考官模型规划检索主题，以真实嵌入向量进行多轮检索和最大边际相关性选题。"""

import heapq
import math
import os
import re
from time import monotonic, perf_counter

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import llm
from .coach_ai import gateway, model_config
from .coach_index import DIMENSION, counts, embed, embedding_key, pool_scope, vector_link
from .coach_sources import sensitive
from .coach_store import Source, SourceVector
from .core import Actor


def topics_for(me: Actor, goal: str, scenes: list[str]) -> tuple[list[str], dict]:
    """让模型规划主题。me 为身份，goal 为目标，scenes 为允许使用的场景名称列表，返回主题与调用回执，离线模式或结构无效抛 HTTPException。"""
    mode, model = model_config()
    if mode == "local":
        raise HTTPException(503, "语义检索需要配置真实的主题规划模型")
    material = {"培训目标": goal, "可用场景": scenes}
    instruction = ("你是销售培训教研员。只依据现有场景，将培训目标拆成两个不同的中文检索短语。"
                   "每个短语同时包含具体客户诉求与销售动作，不重复培训目标，不引入价格、身份和新政策。")
    deadline, host = monotonic() + 300, os.getenv("OLLAMA_HOST")
    corrected = False
    try:
        result, receipt = gateway(
            me, mode, model, 0.3, instruction
            + "只返回一个 JSON 对象，唯一字段 topics 的值是两个字符串组成的数组。不要嵌套对象、编号或解释。",
            material,
        )
    except HTTPException as error:
        # 仅允许明确的本机 CLI 在结构校验失败后改用一次平铺输出。远程、超时、身份变化和未知状态禁止自动重发。
        if (mode != "cli" or not isinstance(error.__cause__, llm.ModelError)
                or error.__cause__.code != "invalid_response" or host != os.getenv("OLLAMA_HOST")
                or not re.fullmatch(r"(?:https?://)?(?:127\.0\.0\.1|localhost|\[::1\]|ollama)(?::\d{1,5})?/?",
                                    host or "127.0.0.1", re.IGNORECASE)):
            raise
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise HTTPException(502, "主题规划超时，未执行向量选题") from error
        # 不回传失败内容，纠正共享原有时限。不从场景列表自行拼词，否则无法证明两个短语均来自模型。
        pair, receipt = gateway(
            me, mode, model, 0.3, instruction
            + "只输出含 need 和 concern 两个字段的 JSON 对象。need 根据主要需求拟写，concern 根据客户顾虑拟写。"
              "两个值均为独立的中文短语字符串，不使用数组、子对象或额外字段。",
            material, timeout=remaining, topic_pair=True,
        )
        if set(pair) != {"need", "concern"}:
            raise HTTPException(502, "纠正后的主题结构无效，未执行向量选题")
        result = {"topics": [pair["need"], pair["concern"]]}
        corrected = True
    topics = result.get("topics")
    if (set(result) != {"topics"} or not isinstance(topics, list) or not 2 <= len(topics) <= 4
            or any(not isinstance(item, str) or not 2 <= len(item.strip()) <= 100 or sensitive(item)
                   for item in topics)):
        raise HTTPException(502, "主题规划结果无效，未执行向量选题")
    cleaned = [item.strip() for item in topics]
    if len({text.casefold() for text in [goal, *cleaned]}) != len(cleaned) + 1:
        raise HTTPException(502, "考官返回了重复检索主题")
    if receipt["mode"] not in {"cli", "appkey", "external"}:
        raise HTTPException(502, "无法确认主题规划来自已启用的真实模型")
    if corrected:
        # 首次响应未通过适配器，不能把第二次的计量当作两次累计值。仅在对应尝试中展示真实回执。
        receipt = {"mode": mode, "model": model, "calls": 2,
                   "attempts": [{"stage": "planning", "error": "invalid_response"},
                                {"stage": "correction", "receipt": receipt}]}
    return cleaned, receipt | {"temperature": 0.3}


def dot(left: list[float], right: list[float]) -> float:
    """计算已归一化向量 left、right 的余弦，返回限制舍入误差后的浮点数，维度不一致抛 ValueError。"""
    return max(-1.0, min(1.0, math.sumprod(left, right)))


def nearest(session: Session, scope: list, key: str, query: list[float]) -> list[str]:
    """执行一轮精确向量召回。session 为会话，scope 为过滤条件，key 为模型指纹，query 为单位向量。返回至多三十个题源标识，数据库异常透传。"""
    if session.get_bind().dialect.name == "postgresql":
        # 使用原生余弦距离并将过滤条件直接留在查询里，避免全局截断后本店长尾样本永远无法入选。
        distance = SourceVector.embedding.cosine_distance(query)
        return list(session.scalars(select(Source.id).join(SourceVector, vector_link(key)).where(*scope)
                                    .order_by(distance, Source.id).limit(30)))
    statement = select(Source.id, SourceVector.embedding).join(SourceVector, vector_link(key)).where(*scope)
    rows = session.execute(statement.execution_options(yield_per=128))
    # SQLite 仅用于隔离验收。分批读取并维护定长堆，计算与 pgvector 相同的余弦距离。
    closest = heapq.nsmallest(30, ((1.0 - dot(query, vector), identifier) for identifier, vector in rows))
    return [identifier for _, identifier in closest]


def semantic_plan(session: Session, me: Actor, product: str, mode: str, sample: bool, goal: str,
                  scene: str | None, threshold: float, count: int) -> tuple[dict, list[Source]]:
    """分轮选题。session 为会话，me 为身份，product、mode、goal 为商品、目录和目标，sample 为样本标志，scene 为可选场景，threshold 为浮点阈值，count 为题量。返回计划和来源，索引缺失或模型异常抛 HTTPException。"""
    start = perf_counter()
    scope = [*pool_scope(me.shop_id, product, mode, sample), Source.confidence >= threshold]
    if scene:
        scope.append(Source.scene == scene)
    scenes = list(session.scalars(select(Source.scene).where(*scope).group_by(Source.scene)
                                  .order_by(func.count().desc(), Source.scene).limit(50)))
    result = {"retrieval_mode": "semantic", "sample": sample, "min_confidence": threshold, "scene": scene,
              "dimensions": DIMENSION, "lambda": 0.6}
    if not scenes:
        empty = {"count": 0, "duplicate_rate": 0, "coverage": 0, "relevance": 0}
        return result | {"topics": [], "rounds": [], "candidates": 0, "selected": [], "baseline_ids": [],
                         "mmr": empty, "baseline": empty, "planner": {"mode": "unused", "model": ""},
                         "embedding_model": None, "duration_ms": round((perf_counter() - start) * 1000, 3)}, []
    session.commit()
    key = embedding_key()
    total, ready = counts(session, scope, key)
    if ready != total or not ready:
        raise HTTPException(409, f"当前筛选范围内有 {total - ready} 条题源缺少本版向量，请先构建索引")
    session.commit()
    topics, receipt = topics_for(me, goal, scenes)
    queries = [goal, *topics]
    vectors = embed(queries, key)
    batches = [nearest(session, scope, key, vector) for vector in vectors]
    pool_ids = list(dict.fromkeys(source_id for batch in batches for source_id in batch))
    joined = session.execute(select(Source, SourceVector.embedding).join(SourceVector, vector_link(key))
                             .where(*scope, Source.id.in_(pool_ids)))
    pool, features = {}, {}
    for row, vector in joined:
        pool[row.id], features[row.id] = row, list(vector)
    if set(pool) != set(pool_ids) or counts(session, scope, key) != (total, ready):
        raise HTTPException(409, "检索期间向量或题源有变化，请重新规划")
    # 动态主题负责扩大召回范围，统一使用原始目标的余弦衡量两组结果，避免给多轮组另设宽松口径。
    relevance = {identifier: max(0.0, dot(vectors[0], vector)) for identifier, vector in features.items()}

    def overlap(left: str, right: str) -> float:
        """计算重复度。left、right 为题源 ID，返回同父文章惩罚或向量余弦，向量维度错误抛 ValueError。"""
        if pool[left].article_id == pool[right].article_id:
            return 1.0
        return max(0.0, dot(features[left], features[right]))

    def metrics(keys: list[str]) -> dict:
        """统计选题。keys 为有序题源标识列表，返回题量、重复率、覆盖和相关性，向量维度错误抛 ValueError。"""
        repeats = sum(any(overlap(item, previous) >= 0.9 for previous in keys[:i]) for i, item in enumerate(keys))
        return {"count": len(keys), "duplicate_rate": round(repeats / max(1, len(keys)), 4),
                "coverage": len({pool[key].article_id for key in keys}),
                "relevance": round(sum(relevance[key] for key in keys) / max(1, len(keys)), 4)}

    chosen, used = [], set()
    penalties = dict.fromkeys(pool_ids, 0.0)

    def rank(identifier: str) -> tuple[float, bool]:
        """比较候选。identifier 为题源 ID，返回 MMR 分值和未覆盖标志，无业务异常。"""
        return 0.6 * relevance[identifier] - 0.4 * penalties[identifier], pool[identifier].article_id not in used

    while penalties and len(chosen) < count:
        winner = max(penalties, key=rank)
        chosen.append(winner)
        used.add(pool[winner].article_id)
        del penalties[winner]
        for key_id in penalties:
            penalties[key_id] = max(penalties[key_id], overlap(key_id, winner))
    baseline = batches[0][:len(chosen)]
    result.update(topics=topics, rounds=[{"query": text, "hits": len(ids)} for text, ids in zip(queries, batches)],
                  planner=receipt, embedding_model=key.split("@")[0], embedding_version=key.split("@")[1],
                  candidates=len(pool), selected=[pool[item].public() for item in chosen],
                  mmr=metrics(chosen), baseline=metrics(baseline), baseline_ids=baseline,
                  duration_ms=round((perf_counter() - start) * 1000, 3))
    return result, [pool[item] for item in chosen]
