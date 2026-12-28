"""销售训练营应用服务。统一实施题源复核、学员隔离、交卷锁定和成绩校准。"""

import hashlib
import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from .coach_ai import (
    GENERATION_TEMPERATURE, GRADING_TEMPERATURE, encode_material, evaluate, generate, grading_material,
    aggregate_items, model_config, model_label, validate_grade, volatility,
)
from .coach_index import catalog_state, embedding_key, production, retrieval_mode, router as index_router
from .coach_semantic import semantic_plan
from .coach_retrieval import retrieve
from .coach_local import router as local_router
from .coach_sources import check_live, guard_catalog, seed, sensitive, synchronize
from .coach_store import Catalog, Creation, Exam, Grade, Review, Source, now, uid
from .core import Actor, audit, db, require

__all__ = ["router", "seed"]
router = APIRouter()
router.include_router(local_router)
router.include_router(index_router)
logger = logging.getLogger(__name__)
Student = Annotated[Actor, Depends(require("agent", "operator", "reviewer"))]
Manager = Annotated[Actor, Depends(require("operator", "reviewer"))]
Supervisor = Annotated[Actor, Depends(require("reviewer"))]
Database = Annotated[Session, Depends(db)]
Product = Annotated[str, StringConstraints(pattern=r"^[\w-]{1,100}$")]
Answer = Annotated[str, StringConstraints(max_length=2500)]
QuestionId = Annotated[str, StringConstraints(max_length=36, min_length=1)]
SUPERVISORS = {"admin", "reviewer"}


class RequestBody(BaseModel):
    """拒绝额外身份、分数、非有限值及隐式转换，字符串去除首尾空白。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True)


class SyncInput(RequestBody):
    """指定需要同步的商品和可选的关键词，禁止由客户端指定远端地址。"""

    product_id: Product = "TRAVEL-01"
    q: str = Field(default="", max_length=100)


class Revision(RequestBody):
    """限制写请求使用客户端最后读取的整数版本。"""

    version: int = Field(ge=1, le=2_147_483_647)


class PlanInput(RequestBody):
    """约束培训目标、题量和来源筛选阈值。"""

    goal: str = Field(min_length=1, max_length=300)
    product_id: Product = "TRAVEL-01"
    scene: str | None = Field(default=None, max_length=100)
    min_confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    count: int = Field(default=3, ge=1, le=10)


class ExamInput(PlanInput):
    """为检索计划指定开放题难度和可选的重试请求号。"""

    difficulty: Literal["easy", "medium", "hard"]
    request_id: str | None = Field(default=None, pattern=r"^[\w:-]{1,100}$")


class AnswersInput(Revision):
    """以题号为键更新部分答案，未出现的题保持原值。"""

    answers: dict[QuestionId, Answer] = Field(default_factory=dict, max_length=10)


class ReviewInput(Revision):
    """主管必须提供校准后总分和可追溯的理由。"""

    score: float = Field(ge=0, le=100)
    reason: str = Field(min_length=1, max_length=500)


def reject_sensitive(*values: str) -> None:
    """阻止敏感资料落库或发送。values 为待检查的字符串序列，无返回，包含敏感信息时抛 422。"""
    if any(sensitive(value) for value in values):
        raise HTTPException(422, "请去除具体金额、联系方式和密钥后再提交")


def log_failure(session: Session, me: Actor, action: str, key: str, error: Exception) -> None:
    """记录失败摘要。session 为会话，me 为身份，action 和 key 为动作与安全标识，error 为异常实例，无返回，数据库异常透传。"""
    status = error.status_code if isinstance(error, HTTPException) else 500
    # 可能涉及外部响应或学员答案，只保留类型、阶段和状态码。
    logger.warning("销售训练异常 action=%s status=%s class=%s", action, status, type(error).__name__)
    audit(session, me, action, key, {"status": status, "type": type(error).__name__})
    session.commit()


@router.get("/sources")
def list_sources(session: Database, me: Student, product_id: Product = "TRAVEL-01",
                 limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    """列出题源元数据。session 为会话，me 为身份，product_id 为商品编号，limit 和 offset 为分页整数。返回列表及模式，配置或数据库异常透传。"""
    catalog, sample = catalog_state(session, me.shop_id, product_id)
    mode = catalog.mode if catalog else "local"
    scope = (Source.shop_id == me.shop_id, Source.product_id == product_id, Source.mode == mode, Source.is_sample.is_(sample))
    items = session.scalars(select(Source).options(defer(Source.body), defer(Source.question))
                            .where(*scope).order_by(Source.active.desc(), Source.scene, Source.article_id,
                                                    Source.kind).offset(offset).limit(limit))
    scenes = session.scalars(select(Source.scene).where(*scope, Source.active.is_(True))
                             .distinct().order_by(Source.scene).limit(200))
    return {
        "mode": mode, "model_mode": model_config()[0], "scenes": list(scenes),
        "retrieval_mode": retrieval_mode(), "production": production(), "sample": sample,
        "items": [item.public() for item in items],
        "total": session.scalar(select(func.count()).select_from(Source).where(*scope)),
    }


@router.post("/sources/sync")
def sync_sources(body: SyncInput, session: Database, me: Manager) -> dict:
    """同步审核来源。body 为同步参数，session 为会话，me 为管理身份，返回同步计数，外部异常或目录并发更新抛 HTTPException。"""
    if production() and "product_id" not in body.model_fields_set:
        raise HTTPException(422, "正式同步必须指定商品")
    reject_sensitive(body.q)
    try:
        return synchronize(session, me, body.product_id, body.q)
    except HTTPException as error:
        session.rollback()
        log_failure(session, me, "coach.sources.failed", body.product_id, error)
        raise


@router.post("/sources/{source_id}/withdraw")
def withdraw(source_id: str, body: Revision, session: Database, me: Manager) -> dict:
    """停用同一发布的文章和片段。source_id 为题源字符串，body 为版本，session 为会话，me 为管理身份。返回题源，越权或过期抛 HTTPException。"""
    row = session.scalar(select(Source).where(Source.id == source_id, Source.shop_id == me.shop_id))
    if not row:
        raise HTTPException(404, "题源不存在或不可访问")
    catalog = session.get(Catalog, (me.shop_id, row.product_id))
    if not catalog or catalog.mode != row.mode or not row.active or row.version != body.version:
        raise HTTPException(409, "题源已变更或已停用")
    guard_catalog(session, me, row.product_id, catalog.revision, True)
    result = session.execute(update(Source).where(
        Source.shop_id == me.shop_id, Source.mode == row.mode, Source.product_id == row.product_id,
        Source.article_id == row.article_id, Source.version == body.version, Source.active.is_(True),
    ).values(active=False, withdrawn=True))
    if not result.rowcount:
        raise HTTPException(409, "题源已由另一操作撤回")
    audit(session, me, "coach.sources.withdraw", row.id, {"version": row.version, "rows": result.rowcount})
    session.commit()
    return row.public()


def make_plan(session: Session, me: Actor, body: PlanInput) -> tuple[dict, list[Source], int]:
    """按身份获得题源计划。session 为会话，me 为身份，body 为筛选对象，返回计划、来源和目录修订号，敏感文本抛 HTTPException。"""
    if production() and "product_id" not in body.model_fields_set:
        raise HTTPException(422, "正式考核必须指定商品")
    reject_sensitive(body.goal, body.scene or "")
    catalog, sample = catalog_state(session, me.shop_id, body.product_id)
    revision = catalog.revision if catalog else 0
    mode = catalog.mode if catalog else "local"
    if retrieval_mode() == "semantic":
        plan, selected = semantic_plan(session, me, body.product_id, mode, sample, body.goal, body.scene or None,
                                       body.min_confidence, body.count)
    else:
        plan, selected = retrieve(session, me.shop_id, body.product_id, mode, body.goal,
                                  body.scene or None, body.min_confidence, body.count, sample=sample)
        plan.update(retrieval_mode="lexical", planner={"mode": "rule", "model": "intent-lexical-v1"},
                    embedding_model=None, dimensions=None, sample=sample)
    plan.update(product_id=body.product_id, assessment=production())
    if catalog and session.scalar(select(Catalog.revision).where(
            Catalog.shop_id == me.shop_id, Catalog.product_id == body.product_id)) != revision:
        raise HTTPException(409, "规划期间题库发生变化，请重新规划")
    return plan, selected, revision


@router.post("/plan")
def preview(body: PlanInput, session: Database, me: Student) -> dict:
    """预览主题检索与固定基线。body 为计划参数，session 为会话，me 为身份。返回计划字典，输入或数据库异常透传。"""
    return make_plan(session, me, body)[0]


def find_exam(session: Session, me: Actor, exam_id: str) -> Exam:
    """按身份读取试卷。session 为会话，me 为操作者，exam_id 为试卷标识。返回试卷，跨店、越权和不存在均抛 404。"""
    statement = select(Exam).where(Exam.shop_id == me.shop_id, Exam.id == exam_id)
    if me.role in SUPERVISORS:
        statement = statement.where((Exam.student_id == me.user_id) | (Exam.status != "draft"))
    else:
        statement = statement.where(Exam.student_id == me.user_id)
    record = session.scalar(statement.execution_options(populate_existing=True))
    if not record:
        audit(session, me, "coach.exam.denied", "exam", {"status": 404})
        session.commit()
        raise HTTPException(404, "答卷不存在或不可访问")
    return record


def summary(record: Exam) -> dict:
    """构造答卷摘要。record 为试卷对象，返回公开字段字典，无业务异常。"""
    fields = ("id", "goal", "difficulty", "status", "version", "student", "student_id",
              "created_at", "submitted_at", "score", "original_score")
    source = record.questions[0]["source"] if record.questions else {}
    # 历史版本缺少用途证据时保守标为练习，不能通过切换环境把旧卷变成正式成绩。
    return {key: getattr(record, key) for key in fields} | {
        "question_count": len(record.questions), "product_id": record.plan.get("product_id", source.get("product_id")),
        "sample": record.plan.get("sample", any(q["source"].get("reviewer") == "合成审核员" for q in record.questions)),
        "assessment": record.plan.get("assessment") is True,
    }


def detail(session: Session, record: Exam) -> dict:
    """序列化已授权答卷。session 为会话，record 为试卷，返回快照、评分、校准和波动字典，数据库异常透传。"""
    questions = []
    for question in record.questions:
        # 采用明确的可见字段集合，防止以后在快照上添加内部字段时被草稿接口透传。
        item = {key: question[key] for key in ("id", "prompt", "source")}
        item["answer"] = record.answers.get(item["id"], "")
        if record.status != "draft":
            item.update(reference=question["reference"], evidence=question["evidence"])
        questions.append(item)
    common = ("id", "operator", "operator_id", "created_at", "version")
    grades, reviews = [], []
    for model, target, fields in [
        (Grade, grades, ("score", "dimensions", "reasons", "model", "temperature", "provenance")),
        (Review, reviews, ("old_score", "new_score", "reason")),
    ]:
        rows = session.scalars(select(model).where(
            model.shop_id == record.shop_id, model.exam_id == record.id, model.version <= record.version
        ).order_by(model.version))
        target.extend({key: getattr(row, key) for key in common + fields} for row in rows)
    for grade in grades:
        receipt = dict(grade["provenance"])
        grade["items"] = receipt.pop("items", [])
        grade["provenance"] = receipt
    return summary(record) | {
        "plan": record.plan, "questions": questions, "grades": grades, "reviews": reviews,
        "volatility": volatility([grade["score"] for grade in grades]), "model_mode": record.model_mode,
        "model": model_label(record.model, record.plan["generation"]), "requested_model": record.model,
        "generation_temperature": record.plan["generation"].get("temperature", GENERATION_TEMPERATURE),
    }


@router.get("/exams")
def list_exams(session: Database, me: Student, scope: Literal["mine", "review"] = "mine",
               offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)) -> dict:
    """分页查询本人或主管工作台。session 为会话，me 为身份，scope 为范围字符串，offset、limit 为分页整数。返回摘要列表，越权抛 403。"""
    filters = [Exam.shop_id == me.shop_id]
    if production():
        # 历史练习与样本不加入正式考核列表，仍保留原始档案以便对账。
        filters.extend([Exam.plan["assessment"].as_boolean().is_(True), Exam.plan["sample"].as_boolean().is_(False)])
    if scope == "review":
        if me.role not in SUPERVISORS:
            raise HTTPException(403, "仅主管可查看复核队列")
        filters.append(Exam.submitted_at.is_not(None))
        time_column = Exam.submitted_at
    else:
        filters.append(Exam.student_id == me.user_id)
        time_column = Exam.created_at
    items = session.scalars(select(Exam).where(*filters).options(defer(Exam.answers))
                            .order_by(time_column.desc(), Exam.id).offset(offset).limit(limit))
    return {
        "items": [summary(item) for item in items],
        "total": session.scalar(select(func.count()).select_from(Exam).where(*filters)),
    }


@router.get("/exams/{exam_id}")
def get_exam(exam_id: str, session: Database, me: Student) -> dict:
    """读取授权答卷。exam_id 为试卷编号，session 为会话，me 为身份，返回详情字典，资源不可见抛 404。"""
    return detail(session, find_exam(session, me, exam_id))


def claim_creation(session: Session, me: Actor, request_id: str, fingerprint: str) -> str:
    """争取唯一组卷租约。session 为会话，me 为身份，request_id 与 fingerprint 为请求编号和参数摘要，返回令牌字符串，冲突抛 409。"""
    token, stamp = uid(), time.time()
    key = (me.shop_id, me.user_id, request_id)
    previous = session.get(Creation, key)
    if previous is None:
        session.add(Creation(shop_id=me.shop_id, student_id=me.user_id, request_id=request_id,
                             request_hash=fingerprint, token=token, expires=stamp + 1200))
    else:
        result = session.execute(update(Creation).where(
            Creation.shop_id == me.shop_id, Creation.student_id == me.user_id, Creation.request_id == request_id,
            Creation.request_hash == fingerprint, Creation.expires <= stamp,
        ).values(token=token, expires=stamp + 1200))
        if not result.rowcount:
            raise HTTPException(409, "请求正在组卷或参数已变更，请稍后刷新")
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(409, "相同请求正在组卷，请稍后刷新") from error
    return token


@router.post("/exams")
def create_exam(body: ExamInput, session: Database, me: Student) -> dict:
    """按审核来源创建试卷。body 为组卷参数，session 为会话，me 为身份。返回新卷或同参重放，题源不足、并发冲突、模型错误抛 HTTPException。"""
    request_id = body.request_id or uid()
    fingerprint = hashlib.sha256(body.model_dump_json(exclude={"request_id"}).encode()).hexdigest()
    statement = select(Exam).where(Exam.shop_id == me.shop_id, Exam.student_id == me.user_id,
                                   Exam.request_id == request_id)
    existing = session.scalar(statement)
    if existing:
        if production() and existing.plan.get("assessment") is not True:
            raise HTTPException(409, "该请求号已用于历史练习，请使用新的正式考核编号")
        if existing.request_hash != fingerprint:
            raise HTTPException(409, "请求号已用于不同组卷参数")
        return detail(session, existing)
    token = claim_creation(session, me, request_id, fingerprint)
    owned = (Creation.shop_id == me.shop_id, Creation.student_id == me.user_id,
             Creation.request_id == request_id, Creation.token == token)
    try:
        # 两次查询之间可能刚好有另一请求完成落卷并释放租约，必须在耗费模型资源前复核。
        existing = session.scalar(statement)
        if existing:
            if production() and existing.plan.get("assessment") is not True:
                raise HTTPException(409, "该请求号已用于历史练习，请使用新的正式考核编号")
            if existing.request_hash != fingerprint:
                raise HTTPException(409, "请求号已用于不同组卷参数")
            session.execute(delete(Creation).where(*owned))
            session.commit()
            return detail(session, existing)
        plan, selected, revision = make_plan(session, me, body)
        if len(selected) < body.count:
            raise HTTPException(409, f"仅有 {len(selected)} 条符合条件的审核资料，请调整题数或筛选")
        mode, model = model_config()
        session.commit()
        check_live(me, selected)
        questions, receipt = generate(me, mode, model, body.difficulty, selected)
        plan["generation"] = receipt | {"temperature": GENERATION_TEMPERATURE}
        if mode != "local":
            # 组卷阶段就为每题保留基本作答空间，防止过长的材料导致任何答案都无法交卷。
            encode_material(grading_material(questions, {item["id"]: "答" * 100 for item in questions}))
        # 模型调用可能持续较长时间，完成后再向 P02 核对，避免期间发生撤回或重新发布。
        check_live(me, selected)
        if plan["retrieval_mode"] == "semantic" and embedding_key() != (
                plan["embedding_model"] + "@" + plan["embedding_version"]):
            raise HTTPException(409, "出题期间索引模型发生变化，请重新规划")
        if production() and (mode, model) != model_config():
            raise HTTPException(409, "考官模型配置发生变化，请重新组卷")
        guard_catalog(session, me, body.product_id, revision, False)
        if not session.execute(delete(Creation).where(*owned, Creation.expires > time.time())).rowcount:
            raise HTTPException(409, "组卷租约已失效，请刷新或重试")
        record = Exam(
            id=uid(), shop_id=me.shop_id, student_id=me.user_id, student=me.name, request_id=request_id,
            request_hash=fingerprint, goal=body.goal, difficulty=body.difficulty, plan=plan,
            questions=questions, model_mode=mode, model=model,
        )
        session.add(record)
        audit(session, me, "coach.exam.create", record.id, {
            "source_mode": selected[0].mode, "count": len(selected), "model_mode": mode,
        })
        session.commit()
    except Exception as error:
        session.rollback()
        session.execute(delete(Creation).where(*owned))
        log_failure(session, me, "coach.exam.failed", "create", error)
        raise
    return detail(session, record)


def check_revision(record: Exam, version: int, states: tuple[str, ...]) -> None:
    """校验可写状态。record 为试卷，version 为期望版本整数，states 为允许状态元组，无返回，状态或版本不符抛 409。"""
    if record.version != version or record.status not in states:
        raise HTTPException(409, "答卷状态或版本已变化，请刷新后重试")


def change_exam(session: Session, me: Actor, record: Exam, values: dict, *conditions) -> None:
    """原子更新试卷。session 为会话，me 为身份，record 为试卷，values 为更新字典，conditions 为额外 SQL 条件。无返回，版本或授权条件不符抛 409。"""
    result = session.execute(update(Exam).where(
        Exam.shop_id == me.shop_id, Exam.id == record.id, Exam.student_id == record.student_id,
        Exam.status == record.status, Exam.version == record.version, *conditions,
    ).values(**values).execution_options(synchronize_session=False))
    if not result.rowcount:
        raise HTTPException(409, "答卷正在处理或已被修改，请刷新后重试")


def save(exam_id: str, body: AnswersInput, session: Session, me: Actor, submit: bool) -> dict:
    """合并草稿或锁定交卷。exam_id 为编号，body 为作答参数，session 为会话，me 为身份，submit 为交卷标志。返回详情，越权、缺题或版本冲突抛 HTTPException。"""
    record = find_exam(session, me, exam_id)
    if record.student_id != me.user_id:
        raise HTTPException(403, "只能提交自己的答卷")
    check_revision(record, body.version, ("draft",))
    keys = {question["id"] for question in record.questions}
    if not body.answers.keys() <= keys:
        raise HTTPException(422, "答案包含不属于该试卷的题号")
    reject_sensitive(*body.answers.values())
    answers = record.answers | body.answers
    if submit and not all(answers.get(key, "").strip() for key in keys):
        raise HTTPException(422, "请完成所有题目后再交卷")
    if submit and record.model_mode != "local":
        # 在锁卷前检查完整消息长度，给学员保留修订超长答案的机会。
        encode_material(grading_material(record.questions, answers))
    values = {"answers": answers, "version": record.version + 1}
    if submit:
        values.update(status="submitted", submitted_at=now())
    change_exam(session, me, record, values, Exam.student_id == me.user_id)
    audit(session, me, "coach.exam.submit" if submit else "coach.exam.save", exam_id,
          {"version": record.version + 1, "answered": sum(bool(value) for value in answers.values())})
    session.commit()
    return detail(session, find_exam(session, me, exam_id))


@router.put("/exams/{exam_id}/answers")
def save_answers(exam_id: str, body: AnswersInput, session: Database, me: Student) -> dict:
    """保存答题进度。exam_id 为试卷编号，body 为答案，session 为会话，me 为身份，返回最新试卷，不可写或输入无效时抛 HTTPException。"""
    return save(exam_id, body, session, me, False)


@router.post("/exams/{exam_id}/submit")
def submit_exam(exam_id: str, body: AnswersInput, session: Database, me: Student) -> dict:
    """锁定所有答案。exam_id 为试卷编号，body 为答案，session 为会话，me 为身份，返回已交试卷，缺题或不可写时抛 HTTPException。"""
    return save(exam_id, body, session, me, True)


def grade_locked(session: Session, me: Actor, record: Exam, token: str) -> dict:
    """评审锁定试卷。session 为会话，me 为身份，record 为试卷，token 为租约，返回整卷分和明细，检查点损坏或租约失效抛 HTTPException。"""
    ids = [question["id"] for question in record.questions]
    if len(set(ids)) != len(ids) or not ids or set(ids) != set(record.answers):
        raise HTTPException(409, "答卷题号重复或作答不完整，已阻止评分")
    if record.model_mode == "local":
        return evaluate(me, record.model_mode, record.model, record.questions, record.answers)
    progress = record.grade_progress or {}
    saved = progress.get("items", []) if progress.get("version") == record.version else []
    if (not isinstance(saved, list) or len(saved) > len(ids)
            or [row.get("question_id") for row in saved if isinstance(row, dict)] != ids[:len(saved)]):
        raise HTTPException(409, "待恢复成绩与本次试卷题号不一致")
    items = []
    for row in saved:
        grade = validate_grade({"dimensions": row.get("dimensions"), "reasons": row.get("reasons")})
        receipt = row.get("provenance")
        if (not isinstance(receipt, dict) or (production() and receipt.get("mode") not in {"cli", "appkey", "external"})
                or row.get("score") != grade["score"]):
            raise HTTPException(409, "待恢复成绩的模型或分值不一致")
        items.append(row)
    for question in record.questions[len(saved):]:
        result = evaluate(me, record.model_mode, record.model, [question], record.answers)
        item, = result["provenance"]["items"]
        if item["question_id"] != question["id"]:
            raise HTTPException(502, "模型结果未绑定到当前题号")
        items.append(item)
        # 只有当前版本与租约仍匹配时才能保存进度；后续某题失败时不再重复调用已成功的题目。
        change_exam(session, me, record, {"grade_progress": {"version": record.version, "items": items}},
                    Exam.lease == token, Exam.lease_until > time.time())
        session.commit()
    return aggregate_items(items, record.model_mode, record.model)


@router.post("/exams/{exam_id}/grade")
def grade_exam(exam_id: str, body: Revision, session: Database, me: Student) -> dict:
    """运行首次评分或主管重评。exam_id 为编号，body 为版本，session 为会话，me 为身份。返回含所有评分的试卷，权限、租约或模型异常抛 HTTPException。"""
    record = find_exam(session, me, exam_id)
    check_revision(record, body.version, ("submitted", "graded", "reviewed"))
    if production() and (record.plan.get("assessment") is not True or record.plan.get("sample") is not False
                         or record.model_mode == "local"):
        raise HTTPException(409, "练习卷或来源无法确认的旧试卷不能进入正式评分")
    if production() and (record.model_mode, record.model) != model_config():
        raise HTTPException(409, "考核使用的评审模型已变更，请复核模型授权")
    first = record.status == "submitted"
    if not first and me.role not in SUPERVISORS:
        raise HTTPException(403, "仅主管可以发起重复评分")
    token, stamp = uid(), time.time()
    # 每道题都会独立推理，租约覆盖最长单题模型预算和最终事务，避免合法长卷被另一请求接管。
    budget = 90 if record.model_mode == "local" else 315 * len(record.questions) + 30
    change_exam(session, me, record, {"lease": token, "lease_until": stamp + budget}, Exam.lease_until <= stamp)
    session.commit()
    try:
        result = grade_locked(session, me, record, token)
        version = record.version + 1
        changes = {"version": version, "lease": None, "lease_until": 0.0, "grade_progress": None}
        # 重评用于校准稳定性，既不替代首评，也不让后续模型操作覆盖主管决定。
        if first:
            changes.update(score=result["score"], original_score=result["score"], status="graded")
        change_exam(session, me, record, changes, Exam.lease == token, Exam.lease_until > time.time())
        session.add(Grade(shop_id=me.shop_id, exam_id=exam_id, version=version,
                          model=model_label(record.model, result["provenance"]),
                          temperature=GRADING_TEMPERATURE, operator=me.name, operator_id=me.user_id, **result))
        audit(session, me, "coach.grade.first" if first else "coach.grade.repeat", exam_id,
              {"version": version, "model_mode": record.model_mode})
        session.commit()
    except Exception as error:
        session.rollback()
        # 只释放当前任务仍持有的锁，绝不清理已由新进程接手的租约。
        session.execute(update(Exam).where(
            Exam.shop_id == me.shop_id, Exam.id == exam_id, Exam.version == body.version, Exam.lease == token,
        ).values(lease=None, lease_until=0.0))
        log_failure(session, me, "coach.grade.failed", exam_id, error)
        raise
    return detail(session, find_exam(session, me, exam_id))


@router.post("/exams/{exam_id}/review")
def review_exam(exam_id: str, body: ReviewInput, session: Database, me: Supervisor) -> dict:
    """追加主管校准记录。exam_id 为试卷编号，body 为复核分和理由，session 为会话，me 为主管。返回新详情，非法分值或并发修改抛 HTTPException。"""
    record = find_exam(session, me, exam_id)
    check_revision(record, body.version, ("graded", "reviewed"))
    if production() and (record.plan.get("assessment") is not True or record.plan.get("sample") is not False
                         or record.model_mode == "local"):
        raise HTTPException(409, "练习成绩不能进入正式校准")
    if production() and me.user_id == record.student_id:
        raise HTTPException(403, "正式答卷需要另一名主管校准")
    reject_sensitive(body.reason)
    version = record.version + 1
    change_exam(session, me, record, {
        "version": version, "status": "reviewed", "score": body.score, "lease": None, "lease_until": 0.0,
    }, Exam.lease_until <= time.time())
    session.add(Review(shop_id=me.shop_id, exam_id=exam_id, version=version, old_score=record.score,
                       new_score=body.score, reason=body.reason, operator=me.name, operator_id=me.user_id))
    audit(session, me, "coach.review", exam_id, {"version": version})
    session.commit()
    return detail(session, find_exam(session, me, exam_id))
