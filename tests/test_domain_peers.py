"""使用 HTTP 传输替身核对 P02、P05 请求和失败恢复，不向外部服务发请求。"""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import domain
from app.coach_ai import DIMENSIONS
from app.coach_store import Creation, Exam, Grade, Source
from app.core import AuditEvent

EXAM = {"goal": "处理指南问题", "count": 1, "difficulty": "easy", "request_id": "peer-one"}
PUBLISHED = {
    "id": "knowledge-one", "article_id": "published-one", "source_version": "upstream-3",
    "chunk_id": "segment-one", "version": 3, "product_id": "TRAVEL-01", "source": "SQLite",
    "question": "指南有几份？", "text": "提供两份指南。随包查收。", "recommended_reply": "提供两份指南。随包查收。",
    "chunk_text": "提供两份指南。", "scene": "商品介绍", "confidence": 0.92, "reviewer": "审核甲",
    "published_at": "2026-01-01T01:02:03+00:00",
}


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> dict:
    """装配按店绑定的测试服务。monkeypatch 为 pytest 环境替换器，返回可变请求和响应集合，错误目标抛 AssertionError。"""
    state = {"requests": [], "responses": []}
    config = {service: {"shop-a": {"url": f"https://{service}.invalid", "token": "synthetic-only-" * 3}}
              for service in ("atlas-conversations", "atlas-gateway")}
    monkeypatch.setenv("ATLAS_PEERS_JSON", json.dumps(config))
    monkeypatch.setenv("COACH_MODEL_MODE", "local")

    def handle(_: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        """截取服务请求。_ 为传输实例，request 为请求，返回指定响应，模拟超时抛 ReadTimeout，越界抛 AssertionError。"""
        assert request.url.host in {"atlas-conversations.invalid", "atlas-gateway.invalid"}
        assert request.headers["authorization"] == "Bearer " + "synthetic-only-" * 3
        state["requests"].append(request)
        response = state["responses"].pop(0)
        if response == "timeout":
            raise httpx.ReadTimeout("合成的超时")
        if type(response) is int:
            return httpx.Response(response, json={"internal": "内部诊断不得回显"})
        return httpx.Response(200, json=response)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return state


def completion(payload: dict | str) -> dict:
    """封装兼容响应。payload 为结构化字典或原始字符串，返回模型响应字典，无法编码抛 TypeError。"""
    content = json.dumps(payload, ensure_ascii=False) if isinstance(payload, dict) else payload
    return {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}]}


def grading(values: list[int]) -> dict:
    """构造完整评分。values 为五个整数分，返回评分字典，数量不符抛 ValueError。"""
    return {"dimensions": dict(zip(DIMENSIONS, values, strict=True)), "reasons": dict.fromkeys(DIMENSIONS, "第1题结合了事实")}


def test_p02_full_cycle_and_approval_race(
    client: TestClient, other_client: TestClient, session: Session, transport: dict,
) -> None:
    """模拟同步、发布撤回和换版。client、other_client 为两店客户端，session 为会话，transport 为替身状态，无返回，失败抛 AssertionError。"""
    domain.seed(session, "shop-a")
    session.commit()
    responses = transport["responses"]
    snapshot = {"items": [PUBLISHED], "total": 1}
    responses.extend([snapshot, snapshot])
    sync = client.post("/api/sources/sync", json={"q": "指南"})
    assert sync.json() == {"received": 1, "changed": 1, "retired_rows": 0}
    first = transport["requests"][0]
    assert first.url.path == "/api/knowledge/search" and first.url.params["q"] == "指南"
    assert first.url.params["product_id"] == "TRAVEL-01" and first.extensions["timeout"]["read"] == 5.0
    assert client.post("/api/sources/sync", json={}).json()["changed"] == 0
    catalog = client.get("/api/sources").json()
    assert catalog["mode"] == "p02" and len(catalog["items"]) == 2
    assert all(row["knowledge_id"] == PUBLISHED["id"] and row["article_id"] == PUBLISHED["article_id"]
               and row["source_version"] == "upstream-3" for row in catalog["items"])
    assert PUBLISHED["chunk_text"] not in json.dumps(catalog, ensure_ascii=False)
    assert other_client.post("/api/sources/sync", json={}).status_code == 503
    assert other_client.get("/api/sources").json()["items"] == []
    responses.extend([PUBLISHED, 404])
    assert client.post("/api/exams", json=EXAM).status_code == 409
    assert transport["requests"][-1].url.path == "/api/knowledge/knowledge-one"
    assert session.scalar(select(func.count()).select_from(Exam)) == 0
    assert session.scalar(select(func.count()).select_from(Creation)) == 0
    responses.extend([PUBLISHED, PUBLISHED])
    draft = client.post("/api/exams", json=EXAM | {"count": 2}).raise_for_status().json()
    assert "提供两份" not in json.dumps(draft, ensure_ascii=False)
    assert len({item["prompt"] for item in draft["questions"]}) == 2
    submitted = client.post("/api/exams/" + draft["id"] + "/submit", json={
        "version": 1, "answers": {item["id"]: "为您核对。" for item in draft["questions"]},
    }).json()
    assert {item["evidence"] for item in submitted["questions"]} == {PUBLISHED["recommended_reply"], PUBLISHED["chunk_text"]}
    source = catalog["items"][0]
    assert client.post("/api/sources/" + source["id"] + "/withdraw", json={"version": 3}).json()["active"] is False
    responses.append(snapshot)
    assert client.post("/api/sources/sync", json={}).json()["changed"] == 0
    assert all(not row["active"] for row in client.get("/api/sources").json()["items"])
    updated = PUBLISHED | {"version": 4, "article_id": "published-two", "chunk_id": "segment-two",
                           "text": "提供三份指南。", "recommended_reply": "提供三份指南。", "chunk_text": "提供三份指南。"}
    responses.extend([{"items": [updated]}, PUBLISHED, {"items": []}])
    assert client.post("/api/sources/sync", json={}).json()["changed"] == 1
    assert client.post("/api/exams", json=EXAM | {"request_id": "changed"}).status_code == 409
    assert client.post("/api/sources/sync", json={}).json()["retired_rows"] == 2
    history = client.get("/api/exams/" + draft["id"]).json()
    assert all(item["source"]["version"] == 3 and "两份" in item["reference"] for item in history["questions"])
    assert not responses


def test_p02_rejects_unsafe_or_unavailable_data(
    client: TestClient, session: Session, transport: dict,
) -> None:
    """确认同步失败不改目录。client 为测试客户端，session 为会话，transport 为替身状态，无返回，失败抛 AssertionError。"""
    domain.seed(session, "shop-a")
    session.commit()
    for alteration in ({"status": "pending"}, {"status": "rejected"}, {"active": False},
                       {"shop_id": "shop-b"}, {"product_id": "OTHER"}, {"version": 0},
                       {"recommended_reply": "USD 1980"}, {"reviewer": ""}, {"confidence": True},
                       {"chunk_text": "未批准的赠品"}, {"id": "../wrong"}):
        transport["responses"].append({"items": [PUBLISHED | alteration]})
        assert client.post("/api/sources/sync", json={}).status_code == 502
    for broken, code in [("timeout", 503), (503, 502), ([], 502), ({"items": [PUBLISHED, PUBLISHED]}, 409)]:
        transport["responses"].append(broken)
        response = client.post("/api/sources/sync", json={})
        assert response.status_code == code and "内部诊断" not in response.text
    assert client.get("/api/sources").json()["mode"] == "local"
    assert session.scalar(select(func.count()).select_from(Source).where(Source.mode == "p02")) == 0


def test_gateway_grading_and_retry(
    client: TestClient, session: Session, transport: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """核对温度、重复评分波动与失败恢复。client 为客户端，session 为会话，transport 为 HTTP 替身，monkeypatch 为环境替换器，无返回，失败抛 AssertionError。"""
    domain.seed(session, "shop-a")
    session.commit()
    monkeypatch.setenv("COACH_MODEL_MODE", "gateway")
    first = client.post("/api/plan", json={"goal": EXAM["goal"], "count": 1}).json()["selected"][0]
    row = session.get(Source, first["id"])
    responses = transport["responses"]
    responses.extend([
        completion({"items": [{"prompt": "请作答", "reference": "不在批准材料内的答案"}]}),
        completion({"items": [{"prompt": row.body, "reference": row.body}]}),
        completion({"items": [{"prompt": "用户犹豫时如何介绍商品？", "reference": row.body}]}),
    ])
    for _ in range(2):
        assert client.post("/api/exams", json=EXAM).status_code == 502
    draft = client.post("/api/exams", json=EXAM).raise_for_status().json()
    create = transport["requests"][-1]
    request = json.loads(create.content)
    assert create.url.path == "/api/v1/chat/completions" and create.method == "POST"
    assert create.extensions["timeout"]["read"] == 20.0
    assert request["temperature"] == 0.7 and request["model"] == "atlas-auto"
    assert "admin-a" not in create.content.decode() and "shop-a" not in create.content.decode()
    assert [msg["role"] for msg in request["messages"]] == ["system", "user"]
    path = "/api/exams/" + draft["id"]
    assert client.post(path + "/submit", json={"version": 1, "answers": {draft["questions"][0]["id"]: "请先确认。"}}).is_success
    valid = grading([8, 7, 9, 6, 10])
    for failure, code in [
        (completion(valid | {"reasons": {}}), 502),
        (completion(grading([8, 7, 11, 6, 10])), 502),
        (completion('{"dimensions":{},"dimensions":{},"reasons":{}}'), 502),
        (completion("无法作答"), 502), (429, 502), ("timeout", 503),
    ]:
        responses.append(failure)
        reply = client.post(path + "/grade", json={"version": 2})
        assert reply.status_code == code
        saved = client.get(path).json()
        assert saved["version"] == 2 and saved["status"] == "submitted" and saved["grades"] == []
        assert session.scalar(select(func.count()).select_from(Grade)) == 0
    responses.extend([
        completion(valid) | {
            "model": "atlas-pro", "id": "1234abcd-5678-90ab-cdef-123456789abc",
            "gateway": {"mode": "offline", "provider": "backup", "fallback": True, "policy_version": 3,
                        "private": "网关内部字段不得持久化"},
        },
        completion(grading([5, 5, 5, 5, 5])),
    ])
    first_grade = client.post(path + "/grade", json={"version": 2}).json()["grades"][0]
    assert first_grade["score"] == 80 and first_grade["model"] == "atlas-pro · 网关离线规则 · 备用路由"
    assert first_grade["provenance"]["provider"] == "backup" and "private" not in first_grade["provenance"]
    repeated = client.post(path + "/grade", json={"version": 3}).json()
    assert repeated["score"] == repeated["original_score"] == 80
    assert repeated["grades"][1]["provenance"]["mode"] == "unknown"
    assert repeated["volatility"] == {"count": 2, "min": 50.0, "max": 80.0, "mean": 65.0, "stddev": 15.0}
    assert json.loads(transport["requests"][-1].content)["temperature"] == 0.3
    assert session.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "coach.grade.failed")) == 6
    assert not responses


def test_gateway_size_rejected_before_submission(
    client: TestClient, session: Session, transport: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """网关材料过长时仍可编辑。client 为客户端，session 为会话，transport 为 HTTP 替身，monkeypatch 为环境替换器，无返回，失败抛 AssertionError。"""
    domain.seed(session, "shop-a")
    session.commit()
    monkeypatch.setenv("COACH_MODEL_MODE", "gateway")
    plan = client.post("/api/plan", json={"goal": EXAM["goal"], "count": 8}).json()
    rows = [session.get(Source, source["id"]) for source in plan["selected"]]
    transport["responses"].append(completion({
        "items": [{"prompt": row.question, "reference": row.body} for row in rows],
    }))
    draft = client.post("/api/exams", json=EXAM | {"count": 8}).raise_for_status().json()
    path = "/api/exams/" + draft["id"]
    answers = {item["id"]: "答题" * 1200 for item in draft["questions"]}
    result = client.post(path + "/submit", json={"version": 1, "answers": answers})
    assert result.status_code == 422 and "上限" in result.json()["detail"]
    assert client.get(path).json()["status"] == "draft"
    assert client.post(path + "/submit", json={"version": 1, "answers": dict.fromkeys(answers, "请先核对。")}).is_success
    assert len(transport["requests"]) == 1


def test_p02_keyword_chunk_stays_bound_to_published_article(
    client: TestClient, transport: dict,
) -> None:
    """核验同一文章的不同检索命中片段。client 为客户端，transport 为 HTTP 替身，无返回，失败抛 AssertionError。"""
    keyword_hit = PUBLISHED | {"chunk_id": "segment-two", "chunk_text": "随包查收。"}
    transport["responses"].extend([{"items": [keyword_hit]}, {"items": [PUBLISHED]}, PUBLISHED, PUBLISHED])
    assert client.post("/api/sources/sync", json={"q": "查收"}).is_success
    assert client.post("/api/sources/sync", json={}).json()["changed"] == 0
    draft = client.post("/api/exams", json=EXAM | {"count": 2}).raise_for_status().json()
    assert all(item["source"]["chunk_id"] == "segment-two" for item in draft["questions"])
    assert not transport["responses"]
