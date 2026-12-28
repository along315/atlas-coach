-- PostgreSQL 17 首次部署基线，需在独立空库执行。重复执行会回滚，禁止覆盖已有表。

BEGIN;

CREATE TABLE atlas_accounts (
    id VARCHAR(64) NOT NULL,
    username VARCHAR(100) NOT NULL,
    name VARCHAR(120) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    role VARCHAR(24) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    enabled BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (username)
);

CREATE TABLE atlas_audit (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    action VARCHAR(160) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    detail JSON NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_atlas_audit_shop_id ON atlas_audit (shop_id);

CREATE TABLE atlas_login_rate (
    key VARCHAR(64) NOT NULL,
    hits INTEGER NOT NULL,
    until BIGINT NOT NULL,
    PRIMARY KEY (key)
);

CREATE INDEX ix_atlas_login_rate_until ON atlas_login_rate (until);

CREATE TABLE coach_catalogs (
    shop_id VARCHAR(100) NOT NULL,
    product_id VARCHAR(100) NOT NULL,
    mode VARCHAR(10) NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY (shop_id, product_id)
);

CREATE TABLE coach_source_submissions (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    product_id VARCHAR(100) NOT NULL,
    author_id VARCHAR(100) NOT NULL,
    author VARCHAR(120) NOT NULL,
    request_id VARCHAR(100) NOT NULL,
    material JSON NOT NULL,
    status VARCHAR(15) NOT NULL,
    version INTEGER NOT NULL,
    created_at VARCHAR(64) NOT NULL,
    reviewer_id VARCHAR(100),
    reviewer VARCHAR(120),
    reviewed_at VARCHAR(64),
    reason TEXT,
    source_id VARCHAR(36),
    PRIMARY KEY (id),
    UNIQUE (shop_id, author_id, request_id)
);

CREATE INDEX ix_coach_submissions_product ON coach_source_submissions (shop_id, product_id, created_at);

CREATE TABLE coach_sources (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    product_id VARCHAR(100) NOT NULL,
    mode VARCHAR(10) NOT NULL,
    article_id VARCHAR(150) NOT NULL,
    published_id VARCHAR(150),
    source_version VARCHAR(150),
    chunk_id VARCHAR(150) NOT NULL,
    kind VARCHAR(10) NOT NULL,
    source VARCHAR(200) NOT NULL,
    version INTEGER NOT NULL,
    scene VARCHAR(100) NOT NULL,
    confidence DOUBLE PRECISION NOT NULL,
    question TEXT NOT NULL,
    body TEXT NOT NULL,
    reviewer VARCHAR(150) NOT NULL,
    published_at VARCHAR(64) NOT NULL,
    active BOOLEAN NOT NULL,
    withdrawn BOOLEAN NOT NULL,
    is_sample BOOLEAN DEFAULT false NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, product_id, mode, article_id, kind)
);

CREATE INDEX ix_coach_pool ON coach_sources (shop_id, product_id, mode, active, scene, confidence);

CREATE TABLE coach_exams (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    student_id VARCHAR(100) NOT NULL,
    student VARCHAR(150) NOT NULL,
    request_id VARCHAR(100) NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    goal VARCHAR(300) NOT NULL,
    difficulty VARCHAR(10) NOT NULL,
    status VARCHAR(20) NOT NULL,
    model_mode VARCHAR(20) NOT NULL,
    model VARCHAR(150) NOT NULL,
    version INTEGER NOT NULL,
    plan JSON NOT NULL,
    questions JSON NOT NULL,
    answers JSON NOT NULL,
    created_at VARCHAR(40) NOT NULL,
    submitted_at VARCHAR(40),
    original_score FLOAT,
    score FLOAT,
    grade_progress JSON,
    lease VARCHAR(36),
    lease_until FLOAT NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, student_id, request_id)
);

CREATE INDEX ix_coach_student ON coach_exams (shop_id, student_id, created_at);

CREATE INDEX ix_coach_review ON coach_exams (shop_id, submitted_at);

CREATE TABLE coach_grades (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    exam_id VARCHAR(36) NOT NULL,
    version INTEGER NOT NULL,
    score DOUBLE PRECISION NOT NULL,
    dimensions JSON NOT NULL,
    reasons JSON NOT NULL,
    provenance JSON NOT NULL,
    operator VARCHAR(150) NOT NULL,
    operator_id VARCHAR(100) NOT NULL,
    model VARCHAR(150) NOT NULL,
    temperature DOUBLE PRECISION NOT NULL,
    created_at VARCHAR(40) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, exam_id, version)
);

CREATE TABLE coach_reviews (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    exam_id VARCHAR(36) NOT NULL,
    version INTEGER NOT NULL,
    old_score DOUBLE PRECISION NOT NULL,
    new_score DOUBLE PRECISION NOT NULL,
    reason VARCHAR(500) NOT NULL,
    operator VARCHAR(150) NOT NULL,
    operator_id VARCHAR(100) NOT NULL,
    created_at VARCHAR(40) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, exam_id, version)
);

CREATE TABLE coach_creation_leases (
    shop_id VARCHAR(100) NOT NULL,
    student_id VARCHAR(100) NOT NULL,
    request_id VARCHAR(100) NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    token VARCHAR(36) NOT NULL,
    expires DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (shop_id, student_id, request_id)
);

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE coach_source_vectors (
    source_id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    product_id VARCHAR(100) NOT NULL,
    version INTEGER NOT NULL,
    model_key VARCHAR(240) NOT NULL,
    embedding VECTOR(1024) NOT NULL,
    indexed_at VARCHAR(40) NOT NULL,
    PRIMARY KEY (source_id)
);

CREATE INDEX ix_coach_vector_scope ON coach_source_vectors (shop_id, product_id, model_key);

CREATE TABLE atlas_sessions (
    digest VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    expires BIGINT NOT NULL,
    PRIMARY KEY (digest),
    FOREIGN KEY(user_id) REFERENCES atlas_accounts (id) ON DELETE CASCADE
);

CREATE INDEX ix_atlas_sessions_user_id ON atlas_sessions (user_id);

CREATE INDEX ix_atlas_sessions_expires ON atlas_sessions (expires);

COMMIT;
