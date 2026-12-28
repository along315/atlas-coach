-- 升级已发布的销售训练营，保留已审资料、所有试卷、成绩及复核记录。
-- 先在备份恢复卷验证。正式执行前由具有权限的数据库管理员准备 vector 扩展。
BEGIN;
CREATE EXTENSION IF NOT EXISTS vector;
ALTER TABLE coach_exams ADD COLUMN IF NOT EXISTS grade_progress json;
ALTER TABLE coach_sources ADD COLUMN IF NOT EXISTS is_sample boolean NOT NULL DEFAULT false;
-- 仅标记旧版本确定的样本键和审核来源，保留人工批准的同名商品资料。
UPDATE coach_sources
SET is_sample = true
WHERE mode = 'local' AND product_id = 'TRAVEL-01'
  AND article_id ~ '^ART-0(0[1-9]|1[0-8])$'
  AND chunk_id = 'SEG-' || right(article_id, 3)
  AND reviewer = '合成审核员' AND source = '合成审核库-' || right(article_id, 3);
CREATE TABLE IF NOT EXISTS coach_source_vectors (
    source_id varchar(36) PRIMARY KEY,
    shop_id varchar(100) NOT NULL,
    product_id varchar(100) NOT NULL,
    version integer NOT NULL,
    model_key varchar(240) NOT NULL,
    embedding vector(1024) NOT NULL,
    indexed_at varchar(40) NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_coach_vector_scope ON coach_source_vectors (shop_id, product_id, model_key);
COMMIT;
-- 回退时先停写并备份，恢复旧应用即可。为保留数据和避免误删共享扩展，保留新表和默认值为 false 的新增列。
-- 如需恢复旧结构，另存新表和样本标记后再由运维移走新表、移除新增列，不删除 vector 扩展。
