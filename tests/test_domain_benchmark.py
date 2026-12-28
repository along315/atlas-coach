"""十万行实体题源检索实验，固定生成规则并打印独立可复算的两组指标。"""

import json
import sqlite3
from statistics import median

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from app.coach_retrieval import retrieve
from app.coach_sources import seed
from app.coach_store import Source


def test_hundred_thousand_sources(session: Session) -> None:
    """实际落库并在同一快照执行三轮查询。session 为隔离 SQLite 会话，无返回，数据或统计偏差抛 AssertionError。"""
    seed(session, "shop-a")
    templates = list(session.scalars(select(Source).where(Source.shop_id == "shop-a").order_by(Source.article_id)))
    # 每篇文章和它的片段构成一对，按顺序循环 18 个合成场景样本，制造有已知归属的近重复。
    for start in range(0, 100000, 1000):
        batch = []
        for index in range(start, start + 1000):
            issue = index // 2
            item = templates[issue % len(templates)]
            batch.append({
                "id": f"bench-{index:06d}", "shop_id": "bench", "product_id": "TRAVEL-01",
                "mode": "local", "article_id": f"art-{issue:05d}", "chunk_id": f"seg-{issue:05d}",
                "kind": "article" if index % 2 == 0 else "chunk", "source": "合成对照集第一版",
                "version": 1, "scene": item.scene, "confidence": item.confidence,
                "question": item.question, "body": item.body, "reviewer": "合成审核",
                "published_at": "2026-01-01T00:00:00+00:00",
            })
        session.execute(insert(Source), batch)
    session.commit()
    count = session.scalar(select(func.count()).select_from(Source).where(Source.shop_id == "bench"))
    assert count == 100000
    times, outputs = [], []
    for _ in range(3):
        plan, selected = retrieve(session, "bench", "TRAVEL-01", "local", "提升异议处理和成交能力", None, 0.7, 10)
        assert len(selected) == plan["baseline"]["count"] == plan["mmr"]["count"] == 10
        assert plan["rounds"][0]["hits"] == 30 and len(plan["rounds"]) >= 3
        assert plan["mmr"]["coverage"] > plan["baseline"]["coverage"]
        assert plan["mmr"]["duplicate_rate"] < plan["baseline"]["duplicate_rate"]
        times.append(plan["duration_ms"])
        outputs.append([row.id for row in selected])
    assert outputs[0] == outputs[1] == outputs[2]
    print(json.dumps({"行数": count, "SQLite": sqlite3.sqlite_version, "耗时毫秒": times, "中位数": median(times),
                      "候选": plan["candidates"], "轮次": plan["rounds"], "基线": plan["baseline"],
                      "MMR": plan["mmr"], "基线编号": plan["baseline_ids"], "入选编号": outputs[0]}, ensure_ascii=False))
