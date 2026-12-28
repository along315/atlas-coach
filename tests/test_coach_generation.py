"""隔离验证销售训练营的题目纠正流程。保留共享适配器结构校验，拦截实际传输。"""

import json
from threading import Event

import pytest
from fastapi import HTTPException

from app import coach_ai, llm
from app.coach_store import Source
from app.core import Actor

MODEL = "qwen2.5:3b"
STUDENT = Actor(user_id="student", role="agent", shop_id="shop-a", name="测试学员")


def sources() -> list[Source]:
    """无参数，返回两条顺序固定的独立审核题源列表，不接触生产数据，无预期异常。"""
    return [
        Source(id="first", article_id="luggage", kind="article", scene="衣物寄存",
               question="出发前能寄存外套吗？", body="请在检票前向服务台出示凭证。"),
        Source(id="second", article_id="return", kind="chunk", scene="行李返还",
               question="返程后在哪取回物品？", body="请携带存根在到达大厅办理领取。"),
    ]


def raw_reply(data: dict, call_id: str) -> dict:
    """封装 data（模型业务字典）和 call_id（字符串调用标识）为供应商字典，无法编码时抛 TypeError。"""
    return {"id": call_id, "model": MODEL, "usage": {"prompt_tokens": 43, "completion_tokens": 32},
            "choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": json.dumps(data, ensure_ascii=False)}}]}


def test_cli_schema_error_is_rebuilt_by_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """以 monkeypatch（pytest 环境补丁）验证 CLI 不合格批次被逐条重新命题，返回 None，校验失败抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("ATLAS_ENV", "production")
    monkeypatch.setenv("ATLAS_LLM_MODEL", MODEL)
    rows, requests = sources(), []

    def reply(chat: llm._Chat, model: str, rules: dict, structured: bool, deadline: float, cancel: Event | None) -> dict:
        """接收 CLI 对话 chat、模型名 model、工具字典 rules、结构开关 structured、截止秒 deadline 及取消事件 cancel，返回协议字典，违规抛 AssertionError。"""
        assert model == MODEL and not rules and structured and deadline > 0 and cancel is None
        assert chat.temperature == 0.7 and chat.response_format["type"] == "json_schema"
        material = json.loads(chat.messages[-1].content)
        requests.append(material)
        # 只读题材不携带答案、接待阶段或需在最终组装时附加的难度全文。
        assert "要求" not in material and "任务" not in chat.messages[-1].content
        assert all(row.body not in chat.messages[-1].content for row in rows)
        if len(requests) == 1:
            # 故意漏项并传入未知字段，由真实共享适配器拒绝这个候选。
            return raw_reply({"items": [{"prompt": "不应采纳", "未知": "内部内容"}]}, "bad-batch")
        schema = chat.response_format["json_schema"]["schema"]
        assert not schema["additionalProperties"] and set(schema["required"]) == set(coach_ai.QUESTION_FIELDS)
        row = rows[len(requests) - 2]
        assert material["单题材料"]["问题"] == row.question and "考题材料" not in material
        assert "内部内容" not in str(material)
        return raw_reply({"prompt": f"请耐心倾听旅客对{row.scene}的顾虑。", "opening": "欢迎咨询。",
                          "closing": "方便补充您的行程吗？"}, "call-" + row.id)

    monkeypatch.setattr(llm, "_cli", reply)
    items, receipt = coach_ai.generate(STUDENT, "cli", MODEL, "hard", rows)
    assert len(requests) == receipt["calls"] == 3
    assert receipt["attempts"][0]["error"] == "invalid_response"
    assert [attempt["position"] for attempt in receipt["attempts"][1:]] == [1, 2]
    assert "内部内容" not in str(receipt)
    for result, row in zip(items, rows, strict=True):
        assert result["source"]["id"] == row.id
        assert result["prompt"].count(row.question) == 1 and row.scene in result["prompt"]
        assert "耐心倾听" in result["prompt"] and result["prompt"].count("？") == 1
        assert result["prompt"].endswith(coach_ai.LEVELS["hard"][0])
        assert result["reference"] == "欢迎咨询。" + row.body + "方便补充您的行程吗？"


@pytest.mark.parametrize("rejected", ["赠送两份纪念品。", "下次可否私下联系？", "绝对能办理。", "下一步建议", "请提供５件。"])
def test_only_rejected_item_regenerated(monkeypatch: pytest.MonkeyPatch, rejected: str) -> None:
    """用 monkeypatch（pytest 补丁）和 rejected（不合规收尾文本）检查单项纠正和回执留存，返回 None，失败抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_LLM_MODE", "appkey")
    monkeypatch.setenv("ATLAS_ENV", "production")
    monkeypatch.setenv("ATLAS_LLM_MODEL", MODEL)
    monkeypatch.setenv("ATLAS_LLM_BASE_URL", "https://model.invalid/v1")
    monkeypatch.setenv("ATLAS_LLM_APPKEY", "synthetic-transport-only")
    rows, requests = sources(), []

    def exchange(body: dict, deadline: float, endpoint: tuple[str, str], cancel: Event | None) -> dict:
        """按请求 body、浮点截止秒 deadline、地址凭据对 endpoint 和取消事件 cancel 返回模拟回执字典，违规抛 AssertionError。"""
        assert endpoint[0] == "https://model.invalid/v1/chat/completions" and deadline > 0 and cancel is None
        material = json.loads(body["messages"][-1]["content"])
        requests.append(material)
        assert all(row.body not in str(material) for row in rows)
        if len(requests) == 1:
            return raw_reply({"items": [
                {"prompt": rows[0].question, "opening": "您好。", "closing": "请问您从哪里出发？"},
                {"prompt": rows[1].question, "opening": "您好。", "closing": rejected},
            ]}, "batch")
        assert len(requests) == 2 and material["单题材料"] == requests[0]["考题材料"][1]
        assert rows[0].question not in str(material) and rejected not in str(material)
        return raw_reply({"prompt": rows[1].question, "opening": "感谢咨询。", "closing": "您准备何时返程？"}, "corrected")

    monkeypatch.setattr(llm, "_exchange", exchange)
    items, receipt = coach_ai.generate(STUDENT, "appkey", MODEL, "medium", rows)
    assert all(item["prompt"].count(row.question) == 1 and item["prompt"].endswith(coach_ai.LEVELS["medium"][0])
               for item, row in zip(items, rows, strict=True))
    assert items[0]["reference"] == "您好。" + rows[0].body + "请问您从哪里出发？"
    assert items[1]["reference"] == "感谢咨询。" + rows[1].body + "您准备何时返程？"
    assert rejected not in str(receipt) and rejected not in str(items)
    assert len(requests) == receipt["calls"] == 2 and receipt["attempts"][1]["position"] == 2
    assert [attempt["receipt"]["call_id"] for attempt in receipt["attempts"]] == ["batch", "corrected"]
    assert all(attempt["receipt"]["usage"]["total_tokens"] == 75 for attempt in receipt["attempts"])


@pytest.mark.parametrize("failure", ["timeout", "configuration", "model_mismatch", "invalid_tool", "truncated"])
def test_ambiguous_or_unauthorized_failure_not_retried(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    """以 monkeypatch（pytest 补丁）模拟 failure（错误码字符串），核对未重发不明或未授权的请求，返回 None，失败抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("ATLAS_LLM_MODEL", MODEL)
    monkeypatch.setenv("COACH_RETRIEVAL_MODE", "semantic")
    calls = []

    def fail(body: dict, timeout: float) -> dict:
        """记录 body（请求字典）与 timeout（秒），总是抛 ModelError，不返回结果。"""
        calls.append((body, timeout))
        raise llm.ModelError(failure)

    monkeypatch.setattr(llm, "complete", fail)
    with pytest.raises(HTTPException) as caught:
        coach_ai.generate(STUDENT, "cli", MODEL, "medium", sources())
    assert len(calls) == 1 and caught.value.status_code == 502 and failure in caught.value.detail


@pytest.mark.parametrize("fault", ["still_unsafe", "duplicate", "leaked", "wrong_source", "unknown_key"])
def test_bad_correction_never_published(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    """借助 monkeypatch（pytest 补丁）和 fault（纠正失败类型）验证二次不合格即终止，返回 None，失败抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_ENV", "production")
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("ATLAS_LLM_MODEL", MODEL)
    rows, calls = sources(), []

    def reply(body: dict, timeout: float) -> dict:
        """记录模型 body（请求字典）和 timeout（秒），返回带指定故障的回执字典，超出纠正次数抛 AssertionError。"""
        calls.append((body, timeout))
        assert len(calls) <= 2
        question = {"prompt": rows[0].question, "opening": "您好。", "closing": "请问您的出行需求？"}
        if len(calls) == 1:
            return raw_reply({"items": [question, question | {"closing": "保证办到。"}]}, "batch") | {"source": "cli"}
        corrections = {
            "still_unsafe": {"closing": "请加微信。"}, "duplicate": {"prompt": rows[0].question},
            "leaked": {"prompt": rows[0].body}, "wrong_source": {}, "unknown_key": {"answer": "多余字段"},
        }
        corrected = question | {"prompt": rows[1].question} | corrections[fault]
        return raw_reply(corrected, "retry") | {"source": "offline" if fault == "wrong_source" else "cli"}

    monkeypatch.setattr(llm, "complete", reply)
    with pytest.raises(HTTPException) as caught:
        coach_ai.generate(STUDENT, "cli", MODEL, "medium", rows)
    assert len(calls) == 2 and caught.value.status_code == 502


def test_empty_sources_and_disguised_references(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 monkeypatch（pytest 补丁）验证空题库不发起调用，原串和规范化文本均须合规，返回 None，失败抛 AssertionError。"""
    monkeypatch.setenv("COACH_RETRIEVAL_MODE", "semantic")
    with pytest.raises(HTTPException) as empty:
        coach_ai.generate(STUDENT, "cli", MODEL, "medium", [])
    assert empty.value.status_code == 409
    for opening, closing in [("Bearer ", "synthetic-only"), ("请联系微 ", " 信顾问"), ("问候", "   "), ("…", "有何需要？")]:
        with pytest.raises(HTTPException) as rejected:
            coach_ai.validate_question({"prompt": "请核实客户情况。", "opening": opening, "closing": closing},
                                       sources()[0], sources())
        assert rejected.value.status_code == 502


def test_expired_recovery_budget_stops_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 monkeypatch（pytest 补丁）模拟批次结束后没有剩余预算，返回 None，意外发送纠正请求时抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("ATLAS_LLM_MODEL", MODEL)
    monkeypatch.setenv("COACH_RETRIEVAL_MODE", "semantic")
    clock = iter((0.0, 801.0))
    monkeypatch.setattr(coach_ai, "monotonic", clock.__next__)
    calls = []

    def expired(body: dict, timeout: float) -> dict:
        """记录 body（请求字典）与 timeout（秒），模拟无效的初次回包并抛 ModelError，不返回结果。"""
        calls.append((body, timeout))
        raise llm.ModelError("invalid_response")

    monkeypatch.setattr(llm, "complete", expired)
    with pytest.raises(HTTPException) as caught:
        coach_ai.generate(STUDENT, "cli", MODEL, "medium", sources())
    assert len(calls) == 1 and caught.value.status_code == 502 and "超时" in caught.value.detail


@pytest.mark.parametrize("context", [
    "客户已经领取外套，正在办理退回。", "旅客在哪里领取行李？", "请先取回行李再处理寄存。",
    "请耐心说明行李返还的步骤。", "礼貌地说明为什么可以寄存。", "请保证免费办理。",
])
def test_context_cannot_introduce_other_questions_or_events(context: str) -> None:
    """用 context（字符串）验证新增提问、反向先后关系和其他题源场景被阻止，返回 None，失败抛 AssertionError。"""
    rows = sources()
    with pytest.raises(HTTPException) as caught:
        coach_ai.validate_question({"prompt": rows[0].question + context,
                                    "opening": "您好。", "closing": "有其他需要吗？"}, rows[0], rows)
    assert caught.value.status_code == 502


def test_native_question_constraints_do_not_cross_batches() -> None:
    """无参数，验证原生结构化解码只接纳本次题源，不引入其他问法，无返回，约束失效抛断言异常。"""
    from pydantic_core import ValidationError
    rows = sources()
    data = {"单题材料": {"问题": rows[0].question, "场景": rows[0].scene}}
    schema = coach_ai.cli_format(data, bind_questions=True)
    verifier = llm._format(schema)
    valid = {"prompt": rows[0].question, "opening": "您好。", "closing": "您有什么偏好？"}
    verifier.validate_python(valid, strict=True)
    # 另一条问题同样审核过，但它并不属于本次单题纠正，不能互换。
    for value in (rows[1].question, "选哪种颜色比较合适？", "原问题"):
        with pytest.raises(ValidationError):
            verifier.validate_python(valid | {"prompt": value}, strict=True)


@pytest.mark.parametrize("field, placeholder", [("prompt", "原问题"), ("opening", "问候语"), ("closing", "需求追问")])
def test_reject_unfilled_instruction_fields(field: str, placeholder: str) -> None:
    """按模型字段名和占位符两个字符串检查格式示例不可发布，无返回，不拦截时抛断言异常。"""
    rows = sources()
    answer = {"prompt": rows[0].question, "opening": "您好。", "closing": "您有什么偏好？"}
    with pytest.raises(HTTPException) as failure:
        coach_ai.validate_question(answer | {field: placeholder}, rows[0], rows)
    assert failure.value.status_code == 502


def test_follow_up_cannot_be_swapped_between_questions() -> None:
    """无参数，验证题干正确但追问串题会被阻断，正常无返回，错误抛断言异常。"""
    rows = sources()
    valid = {"prompt": rows[0].question, "opening": "您好。", "closing": "您想寄存什么衣物？"}
    assert coach_ai.validate_question(valid, rows[0], rows) == valid
    with pytest.raises(HTTPException, match="其他题源"):
        coach_ai.validate_question(valid | {"closing": "您预计何时返程？"}, rows[0], rows)
