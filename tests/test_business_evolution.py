"""销售训练营业务复审。按空库、来源隔离、实际向量检索、评分与并发失败逐层核验。"""

import json
import os
import secrets
from time import perf_counter

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import coach_ai, coach_index, domain, llm
from app.coach_store import Exam, Grade, Source, SourceVector

PRODUCT = "RIVER-BIKE-42"
GOAL = "帮助第一次骑行的访客选择合适的装备并回应顾虑"
TRAINING = {"product_id": PRODUCT, "goal": GOAL, "min_confidence": 0.8, "count": 1}
MATERIALS = [
    ("骑行装备", "第一次骑行应该怎样选头盔？", "请先测量头围，再按尺码表选择并试戴。"),
    ("雨天安排", "下雨以后还能正常骑车吗？", "先确认路线和天气预警，恶劣天气应取消骑行。"),
    ("还车时间", "如果不能按时归还该怎么办？", "请提前在站内申请延期并等待门店确认。"),
]


def publish(operator: TestClient, reviewer: TestClient, index: int, product: str = PRODUCT) -> dict:
    """用 operator、reviewer 两个测试客户端发布第 index（整数）条样本到 product（商品字符串），返回审核结果，失败抛 HTTPStatusError。"""
    scene, question, body = MATERIALS[index]
    data = {"product_id": product, "source": f"骑行手册-{index}", "scene": scene, "confidence": 0.93,
            "question": question, "body": body, "kind": "article" if index != 1 else "chunk"}
    result = operator.post("/api/sources/local", json=data).raise_for_status().json()
    return reviewer.post("/api/sources/local/" + result["id"] + "/review", json={
        "version": result["version"], "approved": True, "reason": "已对照合成手册"}).raise_for_status().json()


def configure(monkeypatch: pytest.MonkeyPatch) -> None:
    """为隔离验证设置明确的语义路径。monkeypatch 为 pytest 环境补丁，无返回，无业务异常。"""
    monkeypatch.setenv("COACH_RETRIEVAL_MODE", "semantic")
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("ATLAS_LLM_MODEL", "qwen2.5:3b")


def success(response) -> dict:
    """校验测试响应 response（httpx.Response），返回 JSON 字典，错误时仅输出公开错误并抛 AssertionError。"""
    assert response.status_code in {200, 201}, response.text
    return response.json()


@pytest.mark.skipif(os.getenv("ATLAS_LLM_LIVE") != "1", reason="独立启用已授权的本机 Ollama 合成业务测试")
def test_live_assessment(operator_client: TestClient, reviewer_client: TestClient, session: Session,
                         monkeypatch: pytest.MonkeyPatch) -> None:
    """以运营、主管客户端、隔离会话 session、补丁 monkeypatch 调用回环 BGE 和 Qwen，验证索引至逐题评审，无返回，失败抛 AssertionError。"""
    run_live(operator_client, reviewer_client, session, monkeypatch, "cli")


@pytest.mark.skipif(os.getenv("ATLAS_LLM_LIVE") != "1", reason="需显式启用仅限回环的本地兼容接口")
def test_live_ollama_structured(operator_client: TestClient, reviewer_client: TestClient, session: Session,
                                monkeypatch: pytest.MonkeyPatch) -> None:
    """用运营、主管客户端、隔离 session 和补丁 monkeypatch 核对真实结构化解码路径，无返回，失败抛 AssertionError。"""
    run_live(operator_client, reviewer_client, session, monkeypatch, "appkey")


def run_live(operator_client: TestClient, reviewer_client: TestClient, session: Session,
             monkeypatch: pytest.MonkeyPatch, expected: str) -> None:
    """使用运营和主管客户端、隔离 session、环境替换器 monkeypatch 和指定 expected 模式，验证真实模型完整链路，无返回，失败抛 AssertionError。"""
    assert os.environ["OLLAMA_HOST"] in {"http://127.0.0.1:11544", "http://127.0.0.1:11434"}
    configure(monkeypatch)
    if expected == "appkey":
        monkeypatch.setenv("ATLAS_LLM_MODE", "appkey")
        monkeypatch.setenv("ATLAS_LLM_BASE_URL", os.environ["OLLAMA_HOST"] + "/v1")
        monkeypatch.setenv("ATLAS_LLM_APPKEY", secrets.token_hex(20))
    actual = llm.complete

    def trace(body: dict, timeout: float | None = None) -> dict:
        """转发真实 body 字典和 timeout 秒数，打印非敏感阶段及计数并返回回执，模型异常透传。"""
        stage = list(json.loads(body["messages"][1]["content"]))
        started = perf_counter()
        response = actual(body, timeout=timeout)
        print("模型回执", stage, response.get("source"), response.get("model"), response.get("usage"),
              round(perf_counter() - started, 2), flush=True)
        assert response["source"] == expected and response["model"] == "qwen2.5:3b"
        return response

    monkeypatch.setattr(llm, "complete", trace)
    for index in range(3):
        publish(operator_client, reviewer_client, index)
    monkeypatch.setenv("ATLAS_ENV", "production")
    start = perf_counter()
    progress = success(operator_client.post("/api/sources/index", json={"product_id": PRODUCT}))
    assert progress["total"] == progress["indexed"] == 3 and progress["pending"] == 0
    print("实测索引", progress, round(perf_counter() - start, 2), flush=True)
    draft = success(operator_client.post("/api/exams", json=TRAINING | {"difficulty": "medium", "count": 2}))
    plan = draft["plan"]
    assert plan["planner"]["mode"] == expected and len(plan["rounds"]) >= 3
    assert plan["generation"]["mode"] == expected and plan["dimensions"] == 1024
    question = draft["questions"][0]
    assert "reference" not in question and "evidence" not in question
    print("实测规划", plan["topics"], plan["rounds"], plan["mmr"], "题干", question["prompt"], flush=True)
    assert draft["assessment"] and not draft["sample"] and len(draft["questions"]) == 2
    source = session.get(Source, question["source"]["id"])
    path = "/api/exams/" + draft["id"]
    answer = "您好，方便介绍一下您的骑行安排吗？" + source.body + "我可以为您查阅门店说明。"
    submitted = success(operator_client.post(path + "/submit", json={
        "version": draft["version"], "answers": {question["id"]: answer, draft["questions"][1]["id"]: "我会先核实您的需求，再查看门店的说明。"}}))
    assert source.body in submitted["questions"][0]["reference"]
    graded = success(operator_client.post(path + "/grade", json={"version": submitted["version"]}))
    item = graded["grades"][0]["items"][0]
    assert item["provenance"]["mode"] == expected and set(item["dimensions"]) == set(coach_ai.DIMENSIONS)
    items = graded["grades"][0]["items"]
    assert len(items) == 2 and all(result["provenance"]["mode"] == expected for result in items)
    assert graded["score"] == pytest.approx(sum(result["score"] for result in items) / 2, abs=0.05)
    print("第二题实测", items[1]["dimensions"], "题干", draft["questions"][1]["prompt"], flush=True)
    print("实测评审", item["dimensions"], graded["score"], "总耗时秒", round(perf_counter() - start, 2), flush=True)


def test_empty_catalog_and_sample_segregation(
    client: TestClient, operator_client: TestClient, reviewer_client: TestClient,
    other_client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """以两店管理、运营和主管客户端、会话 session 及环境补丁 monkeypatch 检查空库和样本隔离，无返回，失败抛 AssertionError。"""
    assert success(client.get("/api/products"))["items"] == []
    assert success(client.post("/api/plan", json=TRAINING))["selected"] == []
    domain.seed(session, "shop-a")
    session.commit()
    assert success(client.get("/api/products"))["items"][0] == {
        "product_id": "TRAVEL-01", "mode": "local", "active": 18, "sample": True}
    publish(operator_client, reviewer_client, 0)
    row = publish(operator_client, reviewer_client, 1, "TRAVEL-01")
    page = success(client.get("/api/products?limit=1"))
    assert page["total"] == 2 and page["items"][0]["product_id"] == PRODUCT
    assert success(client.get("/api/products?offset=20"))["total"] == 2
    assert success(other_client.get("/api/products"))["items"] == []
    result = success(client.post("/api/plan", json=TRAINING | {"product_id": "TRAVEL-01", "count": 10}))
    assert not result["sample"] and [item["id"] for item in result["selected"]] == [row["source_id"]]
    success(client.post(f"/api/sources/{row['source_id']}/withdraw", json={"version": 1}))
    assert not success(client.post("/api/plan", json=TRAINING | {"product_id": "TRAVEL-01"}))["selected"]
    monkeypatch.setenv("ATLAS_ENV", "production")
    assert success(client.get("/api/sources?product_id=TRAVEL-01"))["total"] == 1
    with pytest.raises(HTTPException) as caught:
        domain.seed(session, "shop-b")
    assert caught.value.status_code == 403


def install_contract(monkeypatch: pytest.MonkeyPatch, dimension_error: bool = False) -> list[dict]:
    """注入可追溯的向量与模型协议替身。monkeypatch 为测试补丁，dimension_error 指是否模拟维度异常，返回实际请求列表，错误材料抛 AssertionError。"""
    configure(monkeypatch)
    calls = []

    def embeddings(path: str, body: dict | None = None) -> dict:
        """根据 path 字符串和可选 body 字典返回合成向量回执，协议错误抛 AssertionError。"""
        if path == "/api/tags":
            return {"models": [{"name": "bge-m3:latest", "digest": "a" * 64}]}
        assert path == "/api/embed" and body["truncate"] is False
        assert all(row[2] not in json.dumps(body, ensure_ascii=False) for row in MATERIALS)
        vectors = []
        for text in body["input"]:
            vector = [0.0] * (4 if dimension_error else 1024)
            axis = 1 if "雨" in text else 2 if "归还" in text else 0
            vector[axis] = 1.0
            vectors.append(vector)
        calls.append(body)
        return {"embeddings": vectors, "model": body["model"]}

    def complete(body: dict, timeout: float | None = None) -> dict:
        """接收请求字典 body 和可选超时秒数 timeout，返回受控模型回执，非法材料抛 AssertionError。"""
        assert timeout and body["response_format"]["type"] == "json_schema"
        calls.append(body)
        data = json.loads(body["messages"][1]["content"])
        if "培训目标" in data:
            assert set(data) == {"培训目标", "可用场景"}
            result = {"topics": ["首次骑行如何挑选防护装备", "下雨时安排行程"]}
        elif "考题材料" in data:
            assert body["temperature"] == 0.7
            assert all(row[2] not in json.dumps(data, ensure_ascii=False) for row in MATERIALS)
            result = {"items": [{"prompt": item["问题"] + "请回应并提出下一步建议。",
                                  "opening": "您好。", "closing": "需要我再核实吗？"} for item in data["考题材料"]]}
        else:
            assert body["temperature"] == 0.3 and len(data["答卷"]) == 1
            answer = data["答卷"][0]["answer"]
            values = (8, 7, 9, 6, 10) if "头盔" in answer else (3, 4, 5, 6, 7)
            result = {"dimensions": dict(zip(coach_ai.DIMENSIONS, values, strict=True)),
                      "reasons": dict.fromkeys(coach_ai.DIMENSIONS, "已核对本题作答和批准资料")}
        return {"source": "cli", "model": "qwen2.5:3b", "choices": [
            {"message": {"content": json.dumps(result)}, "finish_reason": "stop"}]}

    monkeypatch.setattr(coach_index, "embedding_request", embeddings)
    monkeypatch.setattr(llm, "complete", complete)
    return calls


def test_real_catalog_path_with_contracts(
    operator_client: TestClient, reviewer_client: TestClient, other_client: TestClient,
    session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """使用运营、主管和他店客户端、数据库会话 session 与补丁 monkeypatch 验证全链路和逐题聚合，无返回，失败抛 AssertionError。"""
    calls = install_contract(monkeypatch)
    for i in range(3):
        publish(operator_client, reviewer_client, i)
    monkeypatch.setenv("ATLAS_ENV", "production")
    payload = {"product_id": PRODUCT, "limit": 2}
    assert operator_client.post("/api/plan", json=TRAINING).status_code == 409
    assert other_client.post("/api/sources/index", json=payload).status_code == 404
    assert not calls
    first = success(operator_client.post("/api/sources/index", json=payload))
    assert first["indexed"] == 2 and first["pending"] == 1
    assert success(operator_client.post("/api/sources/index", json=payload))["processed"] == 1
    assert success(operator_client.post("/api/sources/index", json=payload))["processed"] == 0
    assert session.scalar(select(func.count()).select_from(SourceVector)) == 3
    draft = success(operator_client.post("/api/exams", json=TRAINING | {"difficulty": "hard", "count": 2}))
    assert draft["product_id"] == PRODUCT and draft["assessment"] and not draft["sample"]
    plan = draft["plan"]
    assert len(plan["rounds"]) == 3 and plan["planner"]["mode"] == "cli" and plan["dimensions"] == 1024
    assert plan["baseline"]["count"] == plan["mmr"]["count"] == 2
    assert all(row[2] not in json.dumps(draft, ensure_ascii=False) for row in MATERIALS)
    path = "/api/exams/" + draft["id"]
    question_ids = [item["id"] for item in draft["questions"]]
    answers = dict(zip(question_ids, ["为您确认头盔尺码。", "谢谢。"], strict=True))
    final = success(operator_client.post(path + "/submit", json={"version": 1, "answers": answers}))
    assert all(q["evidence"] in q["reference"] and q["reference"].startswith("您好。") for q in final["questions"])
    grade = success(operator_client.post(path + "/grade", json={"version": 2}))
    items = grade["grades"][0]["items"]
    assert [item["score"] for item in items] == [80, 50] and grade["score"] == 65
    assert [item["question_id"] for item in items] == question_ids
    assert len([call for call in calls if call.get("temperature") == 0.3]) == 3
    assert success(reviewer_client.get(path))["grades"][0]["items"] == items
    assert session.scalar(select(func.count()).select_from(Grade)) == 1


def test_missing_vector_and_bad_model_block_exam(
    operator_client: TestClient, reviewer_client: TestClient, monkeypatch: pytest.MonkeyPatch, session: Session,
) -> None:
    """用运营、主管客户端和会话 session、补丁 monkeypatch 验证错维、模型漂移和假规划，无返回，失败抛 AssertionError。"""
    publish(operator_client, reviewer_client, 0)
    install_contract(monkeypatch, dimension_error=True)
    payload = {"product_id": PRODUCT}
    assert operator_client.post("/api/sources/index", json=payload).status_code == 502
    assert session.scalar(select(func.count()).select_from(SourceVector)) == 0
    install_contract(monkeypatch)
    assert success(operator_client.post("/api/sources/index", json=payload))["processed"] == 1
    original = coach_index.embedding_request

    def changed(path: str, body: dict | None = None) -> dict:
        """模拟版本漂移。path 为服务路径，body 为请求体，返回更新后模型清单或向量字典，协议错误抛 AssertionError。"""
        if path == "/api/tags":
            return {"models": [{"name": "bge-m3:latest", "digest": "b" * 64}]}
        return original(path, body)

    monkeypatch.setattr(coach_index, "embedding_request", changed)
    assert operator_client.post("/api/plan", json=TRAINING).status_code == 409
    assert success(operator_client.post("/api/sources/index", json=payload))["processed"] == 1
    assert session.scalar(select(func.count()).select_from(SourceVector)) == 1

    def duplicate(body: dict, timeout: float | None = None) -> dict:
        """给 body（请求字典）和 timeout（秒）返回重复主题的合成字典，无预期异常。"""
        return {"choices": [{"message": {"content": '{"topics":["重复词","重复词"]}'}}]}

    monkeypatch.setattr(llm, "complete", duplicate)
    response = operator_client.post("/api/exams", json=TRAINING | {"difficulty": "hard"})
    assert response.status_code == 502
    assert session.scalar(select(func.count()).select_from(Exam)) == 0


def test_partial_score_retry_reuses_verified_items(
    operator_client: TestClient, reviewer_client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """以两个测试客户端、会话 session 和补丁 monkeypatch 验证第二题失败后恢复且不重复评首题，无返回，失败抛 AssertionError。"""
    install_contract(monkeypatch)
    for i in (0, 1):
        publish(operator_client, reviewer_client, i)
    monkeypatch.setenv("ATLAS_ENV", "production")
    success(operator_client.post("/api/sources/index", json={"product_id": PRODUCT}))
    draft = success(operator_client.post("/api/exams", json=TRAINING | {"count": 2, "difficulty": "medium"}))
    path = "/api/exams/" + draft["id"]
    answers = {item["id"]: f"第{n}个需求已收到。" for n, item in enumerate(draft["questions"])}
    success(operator_client.post(path + "/submit", json={"version": 1, "answers": answers}))
    original = llm.complete
    visited = []

    def fail_second(body: dict, timeout: float | None = None) -> dict:
        """发送 body（业务请求）与 timeout（秒），返回合成回执，第二题首次缺少一个有效维度以触发校验，无预期异常。"""
        visited.append(json.loads(body["messages"][-1]["content"])["答卷"][0]["answer"])
        result = original(body, timeout)
        if len(visited) == 2:
            result["choices"][0]["message"]["content"] = '{"dimensions":{},"reasons":{}}'
        return result

    monkeypatch.setattr(llm, "complete", fail_second)
    assert operator_client.post(path + "/grade", json={"version": 2}).status_code == 502
    incomplete = success(operator_client.get(path))
    assert incomplete["score"] is None and incomplete["grades"] == [] and "grade_progress" not in incomplete
    assert session.scalar(select(func.count()).select_from(Grade)) == 0
    assert len(session.get(Exam, draft["id"]).grade_progress["items"]) == 1
    retried = success(reviewer_client.post(path + "/grade", json={"version": 2}))
    assert len(retried["grades"][0]["items"]) == 2 and len(visited) == 3
    assert visited[0] != visited[1] and visited[1] == visited[2]
    session.expire_all()
    assert session.get(Exam, draft["id"]).grade_progress is None


def test_production_cannot_promote_practice(
    client: TestClient, reviewer_client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """以管理员、主管客户端、会话 session 和环境补丁 monkeypatch 检查正式环境拒绝样本与旧练习，无返回，失败抛 AssertionError。"""
    domain.seed(session, "shop-a")
    session.commit()
    draft = success(client.post("/api/exams", json={"goal": "了解服务包", "count": 1, "difficulty": "easy"}))
    assert draft["sample"] and not draft["assessment"]
    path = "/api/exams/" + draft["id"]
    success(client.post(path + "/submit", json={"version": 1, "answers": {draft["questions"][0]["id"]: "请核实。"}}))
    monkeypatch.setenv("ATLAS_ENV", "production")
    assert reviewer_client.post(path + "/grade", json={"version": 2}).status_code == 409
    assert success(client.get("/api/sources"))["items"] == []
    assert client.post("/api/plan", json={"goal": "无商品"}).status_code == 422
    assert client.post("/api/sources/sync", json={}).status_code == 422
    assert client.post("/api/exams", json={"goal": "商品", "product_id": "TRAVEL-01", "difficulty": "easy"}).status_code == 409
    assert session.scalar(select(func.count()).select_from(Grade)) == 0


def test_revoke_while_embedding(
    operator_client: TestClient, reviewer_client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """以运营、主管客户端、会话 session 和替换器 monkeypatch 在嵌入期间撤回，检查迟到向量不落库，无返回，失败抛 AssertionError。"""
    row = publish(operator_client, reviewer_client, 0)
    install_contract(monkeypatch)
    original = coach_index.embed

    def withdraw_here(texts: list[str], model_key: str) -> list[list[float]]:
        """在 texts 文本列表按 model_key 模型指纹完成编码后撤回，返回向量列表，撤回失败抛 AssertionError。"""
        result = original(texts, model_key)
        success(reviewer_client.post("/api/sources/" + row["source_id"] + "/withdraw", json={"version": 1}))
        return result

    monkeypatch.setattr(coach_index, "embed", withdraw_here)
    assert operator_client.post("/api/sources/index", json={"product_id": PRODUCT}).status_code == 409
    assert session.scalar(select(func.count()).select_from(SourceVector)) == 0


def test_production_rejects_unconfirmed_grader(
    operator_client: TestClient, reviewer_client: TestClient, monkeypatch: pytest.MonkeyPatch, session: Session,
) -> None:
    """使用运营、主管客户端、环境补丁 monkeypatch 与会话 session 伪造回执来源，拒绝模型替换和规则混入，无返回，失败抛 AssertionError。"""
    install_contract(monkeypatch)
    publish(operator_client, reviewer_client, 0)
    monkeypatch.setenv("ATLAS_ENV", "production")
    success(operator_client.post("/api/sources/index", json={"product_id": PRODUCT}))
    draft = success(operator_client.post("/api/exams", json=TRAINING | {"difficulty": "easy"}))
    path = "/api/exams/" + draft["id"]
    success(operator_client.post(path + "/submit", json={"version": 1, "answers": {draft["questions"][0]["id"]: "请先核实。"}}))
    original = llm.complete

    def offline_score(body: dict, timeout: float | None = None) -> dict:
        """将 body 请求字典和 timeout 秒数传给替身并替换来源，返回伪造回执，错误协议抛 AssertionError。"""
        return original(body, timeout) | {"source": "offline"}

    monkeypatch.setattr(llm, "complete", offline_score)
    assert operator_client.post(path + "/grade", json={"version": 2}).status_code == 502
    assert session.scalar(select(func.count()).select_from(Grade)) == 0
    assert success(operator_client.get(path))["status"] == "submitted"
    monkeypatch.setenv("COACH_MODEL_MODE", "local")
    assert operator_client.post(path + "/grade", json={"version": 2}).status_code == 409
    assert operator_client.post("/api/exams", json=TRAINING | {"difficulty": "hard"}).status_code == 503
    assert session.scalar(select(func.count()).select_from(Exam)) == 1


def test_postgresql_vector_query_compiles(monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    """用 monkeypatch 补丁和隔离 session 捕获生产查询并按 PostgreSQL 方言编译，不连接外部库，无返回，断言错误抛 AssertionError。"""
    from types import SimpleNamespace

    from sqlalchemy.dialects.postgresql import dialect
    from sqlalchemy.schema import CreateTable
    from sqlalchemy.sql import Select

    from app.coach_semantic import nearest

    statements = []

    def bind() -> SimpleNamespace:
        """构造 PostgreSQL 方言容器。无参数，返回 SimpleNamespace，无预期异常。"""
        return SimpleNamespace(dialect=dialect())

    def capture(statement: Select) -> list:
        """将 SQLAlchemy 查询对象 statement 编译并保存，返回空结果列表，无法编译抛 CompileError。"""
        statements.append(str(statement.compile(dialect=dialect())))
        return []

    monkeypatch.setattr(session, "get_bind", bind)
    monkeypatch.setattr(session, "scalars", capture)
    scope = coach_index.pool_scope("shop-a", PRODUCT, "local", False)
    nearest(session, scope, "bge-m3:latest@digest", [1.0] + [0.0] * 1023)
    sql, = statements
    assert "<=>" in sql and "LIMIT" in sql and "JOIN coach_source_vectors" in sql
    assert "coach_sources.shop_id =" in sql and "coach_sources.product_id =" in sql
    assert "coach_source_vectors.version = coach_sources.version" in sql
    assert "VECTOR(1024)" in str(CreateTable(SourceVector.__table__).compile(dialect=dialect()))
