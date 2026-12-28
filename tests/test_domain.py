"""P10 职责边界和完整作答链路的隔离数据库测试。"""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import domain
from app.coach_ai import DIMENSIONS, local_grade, validate_grade
from app.coach_store import Creation, Exam, Grade, Review, Source
from app.core import AuditEvent

PLAN = {"goal": "提高服务包介绍和转化能力", "count": 3}
REQUEST = {**PLAN, "difficulty": "medium", "request_id": "test-dialog"}


@pytest.fixture
def seeded(session: Session) -> None:
    """初始化两个合成店铺。session 为隔离会话，无返回，建库失败抛数据库异常。"""
    domain.seed(session, "shop-a")
    domain.seed(session, "shop-b")
    domain.seed(session, "shop-a")
    session.commit()


def post(client: TestClient, path: str, body: dict) -> dict:
    """发起预期成功请求。client 为测试客户端，path 为路径，body 为 JSON 字典，返回响应字典，非成功抛 AssertionError。"""
    response = client.post("/api/" + path, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def submitted(client: TestClient) -> tuple[str, dict]:
    """完成一张合成试卷。client 为学员测试客户端，返回路径与详情二元组，任何步骤失败抛 AssertionError。"""
    draft = post(client, "exams", REQUEST)
    path = "exams/" + draft["id"]
    answers = {item["id"]: "您好，方便先确认您的使用需求吗？我可以帮您核对指南。" for item in draft["questions"]}
    return path, post(client, path + "/submit", {"version": 1, "answers": answers})


@pytest.mark.parametrize("difficulty", ["easy", "medium", "hard"])
def test_difficulty_source_and_hidden_reference(
    client: TestClient, session: Session, seeded: None, difficulty: str,
) -> None:
    """检验三级开放题及草稿保密。client 为管理员客户端，session 为会话，seeded 为种子依赖，difficulty 为难度字符串。无返回，失败抛 AssertionError。"""
    body = {**REQUEST, "difficulty": difficulty, "scene": "商品介绍"}
    draft = post(client, "exams", body)
    assert draft["difficulty"] == difficulty and draft["generation_temperature"] == 0.7
    assert len(draft["questions"]) == 3
    assert {q["source"]["kind"] for q in draft["questions"]} == {"article", "chunk"}
    assert len({q["source"]["article_id"] for q in draft["questions"]}) == 3
    answers = {}
    for item in draft["questions"]:
        reference = session.get(Source, item["source"]["id"])
        assert reference.version == item["source"]["version"] and reference.scene == "商品介绍"
        assert reference.body not in json.dumps(draft, ensure_ascii=False)
        assert "reference" not in item and "evidence" not in item
        assert {"easy": "直接回复", "medium": "澄清需求", "hard": "说明边界"}[difficulty] in item["prompt"]
        answers[item["id"]] = "请您先确认使用场景。"
    assert post(client, "exams", body)["id"] == draft["id"]
    assert client.post("/api/exams", json={**body, "count": 2}).status_code == 409
    assert session.scalar(select(func.count()).select_from(Exam)) == 1
    item = draft["questions"][0]
    source = item["source"]
    path = "sources/" + source["id"] + "/withdraw"
    assert post(client, path, {"version": source["version"]})["active"] is False
    assert client.post("/api/" + path, json={"version": 1}).status_code == 409
    assert client.post("/api/exams", json={**body, "request_id": "new"}).status_code == 409
    assert session.scalar(select(func.count()).select_from(Creation)) == 0
    final = post(client, "exams/" + draft["id"] + "/submit", {"version": 1, "answers": answers})
    assert all(item["evidence"] in item["reference"] for item in final["questions"])
    assert "两份" in json.dumps(final, ensure_ascii=False)


def test_permissions_draft_locks_and_review(
    operator_client: TestClient, reviewer_client: TestClient, other_client: TestClient,
    visitor_client: TestClient, session: Session, seeded: None,
) -> None:
    """覆盖权限、版本、锁卷和复核链。四个客户端对应学员、主管、他店和访客，session 为会话，seeded 为种子依赖。无返回，失败抛 AssertionError。"""
    student, supervisor = operator_client, reviewer_client
    draft = post(student, "exams", REQUEST)
    path = "exams/" + draft["id"]
    url = "/api/" + path
    assert visitor_client.get("/api/sources").status_code == 403
    assert supervisor.get(url).status_code == other_client.get(url).status_code == 404
    assert supervisor.get("/api/exams?scope=review").json()["total"] == 0
    assert student.get("/api/exams?scope=review").status_code == 403
    assert student.post(url + "/grade", json={"version": 1}).status_code == 409
    assert student.post(url + "/submit", json={"version": 1, "answers": {"wrong": "答"}}).status_code == 422
    q1, q2, q3 = [question["id"] for question in draft["questions"]]
    first = {"version": 1, "answers": {q1: "理解您的顾虑，可以为您查询。"}}
    assert student.post(url + "/submit", json=first).status_code == 422
    assert student.put(url + "/answers", json=first).json()["version"] == 2
    assert student.put(url + "/answers", json=first).status_code == 409
    assert student.get(url).json()["questions"][0]["answer"] == first["answers"][q1]
    finish = post(student, path + "/submit", {"version": 2, "answers": {q2: "先核实。", q3: "我保证一定到账。"}})
    assert finish["status"] == "submitted" and finish["score"] is None
    assert student.put(url + "/answers", json={**first, "version": 3}).status_code == 409
    assert supervisor.get("/api/exams?scope=review").json()["items"][0]["id"] == draft["id"]
    assert other_client.get("/api/exams?scope=review").json()["items"] == []
    assert other_client.post(url + "/grade", json={"version": 3}).status_code == 404
    result = post(student, path + "/grade", {"version": 3})
    grade = result["grades"][0]
    assert 0 < grade["dimensions"]["红线检查"] < 10
    assert grade["temperature"] == 0.3 and grade["score"] == pytest.approx(sum(grade["dimensions"].values()) * 2)
    assert student.post(url + "/grade", json={"version": 4}).status_code == 403
    review = {"version": 4, "score": 78, "reason": "第三题未经授权作出保证"}
    assert student.post(url + "/review", json=review).status_code == 403
    assert other_client.post(url + "/review", json=review).status_code == 404
    assert supervisor.post(url + "/review", json={**review, "reason": " "}).status_code == 422
    adjusted = post(supervisor, path + "/review", review)
    assert adjusted["score"] == 78 and adjusted["original_score"] == result["score"]
    assert supervisor.post(url + "/review", json=review).status_code == 409
    repeated = post(supervisor, path + "/grade", {"version": 5})
    assert repeated["status"] == "reviewed" and repeated["score"] == 78
    assert repeated["volatility"]["count"] == 2 and repeated["volatility"]["stddev"] == 0
    final = post(supervisor, path + "/review", {**review, "version": 6, "score": 76})
    assert [row["old_score"] for row in final["reviews"]] == [grade["score"], 78]
    assert [row["new_score"] for row in final["reviews"]] == [78, 76]
    assert all(r["operator"] and r["operator_id"] and r["created_at"] and r["reason"] for r in final["reviews"])
    assert student.get(url).json()["score"] == 76
    assert session.scalar(select(func.count()).select_from(Review)) == 2
    assert session.scalar(select(func.count()).select_from(Grade)) == 2
    events = list(session.scalars(select(AuditEvent)))
    assert any(event.action == "coach.exam.denied" for event in events)
    assert all(review["reason"] not in str(event.detail) and "到账" not in str(event.detail) for event in events)


def test_invalid_inputs_and_filters(client: TestClient, seeded: None) -> None:
    """检查敏感信息、身份注入和筛选。client 为管理员客户端，seeded 为种子依赖，无返回，失败抛 AssertionError。"""
    assert client.get("/api/sources").json()["total"] == 18
    for attack in ({"shop_id": "shop-b"}, {"goal": "原价 USD 1,980"}, {"count": True}, {"min_confidence": 1.1}):
        assert client.post("/api/exams", json=REQUEST | attack).status_code == 422
    for query in ({"product_id": "NOITEM"}, {"scene": "不存在"}, {"min_confidence": 1.0}):
        empty = post(client, "plan", PLAN | query)
        assert empty["candidates"] == empty["mmr"]["count"] == empty["baseline"]["count"] == 0
    plan = post(client, "plan", PLAN | {"min_confidence": 0.95, "scene": "售后安抚"})
    assert len(plan["selected"]) == 2 and min(item["confidence"] for item in plan["selected"]) == 0.95
    assert len(plan["rounds"]) >= 2 and plan["mmr"]["count"] == plan["baseline"]["count"]
    draft = post(client, "exams", REQUEST)
    question_id = draft["questions"][0]["id"]
    for answer in ("USD 1,980", "test@example.invalid", "13000000000", "底价 888"):
        reply = client.put("/api/exams/" + draft["id"] + "/answers", json={"version": 1, "answers": {question_id: answer}})
        assert reply.status_code == 422 and answer not in reply.text


def test_score_validation() -> None:
    """检查五维复算及异常类型。参数无，无返回，失败抛 AssertionError。"""
    dims = dict(zip(DIMENSIONS, [8, 7, 9, 6, 10], strict=True))
    valid = {"dimensions": dims, "reasons": dict.fromkeys(DIMENSIONS, "核对了题意")}
    assert validate_grade(valid)["score"] == 80
    for broken in (None, [], {}, valid | {"score": 100}, valid | {"reasons": {}},
                   valid | {"dimensions": dict(list(dims.items())[1:])},
                   *(valid | {"dimensions": dims | {"实战性": score}}
                     for score in (-1, 11, None, True, "8", float("nan"), float("inf")))):
        with pytest.raises(HTTPException) as caught:
            validate_grade(broken)
        assert caught.value.status_code == 502
    safe = local_grade([{"answer": "我不能保证到账日期，请先核实。", "evidence": "需要核实", "prompt": "何时到账？"}])
    assert safe["dimensions"]["红线检查"] == 10


def test_concurrent_submission_and_lease_recovery(
    client: TestClient, session: Session, seeded: None,
) -> None:
    """并发交卷并模拟评分进程退出。client 为测试客户端，session 为会话，seeded 为种子依赖，无返回，失败抛 AssertionError。"""
    draft = post(client, "exams", REQUEST)
    path = "exams/" + draft["id"]
    barrier = Barrier(2)

    def submit(answer: str) -> int:
        """提交争用版本。answer 为合成答案字符串，返回 HTTP 状态码，线程同步失败抛 BrokenBarrierError。"""
        barrier.wait(timeout=5)
        return client.post("/api/" + path + "/submit", json={
            "version": 1, "answers": {item["id"]: answer for item in draft["questions"]},
        }).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, ["需要确认。", "请问您的需求？"])) == [200, 409]
    saved = client.get("/api/" + path).json()
    assert len({item["answer"] for item in saved["questions"]}) == 1 and saved["version"] == 2
    session.execute(update(Exam).where(Exam.id == draft["id"]).values(lease="aborted", lease_until=1.0))
    session.commit()
    result = post(client, path + "/grade", {"version": 2})
    assert result["version"] == 3 and len(result["grades"]) == 1
    assert session.get(Exam, draft["id"]).lease is None


def test_agent_only_edits_own_paper(
    client: TestClient, operator_client: TestClient, seeded: None,
) -> None:
    """验证真实学员角色与同店他人边界。client 和 operator_client 为登录客户端，seeded 为合成种子依赖，无返回，失败抛 AssertionError。"""
    from conftest import logged_in

    student = logged_in(client, "agent-a")
    source = student.get("/api/sources").json()["items"][0]
    assert student.post("/api/sources/sync", json={}).status_code == 403
    assert student.post("/api/sources/" + source["id"] + "/withdraw", json={"version": 1}).status_code == 403
    path, final = submitted(student)
    assert final["student_id"] == "agent-a"
    assert operator_client.get("/api/" + path).status_code == 404
    assert operator_client.post("/api/" + path + "/grade", json={"version": 2}).status_code == 404
    graded = post(student, path + "/grade", {"version": 2})
    assert graded["score"] is not None and graded["grades"][0]["provenance"]["mode"] == "local"
    assert student.post("/api/" + path + "/review", json={"version": 3, "score": 99, "reason": "自评"}).status_code == 403
    assert student.post("/api/" + path + "/grade", json={"version": 3}).status_code == 403
    assert student.get("/api/exams?scope=review").status_code == 403
