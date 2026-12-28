"""按店铺和版本进行有界主题检索，并计算可复核的组卷对照指标。"""

import re
from time import perf_counter

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from .coach_store import Source

# 模糊培训目标通常不会复述知识中的名词，同义展开只参与检索，不产生新的业务事实。
INTENTS = {
    "商品介绍": ("介绍", "产品", "指南", "内容", "权益", "服务包"),
    "需求澄清": ("需求", "澄清", "推荐", "挖掘", "了解", "选购"),
    "报价异议": ("异议", "价格", "贵", "预算", "优惠", "折扣", "报价"),
    "成交推进": ("成交", "转化", "跟进", "下单", "犹豫", "促单"),
    "售后安抚": ("投诉", "售后", "退款", "退货", "安抚", "生气"),
    "风险边界": ("合规", "风险", "承诺", "红线", "隐私", "保障"),
}


def grams(text: str) -> set[str]:
    """切分中英文相邻字符。text 为原文字符串，返回去重二元组集合，无业务异常。"""
    cleaned = "".join(re.findall(r"[\w]", text.casefold()))
    return {cleaned[i:i + 2] for i in range(len(cleaned) - 1)} or set(cleaned)


def similarity(left: set[str], right: set[str]) -> float:
    """比较两组字符串特征。left、right 为集合，返回 0～1 的集合余弦，无业务异常。"""
    if not left or not right:
        return 0.0
    return len(left & right) / (len(left) * len(right)) ** 0.5


def plan_topics(goal: str, scenes: list[str]) -> tuple[list[str], list[str]]:
    """拆解培训意图。goal 为目标文本，scenes 为可用场景名称列表，返回主题及检索词列表，无业务异常。"""
    matches = [key for key, words in INTENTS.items() if any(word in goal for word in words)]
    primary = [scene for scene in scenes if scene in goal or scene in matches]
    # 没有明确场景时按题源数量补足主题，保留原始目标作独立的首轮检索。
    topics = list(dict.fromkeys(primary + matches + scenes))[:4]
    words = [word for name in matches for word in INTENTS[name] if word in goal]
    words.extend(sorted(grams(goal) - {"提升", "能力", "销售", "训练", "加强", "希望", "客户"}))
    return topics, list(dict.fromkeys(words))[:8] or [goal]


def shortlist(
    session: Session, filters: list, terms: list[str], scene: str | None = None,
) -> list[Source]:
    """执行一轮召回。session 为数据库会话，filters 为权限条件列表，terms 为关键词列表，scene 为可选场景，返回最多 30 条来源，数据库异常透传。"""
    statement = select(Source).where(*filters)
    if scene:
        statement = statement.where(Source.scene == scene)
    # 使用精确转义的 LIKE 绑定参数，避免将目标中的百分号和下划线解释成通配符。
    hits = [
        case((or_(Source.question.contains(term, autoescape=True),
                  Source.scene.contains(term, autoescape=True),
                  Source.body.contains(term, autoescape=True)), 1), else_=0)
        for term in terms
    ]
    return list(session.scalars(statement.order_by(
        sum(hits).desc(), Source.confidence.desc(), Source.article_id, Source.kind
    ).limit(30)))


def retrieve(
    session: Session, shop_id: str, product_id: str, mode: str, goal: str,
    scene: str | None, min_confidence: float, count: int, sample: bool = False,
) -> tuple[dict, list[Source]]:
    """生成检索计划。session 为会话，shop_id、product_id、mode、goal 为门店、商品、模式和目标字符串，scene 为可选场景，min_confidence 为置信度下限，count 为整数题数，sample 为是否仅使用演示资料。返回计划字典与选中来源列表，数据库异常透传。"""
    start = perf_counter()
    filters = [
        Source.shop_id == shop_id, Source.product_id == product_id, Source.mode == mode,
        Source.active.is_(True), Source.withdrawn.is_(False), Source.is_sample.is_(sample), Source.confidence >= min_confidence,
    ]
    if scene:
        filters.append(Source.scene == scene)
    scenes = list(session.scalars(select(Source.scene).where(*filters).group_by(Source.scene)
                                  .order_by(func.count().desc(), Source.scene).limit(50)))
    topics, terms = plan_topics(goal, scenes)
    first = shortlist(session, filters, terms)
    rounds = [{"query": goal, "hits": len(first)}]
    pool = {item.id: item for item in first}
    for topic in topics:
        related = shortlist(session, filters, list(INTENTS.get(topic, (topic,))), topic)
        rounds.append({"query": topic, "hits": len(related)})
        pool.update({item.id: item for item in related})

    features = {key: grams(item.question + item.body) for key, item in pool.items()}
    query = grams(goal)
    relevance = {}
    for key, item in pool.items():
        context = item.scene + item.question + item.body
        recall = sum(term in context for term in terms) / len(terms)
        relevance[key] = (
            0.35 * recall + 0.25 * similarity(query, grams(context))
            + 0.25 * item.confidence + 0.15 * (item.scene in topics[:2])
        )

    def overlap(left: str, right: str) -> float:
        """计算冗余。left、right 为题源 ID 字符串，返回同文章或近重复的相似度，无业务异常。"""
        if pool[left].article_id == pool[right].article_id:
            return 1.0
        return similarity(features[left], features[right])

    def metrics(keys: list[str]) -> dict:
        """汇总同题数指标。keys 为题源 ID 有序列表，返回重复率、来源数和平均相关性字典，无业务异常。"""
        repeats = sum(any(overlap(key, prior) >= 0.75 for prior in keys[:i])
                      for i, key in enumerate(keys))
        return {
            "count": len(keys), "duplicate_rate": round(repeats / max(1, len(keys)), 4),
            "coverage": len({pool[key].article_id for key in keys}),
            "relevance": round(sum(relevance[key] for key in keys) / max(1, len(keys)), 4),
        }

    # 缓存各候选相对已选集合的最大相似度，每轮只需要和最新入选项比较一次。
    penalties = dict.fromkeys(pool, 0.0)
    selected: list[str] = []
    used_articles: set[str] = set()

    def priority(key: str) -> tuple[float, bool]:
        """计算 MMR 顺序。key 为候选标识，返回相关性减冗余后的分数及文章是否首次出现，无业务异常。"""
        # 同一文章与另一篇近重复文章可能同分，此时选择新文章，不靠随机次序决定覆盖率。
        return 0.6 * relevance[key] - 0.4 * penalties[key], pool[key].article_id not in used_articles

    while penalties and len(selected) < count:
        winner = max(penalties, key=priority)
        selected.append(winner)
        used_articles.add(pool[winner].article_id)
        penalties.pop(winner)
        for key in penalties:
            penalties[key] = max(penalties[key], overlap(key, winner))
    # 固定首轮 top-30 作为对照，两组都只统计实际能生成的同等题数。
    baseline = [item.id for item in first[:len(selected)]]
    result = {
        "topics": topics, "rounds": rounds, "candidates": len(pool),
        "selected": [pool[key].public() for key in selected],
        "mmr": metrics(selected), "baseline": metrics(baseline),
        "baseline_ids": baseline, "lambda": 0.6, "min_confidence": min_confidence,
        "scene": scene, "duration_ms": round((perf_counter() - start) * 1000, 3),
    }
    return result, [pool[key] for key in selected]
