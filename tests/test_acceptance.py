"""独立验收 P10。核查学员可见信息、评分复算和题源生命周期。"""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain import seed

PLAN = {"goal": "向新客户解释远行服务包的使用指南", "product_id": "TRAVEL-01", "count": 2, "min_confidence": 0.5}


def test_exam_lock_grade_and_review_history(
    operator_client: TestClient, reviewer_client: TestClient, other_client: TestClient, session: Session
) -> None:
    """验证锁卷、五维均分和主管复核。参数为运营学员、审核员、乙店管理员客户端及隔离会话。无返回值，失败抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    request = {**PLAN, "difficulty": "medium", "request_id": str(uuid4())}
    exam = operator_client.post("/api/exams", json=request).raise_for_status().json()
    path = "/api/exams/" + exam["id"]
    assert operator_client.post("/api/exams", json=request).json()["id"] == exam["id"]
    assert other_client.get(path).status_code == 404
    questions = operator_client.get(path).json()["questions"]
    assert len(questions) == 2 and all("reference" not in item and item["source"]["version"] for item in questions)
    partial = {"version": exam["version"], "answers": {questions[0]["id"]: "请先查看订单中的指南。"}}
    assert operator_client.post(path + "/submit", json=partial).status_code in (409, 422)
    saved = operator_client.put(path + "/answers", json=partial).raise_for_status().json()
    assert operator_client.put(path + "/answers", json=partial).status_code == 409
    final = {"version": saved["version"], "answers": {questions[1]["id"]: "请告诉我您的需求，我可以协助查阅指南。"}}
    submitted = operator_client.post(path + "/submit", json=final).raise_for_status().json()
    assert submitted["status"] == "submitted" and all(item["answer"] for item in submitted["questions"])
    assert operator_client.put(path + "/answers", json={**final, "version": submitted["version"]}).status_code == 409
    graded = operator_client.post(path + "/grade", json={"version": submitted["version"]}).raise_for_status().json()
    dims = graded["grades"][0]["dimensions"]
    assert set(dims) == {"实战性", "需求把握", "销售策略", "话术自然度", "红线检查"}
    assert all(0 <= score <= 10 for score in dims.values())
    assert graded["score"] == pytest.approx(sum(dims.values()) * 2, abs=0.05)
    review = {"version": graded["version"], "score": 83, "reason": "建议增加对客户需求的追问"}
    assert operator_client.post(path + "/review", json=review).status_code == 403
    reviewed = reviewer_client.post(path + "/review", json=review).raise_for_status().json()
    assert reviewer_client.post(path + "/review", json=review).status_code == 409
    rescored = reviewer_client.post(path + "/grade", json={"version": reviewed["version"]}).raise_for_status().json()
    assert rescored["volatility"]["count"] == 2 and rescored["score"] == 83
    record = operator_client.get(path).json()
    assert record["original_score"] == graded["score"]
    entry, = record["reviews"]
    assert entry["operator"] and entry["created_at"] and entry["reason"] == review["reason"]
    assert (entry["old_score"], entry["new_score"]) == (graded["score"], 83)


def test_withdraw_source_blocks_new_exam_use(
    client: TestClient, other_client: TestClient, session: Session
) -> None:
    """验收同名题源撤回与跨店隔离。参数为两店管理员客户端及隔离会话。无返回值，失败抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    before = client.post("/api/plan", json=PLAN).raise_for_status().json()
    source = before["selected"][0]
    path = "/api/sources/" + source["id"] + "/withdraw"
    payload = {"version": source["version"]}
    assert other_client.post(path, json=payload).status_code == 404
    assert client.post(path, json=payload).json()["active"] is False
    after = client.post("/api/plan", json=PLAN).json()
    assert source["id"] not in {row["id"] for row in after["selected"]}
    assert after["candidates"] < before["candidates"]
