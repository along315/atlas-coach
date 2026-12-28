"""利用并发请求和真实事务检查组卷、评分与复核的互斥和接管能力。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import domain
from app.coach_store import Creation, Exam, Grade
from app.core import Actor

BODY = {"goal": "介绍服务包", "difficulty": "easy", "count": 1, "request_id": "exam-concurrency"}


def test_catalog_change_during_generation(
    client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """在出题时并发撤回与重复请求。client 为管理员客户端，session 为隔离会话，monkeypatch 为依赖替换器。无返回，失败抛 AssertionError。"""
    domain.seed(session, "shop-a")
    session.commit()
    started, resume = Event(), Event()
    original = domain.generate

    def blocked(me: Actor, mode: str, model: str, difficulty: str, selected: list) -> tuple[list, dict]:
        """暂缓生成。me 为身份，mode、model、difficulty 为模式、模型和难度文本，selected 为来源列表，返回题目列表和执行回执，同步超时抛 AssertionError。"""
        started.set()
        assert resume.wait(8)
        return original(me, mode, model, difficulty, selected)

    monkeypatch.setattr(domain, "generate", blocked)
    source = client.post("/api/plan", json={"goal": BODY["goal"], "count": 1}).json()["selected"][0]
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(client.post, "/api/exams", json=BODY)
        try:
            assert started.wait(8)
            assert client.post("/api/exams", json=BODY).status_code == 409
            assert client.post("/api/sources/" + source["id"] + "/withdraw", json={"version": 1}).is_success
        finally:
            resume.set()
        assert task.result().status_code == 409
    assert session.scalar(select(func.count()).select_from(Exam)) == 0
    assert session.scalar(select(func.count()).select_from(Creation)) == 0
    fresh = client.post("/api/exams", json=BODY).raise_for_status().json()
    assert fresh["questions"][0]["source"]["id"] != source["id"]


def test_expired_grader_cannot_overwrite_successor(
    client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """接管超时评分并阻断迟到写入。client 为学员客户端，session 为隔离会话，monkeypatch 为依赖替换器。无返回，失败抛 AssertionError。"""
    domain.seed(session, "shop-a")
    session.commit()
    draft = client.post("/api/exams", json=BODY).raise_for_status().json()
    path = "/api/exams/" + draft["id"]
    submit = client.post(path + "/submit", json={"version": 1, "answers": {draft["questions"][0]["id"]: "为您查阅。"}})
    assert submit.status_code == 200
    original = domain.evaluate
    started, resume = Event(), Event()

    def delayed(me: Actor, mode: str, model: str, questions: list, answers: dict) -> dict:
        """挂起首个评分请求。me 为身份，mode、model 为模式和模型字符串，questions 为快照列表，answers 为答案映射。返回评分字典，超时抛 AssertionError。"""
        started.set()
        assert resume.wait(8)
        return original(me, mode, model, questions, answers)

    monkeypatch.setattr(domain, "evaluate", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(client.post, path + "/grade", json={"version": 2})
        try:
            assert started.wait(8)
            assert client.post(path + "/grade", json={"version": 2}).status_code == 409
            session.execute(update(Exam).where(Exam.id == draft["id"]).values(lease_until=1.0))
            session.commit()
            monkeypatch.setattr(domain, "evaluate", original)
            assert client.post(path + "/grade", json={"version": 2}).status_code == 200
        finally:
            resume.set()
        assert task.result().status_code == 409
    assert session.scalar(select(func.count()).select_from(Grade)) == 1
    assert client.get(path).json()["version"] == 3
    assert session.get(Exam, draft["id"]).lease is None
