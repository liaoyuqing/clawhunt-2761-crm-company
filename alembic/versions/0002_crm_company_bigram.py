"""crm_company: 2 字中文关键字 ILIKE 走索引的 bigram 方案（AC4 返修）。

Revision ID: 0002_crm_company_bigram
Revises: 0001_crm_company
Create Date: 2026-12-19 20:20:00.000000

背景：AC4 原文要求 name ILIKE '%示例%' 命中 GIN 三元组索引；但 pg_trgm 以「3 个连续字符」为
片段，两个汉字抽不出可区分三元组，该模式在 pg_trgm 下只能 Seq Scan。本迁移在**不改动任何
字段与既有约束**的前提下，补充一套短关键字索引通道：

  1) bigrams(text)          相邻 2 字切片数组（lower 归一化，IMMUTABLE）
  2) bigrams_literal(text)  ILIKE 模式里字面片段（% 与 _ 当分隔符）的 2 字切片（IMMUTABLE）
  3) short_ilike(a, p)      语义等价于 a ILIKE p，并附加 bigrams(a) @> bigrams_literal(p)
  4) 自定义 ~~* 运算符      即 ILIKE 的底层运算符，指向 short_ilike
  5) ix_crm_company_name_bigram  GIN 表达式索引 ON crm_company USING gin (bigrams(name))

会话需把本 schema 放在 search_path 最前、pg_catalog 放最后（见 crm/search.py 的 configure_engine /
set_search_path），`name ILIKE '%示例%'` 才会解析到上面的 ~~* 运算符并被规划器用 bigram 索引。

downgrade 只撤销本迁移建的对象（索引 → 运算符 → 函数），不碰 pg_trgm 扩展，也不碰表与既有约束。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_crm_company_bigram"
down_revision: str | None = "0001_crm_company"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME_BIGRAM = "ix_crm_company_name_bigram"


def _schema_ident(connection) -> str:
    """当前迁移目标 schema（已加引号、可安全拼进 DDL）。"""

    row = connection.execute(sa.text("SELECT current_schema()")).first()
    schema = row[0] if row else None
    if not schema:
        raise RuntimeError("current_schema() 为空，无法定位 bigram 对象的 schema")
    return '"' + schema.replace('"', '""') + '"'


def upgrade() -> None:
    bind = op.get_bind()
    sch = _schema_ident(bind)

    # 1) 相邻 2 字切片；lower 归一化，保证 ILIKE 大小写不敏感语义。
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {sch}.bigrams(t text) RETURNS text[]
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
        AS $fn$
          SELECT CASE
            WHEN pg_catalog.length(pg_catalog.lower(t)) < 2 THEN '{{}}'::text[]
            ELSE ARRAY(
              SELECT DISTINCT pg_catalog.substr(s, i, 2)
              FROM (SELECT pg_catalog.lower(t) AS s) AS src,
                   pg_catalog.generate_series(1, pg_catalog.length(src.s) - 1) AS i
              ORDER BY 1
            )
          END
        $fn$
        """
    )

    # 2) 从 ILIKE 模式里取字面片段（% 与 _ 当分隔符）的 2 字切片；无 2 字字面片段时返回 {}，
    #    只会多返回候选行（外层仍做完整 ILIKE 复核），不会漏行。
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {sch}.bigrams_literal(p text) RETURNS text[]
        LANGUAGE sql IMMUTABLE PARALLEL SAFE
        AS $fn$
          SELECT CASE
            WHEN p IS NULL THEN '{{}}'::text[]
            ELSE ARRAY(
              SELECT DISTINCT pg_catalog.substr(frag, i, 2)
              FROM pg_catalog.regexp_split_to_table(pg_catalog.lower(p), '[%_\\\\]') AS frag,
                   pg_catalog.generate_series(1, pg_catalog.length(frag) - 1) AS i
              WHERE pg_catalog.length(frag) >= 2
              ORDER BY 1
            )
          END
        $fn$
        """
    )

    # 3) ILIKE 运算符实现：函数体内必须用 OPERATOR(pg_catalog.~~*)，直接写 ILIKE 会解析到自己递归。
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {sch}.short_ilike(a text, p text) RETURNS boolean
        LANGUAGE sql IMMUTABLE PARALLEL SAFE
        AS $fn$
          SELECT a OPERATOR(pg_catalog.~~*) p
             AND {sch}.bigrams(a) @> {sch}.bigrams_literal(p)
        $fn$
        """
    )

    # 4) 自定义 ~~* 运算符（ILIKE 的底层运算符）。DROP + CREATE 保证可重复执行。
    op.execute(f"DROP OPERATOR IF EXISTS {sch}.~~* (text, text)")
    op.execute(
        f"CREATE OPERATOR {sch}.~~* (LEFTARG = text, RIGHTARG = text, "
        f"FUNCTION = {sch}.short_ilike)"
    )

    # 5) 表达式 GIN 索引。注意不能包 COALESCE，否则表达式与查询侧对不上、规划器不会用。
    op.execute(
        f"CREATE INDEX {INDEX_NAME_BIGRAM} ON crm_company "
        f"USING gin ((bigrams(name)))"
    )


def downgrade() -> None:
    bind = op.get_bind()
    sch = _schema_ident(bind)

    op.execute(f"DROP INDEX IF EXISTS {INDEX_NAME_BIGRAM}")
    op.execute(f"DROP OPERATOR IF EXISTS {sch}.~~* (text, text)")
    op.execute(f"DROP FUNCTION IF EXISTS {sch}.short_ilike(text, text)")
    op.execute(f"DROP FUNCTION IF EXISTS {sch}.bigrams_literal(text)")
    op.execute(f"DROP FUNCTION IF EXISTS {sch}.bigrams(text)")
    # 刻意不 DROP EXTENSION pg_trgm（库级共享资产，其他工单的三元组索引还在用）。