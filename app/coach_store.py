"""销售训练营持久化模型。题源保存当前发布态，试卷保存独立快照。"""

from datetime import UTC, datetime
from uuid import uuid4

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import DDL, JSON, Float, Index, String, Text, UniqueConstraint, event, false
from sqlalchemy.orm import Mapped, mapped_column

from .core import Base


def uid() -> str:
    """生成资源标识。参数无，返回 UUID 字符串，无业务异常。"""
    return str(uuid4())


def now() -> str:
    """读取可跨数据库排序的 UTC 时刻。参数无，返回 ISO 字符串，无业务异常。"""
    return datetime.now(UTC).isoformat(timespec="microseconds")


class Catalog(Base):
    """记录每店每商品的题源模式和修订号，用于串行化切库、撤回和组卷落库。"""

    __tablename__ = "coach_catalogs"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    mode: Mapped[str] = mapped_column(String(10))
    revision: Mapped[int] = mapped_column(default=1)


class SourceSubmission(Base):
    """隔离本店待审材料和正式题库，保留提交快照、审核结论及通过后对应的题源编号。"""

    __tablename__ = "coach_source_submissions"
    __table_args__ = (
        UniqueConstraint("shop_id", "author_id", "request_id"),
        Index("ix_coach_submissions_product", "shop_id", "product_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str] = mapped_column(String(100))
    product_id: Mapped[str] = mapped_column(String(100))
    author_id: Mapped[str] = mapped_column(String(100))
    author: Mapped[str] = mapped_column(String(120))
    request_id: Mapped[str] = mapped_column(String(100))
    material: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(15), default="pending")
    version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[str] = mapped_column(String(64), default=now)
    reviewer_id: Mapped[str | None] = mapped_column(String(100))
    reviewer: Mapped[str | None] = mapped_column(String(120))
    reviewed_at: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    source_id: Mapped[str | None] = mapped_column(String(36))


class Source(Base):
    """保存审核文章或片段的当前版本、审核链路和停用状态，同一题源只保留一个活动版本。"""

    __tablename__ = "coach_sources"
    __table_args__ = (
        UniqueConstraint("shop_id", "product_id", "mode", "article_id", "kind"),
        Index("ix_coach_pool", "shop_id", "product_id", "mode", "active", "scene", "confidence"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str] = mapped_column(String(100))
    product_id: Mapped[str] = mapped_column(String(100))
    mode: Mapped[str] = mapped_column(String(10))
    # P02 的知识编号跨重新发布保持稳定，发布文章编号和上游版本则随快照保留。
    article_id: Mapped[str] = mapped_column(String(150))
    published_id: Mapped[str | None] = mapped_column(String(150))
    source_version: Mapped[str | None] = mapped_column(String(150))
    chunk_id: Mapped[str] = mapped_column(String(150))
    kind: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(200))
    version: Mapped[int]
    scene: Mapped[str] = mapped_column(String(100))
    confidence: Mapped[float]
    question: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    reviewer: Mapped[str] = mapped_column(String(150))
    published_at: Mapped[str] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(default=True)
    withdrawn: Mapped[bool] = mapped_column(default=False)
    is_sample: Mapped[bool] = mapped_column(default=False, server_default=false())

    def public(self) -> dict:
        """构建交卷前可见的来源。参数无，返回不含回答或原文的字典，无业务异常。"""
        label = "文章" if self.kind == "article" else "片段"
        return {
            "id": self.id, "sample": self.is_sample, "title": f"{self.scene} · {label} {self.article_id[:8]}",
            "kind": self.kind, "scene": self.scene, "confidence": self.confidence,
            "product_id": self.product_id, "version": self.version, "active": self.active,
            "source": self.source, "article_id": self.published_id or self.article_id,
            "knowledge_id": self.article_id, "chunk_id": self.chunk_id,
            "source_version": self.source_version or str(self.version),
            "reviewer": self.reviewer, "published_at": self.published_at, "mode": self.mode,
        }


class Exam(Base):
    """记录学员试卷、不可变题目快照和独立作答区，版本锁防止交卷后覆盖答案。"""

    __tablename__ = "coach_exams"
    __table_args__ = (
        UniqueConstraint("shop_id", "student_id", "request_id"),
        Index("ix_coach_student", "shop_id", "student_id", "created_at"),
        Index("ix_coach_review", "shop_id", "submitted_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str] = mapped_column(String(100))
    student_id: Mapped[str] = mapped_column(String(100))
    student: Mapped[str] = mapped_column(String(150))
    request_id: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    goal: Mapped[str] = mapped_column(String(300))
    difficulty: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    model_mode: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(150))
    version: Mapped[int] = mapped_column(default=1)
    plan: Mapped[dict] = mapped_column(JSON)
    questions: Mapped[list] = mapped_column(JSON)
    answers: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    submitted_at: Mapped[str | None] = mapped_column(String(40))
    original_score: Mapped[float | None] = mapped_column(Float)
    score: Mapped[float | None] = mapped_column(Float)
    # 已经校验通过的逐题结果仅作恢复检查点，提交整卷前不能对外作为成绩发布。
    grade_progress: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    lease: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[float] = mapped_column(Float, default=0.0)


class Grade(Base):
    """追加保存每次有效机器评分及逐维解释，按试卷版本回放所有结果。"""

    __tablename__ = "coach_grades"
    __table_args__ = (UniqueConstraint("shop_id", "exam_id", "version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str] = mapped_column(String(100))
    exam_id: Mapped[str] = mapped_column(String(36))
    version: Mapped[int]
    score: Mapped[float]
    dimensions: Mapped[dict] = mapped_column(JSON)
    reasons: Mapped[dict] = mapped_column(JSON)
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    operator: Mapped[str] = mapped_column(String(150))
    operator_id: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(150))
    temperature: Mapped[float]
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class Review(Base):
    """保存主管校准时的原分、新分、理由和实名操作链，历史只追加。"""

    __tablename__ = "coach_reviews"
    __table_args__ = (UniqueConstraint("shop_id", "exam_id", "version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    shop_id: Mapped[str] = mapped_column(String(100))
    exam_id: Mapped[str] = mapped_column(String(36))
    version: Mapped[int]
    old_score: Mapped[float]
    new_score: Mapped[float]
    reason: Mapped[str] = mapped_column(String(500))
    operator: Mapped[str] = mapped_column(String(150))
    operator_id: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class Creation(Base):
    """在调用模型前占用学员请求号，进程异常退出后允许同参数请求接管超时租约。"""

    __tablename__ = "coach_creation_leases"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    student_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    token: Mapped[str] = mapped_column(String(36))
    expires: Mapped[float]


class SourceVector(Base):
    """以题源为唯一键保存批准版本的语义向量，模型指纹变化时只替换该来源的旧向量。"""

    __tablename__ = "coach_source_vectors"
    __table_args__ = (Index("ix_coach_vector_scope", "shop_id", "product_id", "model_key"),)
    source_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    shop_id: Mapped[str] = mapped_column(String(100))
    product_id: Mapped[str] = mapped_column(String(100))
    version: Mapped[int]
    model_key: Mapped[str] = mapped_column(String(240))
    embedding: Mapped[list] = mapped_column(VECTOR(1024).with_variant(JSON(), "sqlite"))
    indexed_at: Mapped[str] = mapped_column(String(40), default=now)

# 在自动建表模式下先确认数据库具备 pgvector 类型，权限不足时明确停止，避免存成伪向量。
event.listen(SourceVector.__table__, "before_create", DDL("CREATE EXTENSION IF NOT EXISTS vector").execute_if(dialect="postgresql"))
