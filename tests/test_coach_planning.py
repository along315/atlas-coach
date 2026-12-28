"""验证主题规划的真实结构校验与纠正边界，仅替换传输，不启动本机模型或付费服务。"""

import json
from threading import Event

import pytest
from fastapi import HTTPException
from pydantic_core import ValidationError

from app import coach_ai, coach_semantic, llm
from app.core import Actor

ACTOR = Actor(user_id="planner", role="operator", shop_id="shop-a", name="测试教研员")
MODEL = "training-check:local"
GOAL = "协助顾客了解借阅限制和到期安排"
SCENES = ["借阅证件", "图书归还"]
PAIR = {"need": "核实读者办理借阅的资料", "concern": "协助读者处理到期还书的顾虑"}


@pytest.fixture(autouse=True)
def planning_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """使用 monkeypatch（pytest 环境补丁）指定隔离的正式规划路径，返回 None，无预期异常。"""
    monkeypatch.setenv("ATLAS_ENV", "production")
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("ATLAS_LLM_MODEL", MODEL)
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434")


def cli_results(monkeypatch: pytest.MonkeyPatch, results: list[dict]) -> list[llm._Chat]:
    """以 monkeypatch（pytest 补丁）按 results（字典列表）依次生成 CLI 传输结果，返回请求列表，越界调用抛 AssertionError。"""
    calls = []

    def respond(chat: llm._Chat, model: str, rules: dict, structured: bool, deadline: float,
                cancel: Event | None) -> dict:
        """读取 chat 对话、模型名字符串、规则字典、结构开关、截止秒与取消事件，返回传输字典，错误请求抛 AssertionError。"""
        assert model == MODEL and not rules and structured and deadline > 0 and cancel is None
        calls.append(chat)
        assert len(calls) <= len(results)
        payload = results[len(calls) - 1]
        return {"id": f"check-{len(calls)}", "model": model,
                "usage": {"prompt_tokens": 42, "completion_tokens": 17},
                "choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}}]}

    monkeypatch.setattr(llm, "_cli", respond)
    return calls


def test_planner_recovers_only_a_rejected_local_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 monkeypatch（pytest 补丁）验证真实校验器拒绝嵌套结构并只纠正一次，返回 None，证据不符抛 AssertionError。"""
    calls = cli_results(monkeypatch, [{"topics": [{"text": "不能转发的旧内容"}]}, PAIR])
    topics, receipt = coach_semantic.topics_for(ACTOR, GOAL, SCENES)
    assert len(calls) == 2 and topics == [PAIR["need"], PAIR["concern"]]
    first, second = [c.response_format["json_schema"]["schema"] for c in calls]
    assert first["properties"]["topics"]["items"]["type"] == "string"
    assert second["required"] == ["need", "concern"] and not second["additionalProperties"]
    assert all(json.loads(c.messages[-1].content) == {"培训目标": GOAL, "可用场景": SCENES} for c in calls)
    assert "不能转发的旧内容" not in str(calls[-1]) + str(receipt)
    # 第一轮用量无法通过严格校验，不能拿第二轮数字声称整个规划过程已计量。
    assert receipt["mode"] == "cli" and receipt["model"] == MODEL and receipt["calls"] == 2
    assert "usage" not in receipt and receipt["attempts"][0]["error"] == "invalid_response"
    actual = receipt["attempts"][1]["receipt"]
    assert actual["call_id"] == "check-2" and actual["usage"]["total_tokens"] == 59


@pytest.mark.parametrize("bad_pair", [
    {"need": "缺失第二个主题"}, PAIR | {"extra": "未知结构"}, PAIR | {"need": ["错误结构"]},
    PAIR | {"concern": PAIR["need"]}, PAIR | {"need": GOAL}, PAIR | {"concern": "报价 120 元"},
    PAIR | {"need": " " * 10}, PAIR | {"concern": "长" * 101},
])
def test_corrected_planning_remains_strict(monkeypatch: pytest.MonkeyPatch, bad_pair: dict) -> None:
    """借助 monkeypatch（pytest 补丁）和 bad_pair（错误主题字典）核查结构及业务边界，返回 None，放行时抛 AssertionError。"""
    calls = cli_results(monkeypatch, [{"topics": []}, bad_pair])
    with pytest.raises(HTTPException) as error:
        coach_semantic.topics_for(ACTOR, GOAL, SCENES)
    assert error.value.status_code == 502 and len(calls) == 2


@pytest.mark.parametrize(("mode", "host", "code"), [
    ("appkey", "http://127.0.0.1:11434", "invalid_response"),
    ("cli", "https://inference.invalid", "invalid_response"),
    ("cli", "http://ollama:11434", "timeout"), ("cli", "localhost", "unavailable"),
    ("cli", "[::1]", "model_mismatch"), ("cli", "localhost", "truncated"),
])
def test_remote_or_uncertain_requests_are_not_repeated(
    monkeypatch: pytest.MonkeyPatch, mode: str, host: str, code: str,
) -> None:
    """按 mode、host、code 三个字符串用 monkeypatch（pytest 补丁）模拟已发出的异常，返回 None，重复发送抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_LLM_MODE", mode)
    monkeypatch.setenv("OLLAMA_HOST", host)
    calls = []

    def fail(body: dict, timeout: float) -> dict:
        """记录 body（请求字典）与 timeout（超时秒数），始终抛 ModelError，无返回值。"""
        calls.append((body, timeout))
        raise llm.ModelError(code)

    monkeypatch.setattr(llm, "complete", fail)
    with pytest.raises(HTTPException) as error:
        coach_semantic.topics_for(ACTOR, GOAL, SCENES)
    assert len(calls) == 1 and code in error.value.detail


def test_exhausted_planning_has_no_second_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """以 monkeypatch（pytest 补丁）模拟首轮占满整个时限，返回 None，继续推理或未报超时抛 AssertionError。"""
    calls = cli_results(monkeypatch, [{"topics": []}])
    clock = iter((100.0, 400.0))
    monkeypatch.setattr(coach_semantic, "monotonic", clock.__next__)
    with pytest.raises(HTTPException) as error:
        coach_semantic.topics_for(ACTOR, GOAL, SCENES)
    assert len(calls) == 1 and "超时" in error.value.detail


@pytest.mark.parametrize("single", [False, True])
def test_question_schema_restricts_short_framing(single: bool) -> None:
    """用 single（布尔值）选择整批或单题约束，验证真实校验器的字符与长度边界，返回 None，漏过错误文本时抛 AssertionError。"""
    material = {"单题材料": {}} if single else {"考题材料": [{}]}
    validator = llm._format(coach_ai.cli_format(material))
    item = {"prompt": "请温和回应读者的顾虑。", "opening": "您好。", "closing": "您想了解哪类图书？"}
    validator.validate_python(item if single else {"items": [item]}, strict=True)
    for pair in [{"opening": "您好" * 7}, {"closing": "想了解" * 7}, {"opening": "您好。\n私信"},
                 {"closing": "请确认123件。"}, {"opening": "https://example.invalid"}]:
        modified = item | pair
        with pytest.raises(ValidationError):
            validator.validate_python(modified if single else {"items": [modified]}, strict=True)
