"""验证空题库的送审、发布、隔离、并发和真实模型适配器的输入输出契约。"""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import coach_ai, llm
from app.coach_store import Catalog, Source, SourceSubmission
from app.core import AuditEvent

LOCAL = "/api/sources/local"
PRODUCT = "GUIDE-05"
SUBMISSION = {"product_id": PRODUCT, "source": "服务包手册", "scene": "商品介绍", "confidence": .95,
              "question": "服务包有几份指南？", "body": "服务包附两份使用指南。", "request_id": "submit-001"}
APPROVAL = {"version": 1, "approved": True, "reason": "已核对服务手册"}
PLAN = {"goal": "介绍服务包中的使用指南", "product_id": PRODUCT, "count": 1}
EXAM = {**PLAN, "difficulty": "easy"}


def approve(client: TestClient) -> dict:
    """在隔离管理员客户端 client 提交一项材料并审核，返回发布记录字典，非成功响应抛 HTTPStatusError。"""
    row = client.post(LOCAL, json=SUBMISSION).raise_for_status().json()
    return client.post(f"{LOCAL}/{row['id']}/review", json=APPROVAL).raise_for_status().json()


def test_empty_shop(operator_client: TestClient, reviewer_client: TestClient, other_client: TestClient,
                    visitor_client: TestClient, session: Session) -> None:
    """用运营、主管、乙店、访客客户端和会话 session 检查待审不可检索、审核发布、撤回及保密，返回 None，违约抛 AssertionError。"""
    params = {"product_id": PRODUCT}
    assert visitor_client.post(LOCAL, json=SUBMISSION).status_code == 403
    assert visitor_client.get(LOCAL, params=params).status_code == 403
    row = operator_client.post(LOCAL, json=SUBMISSION).raise_for_status().json()
    assert row["status"] == "pending" and row["source_id"] is None
    assert operator_client.post(LOCAL, json=SUBMISSION).json()["id"] == row["id"]
    assert operator_client.post(LOCAL, json={**SUBMISSION, "source": "不同出处"}).status_code == 409
    assert operator_client.get("/api/sources", params=params).json()["total"] == 0
    assert operator_client.post("/api/plan", json=PLAN).json()["selected"] == []
    assert operator_client.post("/api/exams", json=EXAM).status_code == 409
    assert other_client.get(LOCAL, params=params).json()["items"] == []
    path = f"{LOCAL}/{row['id']}/review"
    assert other_client.post(path, json=APPROVAL).status_code == 404
    assert operator_client.post(path, json=APPROVAL).status_code == 403
    assert reviewer_client.post(path, json={**APPROVAL, "version": 2}).status_code == 409
    result = reviewer_client.post(path, json=APPROVAL).raise_for_status().json()
    assert result["status"] == "approved" and result["version"] == 2 and result["source_id"]
    assert reviewer_client.post(path, json=APPROVAL).status_code == 409
    assert reviewer_client.get(LOCAL, params={**params, "status": "pending"}).json()["total"] == 0
    assert session.scalar(select(func.count()).select_from(Source)) == 1
    assert other_client.post("/api/plan", json=PLAN).json()["selected"] == []
    draft = operator_client.post("/api/exams", json=EXAM).raise_for_status().json()
    question = draft["questions"][0]
    assert question["source"]["id"] == result["source_id"] and question["source"]["reviewer"] == "reviewer-a"
    assert SUBMISSION["body"] not in json.dumps(draft, ensure_ascii=False)
    assert operator_client.post("/api/sources/" + result["source_id"] + "/withdraw", json={"version": 1}).is_success
    assert operator_client.post("/api/exams", json=EXAM).status_code == 409
    sent = operator_client.post("/api/exams/" + draft["id"] + "/submit",
                                json={"version": 1, "answers": {question["id"]: "我会帮您核对服务手册。"}})
    assert sent.raise_for_status().json()["questions"][0]["evidence"] == SUBMISSION["body"]
    audit = [e.detail for e in session.scalars(select(AuditEvent))]
    assert SUBMISSION["body"] not in json.dumps(audit, ensure_ascii=False)


def test_rejection_and_mode_change(client: TestClient, reviewer_client: TestClient, session: Session) -> None:
    """用管理员、主管客户端和会话 session 验证自审限制、驳回与 P02 切库保护，返回 None，失败抛 AssertionError。"""
    pending = reviewer_client.post(LOCAL, json=SUBMISSION).raise_for_status().json()
    path = f"{LOCAL}/{pending['id']}/review"
    assert reviewer_client.post(path, json=APPROVAL).status_code == 403
    rejected = client.post(path, json={**APPROVAL, "approved": False, "reason": "资料待补充"})
    assert rejected.json()["status"] == "rejected" and rejected.json()["source_id"] is None
    assert client.post(path, json=APPROVAL).status_code == 409
    pending = client.post(LOCAL, json=SUBMISSION).raise_for_status().json()
    session.get(Catalog, ("shop-a", PRODUCT)).mode = "p02"
    session.commit()
    assert client.post(f"{LOCAL}/{pending['id']}/review", json=APPROVAL).status_code == 409
    assert client.post(LOCAL, json={**SUBMISSION, "request_id": "after-sync"}).status_code == 409
    assert session.scalar(select(Source)) is None
    assert session.get(SourceSubmission, pending["id"]).status == "pending"


@pytest.mark.parametrize("override", [{"body": "售价为100元"}, {"question": "联系 test@example.org"},
                                      {"source": SUBMISSION["body"]}, {"confidence": 1.1},
                                      {"body": "  "}, {"reviewer": "伪造"}, {"shop_id": "shop-b"}])
def test_reject_unsafe_input(client: TestClient, override: dict, session: Session) -> None:
    """使用管理员 client、送审覆盖字典 override、数据库会话 session 检查材料边界，返回 None，异常放行抛 AssertionError。"""
    assert client.post(LOCAL, json={**SUBMISSION, **override}).status_code == 422
    assert session.scalar(select(SourceSubmission)) is None


def test_single_publication(client: TestClient, reviewer_client: TestClient, operator_client: TestClient,
                            session: Session) -> None:
    """给两名审核人与运营客户端及 session 并发审批同一材料，返回 None，重复发布抛 AssertionError。"""
    pending = operator_client.post(LOCAL, json=SUBMISSION).raise_for_status().json()
    path = f"{LOCAL}/{pending['id']}/review"
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(browser.post, path, json=APPROVAL) for browser in (client, reviewer_client)]
        assert sorted(job.result().status_code for job in requests) == [200, 409]
    assert session.scalar(select(func.count()).select_from(Source)) == 1


@pytest.mark.parametrize("mode", ["cli", "appkey"])
def test_bound_source_and_grading(client: TestClient, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """用 client、环境补丁 monkeypatch 及模式字符串 mode 复核直连题干隔离与评分，返回 None，错发答案抛 AssertionError。"""
    approve(client)
    monkeypatch.delenv("COACH_MODEL_MODE", raising=False)
    monkeypatch.setenv("ATLAS_LLM_MODE", mode)
    requests = []

    def complete(body: dict, timeout: float | None = None) -> dict:
        """核对 body 请求和 timeout 秒预算，返回合成回执，材料不符抛 AssertionError。"""
        requests.append(body)
        content = json.loads(body["messages"][-1]["content"])
        if mode == "cli":
            assert body["response_format"]["type"] == "json_schema" and timeout is not None
        if len(requests) == 1:
            assert SUBMISSION["body"] not in json.dumps(body, ensure_ascii=False)
            payload = {"items": [{"prompt": "请介绍随包提供的指南数量。"}]}
        else:
            assert content["答卷"][0]["evidence"] == SUBMISSION["body"]
            payload = {"dimensions": dict.fromkeys(coach_ai.DIMENSIONS, 8),
                       "reasons": dict.fromkeys(coach_ai.DIMENSIONS, "第一题已核实")}
        return {"choices": [{"message": {"content": json.dumps(payload)}, "finish_reason": "stop"}]}

    monkeypatch.setattr(llm, "complete", complete)
    draft = client.post("/api/exams", json=EXAM).raise_for_status().json()
    base = "/api/exams/" + draft["id"]
    answers = {draft["questions"][0]["id"]: "有两份使用指南。"}
    submitted = client.post(base + "/submit", json={"version": 1, "answers": answers}).raise_for_status().json()
    assert submitted["questions"][0]["reference"] == SUBMISSION["body"]
    grade = client.post(base + "/grade", json={"version": submitted["version"]}).raise_for_status().json()
    assert len(requests) == 2 and grade["score"] == 80 and grade["model_mode"] == mode
