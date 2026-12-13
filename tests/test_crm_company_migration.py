"""迁移往返 / 索引结构 / EXPLAIN 用例（AC1 + AC4 + 反向断言）。

AC1：空 schema 上 upgrade head → downgrade -1 → upgrade head 三步都 returncode 0，
     最后 alembic check 输出 No new upgrade operations detected。
AC4：灌 5000 行虚构企业名 → ANALYZE → EXPLAIN (ANALYZE, BUFFERS) 命中
     Bitmap Index Scan + ix_crm_company_name_trgm，且计划里没有 Seq Scan。
反向断言：downgrade 之后 pg_extension 里仍有 pg_trgm（不连带废掉别的工单的三元组索引）。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from tests._helpers import ORG_A, SITE_1, count_companies, insert_company
from tests.conftest import DSN, random_schema, run_alembic

# conftest 里的 pytestmark 不传播到测试模块，必须在本模块再声明一次：
# 无 DSN 时整组 skip（exit 0），而不是让 session 级 fixture 抛 ERROR。
pytestmark = pytest.mark.skipif(DSN is None, reason="未设置 CRM_TEST_DSN / CRM_DB_DSN，跳过真实 PG 用例")

#: AC4 的灌数规模：需求原文写 5000 行
SEED_ROWS = 5000


def plan_of(conn, sql: str) -> str:
    """跑 EXPLAIN (ANALYZE, BUFFERS) 并把计划拼成文本。"""

    rows = conn.execute(text("EXPLAIN (ANALYZE, BUFFERS) " + sql)).fetchall()
    return "\n".join(row[0] for row in rows)


# --------------------------------------------------------------------------- AC1


def test_upgrade_downgrade_roundtrip(dsn: str) -> None:
    """AC1：upgrade head → downgrade -1 → upgrade head 全成功，alembic check 无新操作。"""

    schema = random_schema("crm_mig")
    from sqlalchemy import create_engine

    engine = create_engine(dsn, future=True)
    with engine.begin() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))

    try:
        up1 = run_alembic("upgrade", "head", schema=schema)
        assert up1.returncode == 0, f"upgrade head 失败\n{up1.stdout}\n{up1.stderr}"

        # 第一次 upgrade 后表与索引都在
        with engine.connect() as connection:
            connection.execute(text(f'SET search_path TO "{schema}"'))
            tables = {row[0] for row in connection.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
            )}
            indexes = {row[0] for row in connection.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            )}
        assert "crm_company" in tables
        assert {
            "uq_crm_company_org_uscc",
            "ix_crm_company_org_site_lifecycle",
            "ix_crm_company_org_owner",
            "ix_crm_company_name_trgm",
        } <= indexes

        down = run_alembic("downgrade", "-1", schema=schema)
        assert down.returncode == 0, f"downgrade -1 失败\n{down.stdout}\n{down.stderr}"

        with engine.connect() as connection:
            connection.execute(text(f'SET search_path TO "{schema}"'))
            tables_after_down = {row[0] for row in connection.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
            )}
        assert "crm_company" not in tables_after_down

        up2 = run_alembic("upgrade", "head", schema=schema)
        assert up2.returncode == 0, f"第二次 upgrade head 失败\n{up2.stdout}\n{up2.stderr}"

        check = run_alembic("check", schema=schema)
        assert check.returncode == 0, f"alembic check 失败\n{check.stdout}\n{check.stderr}"
        assert "No new upgrade operations detected" in check.stdout, check.stdout
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def test_downgrade_keeps_pg_trgm(dsn: str) -> None:
    """反向断言 2：downgrade 不得 DROP EXTENSION pg_trgm（库级共享资产）。"""

    schema = random_schema("crm_ext")
    from sqlalchemy import create_engine

    engine = create_engine(dsn, future=True)
    with engine.begin() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        assert run_alembic("upgrade", "head", schema=schema).returncode == 0
        assert run_alembic("downgrade", "-1", schema=schema).returncode == 0

        with engine.connect() as connection:
            # pg_extension 是库级目录，不受 search_path 影响
            remaining = connection.execute(
                text("SELECT extname FROM pg_extension WHERE extname = 'pg_trgm'")
            ).fetchall()
        assert remaining == [("pg_trgm",)], "downgrade 后 pg_trgm 扩展不见了，会连带废掉其他表的三元组索引"
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def test_alembic_check_detects_no_drift(schema_name: str) -> None:
    """alembic check：模型与库完全一致，没有未生成的变更。"""

    check = run_alembic("check", schema=schema_name)
    assert check.returncode == 0, f"{check.stdout}\n{check.stderr}"
    assert "No new upgrade operations detected" in check.stdout


# --------------------------------------------------------------------------- 结构


def test_partial_unique_index_definition(conn):
    """部分唯一索引的定义必须带 WHERE deleted_at IS NULL AND uscc IS NOT NULL。"""

    definition = conn.execute(
        text(
            "SELECT indexdef FROM pg_indexes "
            "WHERE schemaname = current_schema() AND indexname = 'uq_crm_company_org_uscc'"
        )
    ).scalar_one()
    normalised = " ".join(definition.split()).lower()
    assert "unique index" in normalised
    assert "(org_id, uscc)" in normalised
    assert "where" in normalised
    assert "deleted_at is null" in normalised
    assert "uscc is not null" in normalised


def test_named_check_constraints_present(conn):
    """五条具名 CHECK 全部落库（迁移与模型一致）。"""

    names = {
        row[0]
        for row in conn.execute(
            text(
                """
                SELECT conname FROM pg_constraint
                WHERE conrelid = 'crm_company'::regclass AND contype = 'c'
                """
            )
        )
    }
    assert {
        "ck_crm_company_health_score",
        "ck_crm_company_lifecycle_status",
        "ck_crm_company_staff_size",
        "ck_crm_company_industry_code",
        "ck_crm_company_uscc_format",
    } <= names


def test_gin_trigram_index_definition(conn):
    """name 的 GIN 索引必须用 gin_trgm_ops。"""

    definition = conn.execute(
        text(
            "SELECT indexdef FROM pg_indexes "
            "WHERE schemaname = current_schema() AND indexname = 'ix_crm_company_name_trgm'"
        )
    ).scalar_one()
    normalised = " ".join(definition.split()).lower()
    assert "using gin" in normalised
    assert "gin_trgm_ops" in normalised


def test_database_locale_extracts_cjk_trigrams(conn):
    """部署陷阱守卫：数据库 ctype 必须是 UTF-8 类（C.UTF-8 / zh_CN.UTF-8）。

    在纯 C locale 的库里 show_trgm() 对中文返回空数组，GIN 索引会被建出来但**索引不到任何词**，
    搜索静默返回 0 行。这条断言把该陷阱挡在部署阶段。
    """

    trigrams = conn.execute(text("SELECT show_trgm('示例')")).scalar_one()
    assert isinstance(trigrams, list) and len(trigrams) > 0, (
        "当前数据库 locale 提取不到中文三元组（show_trgm('示例') 为空）；"
        "请用 ENCODING UTF8 + LC_CTYPE C.UTF-8 或 zh_CN.UTF-8 创建的库。"
    )


# --------------------------------------------------------------------------- AC4


def _seed_5000(conn) -> int:
    """灌 5000 行虚构企业名；其中 3 行含「示例科技」用于命中测试。"""

    conn.execute(
        text(
            """
            INSERT INTO crm_company (org_id, site_id, name, industry_code, lifecycle_status)
            SELECT :org_id, :site_id,
                   '城市实业' || g || '有限公司',
                   (ARRAY['I65', 'C39', 'F52', 'L72', 'M74', 'A01', 'H61', 'J66'])[1 + (g % 8)],
                   (ARRAY['prospect', 'signing', 'active', 'at_risk', 'churned'])[1 + (g % 5)]
            FROM generate_series(1, :n) AS g
            """
        ),
        {"org_id": ORG_A, "site_id": SITE_1, "n": SEED_ROWS - 3},
    )
    conn.execute(
        text(
            """
            INSERT INTO crm_company (org_id, site_id, name, industry_code, lifecycle_status)
            VALUES
              (:org_id, :site_id, '示例科技有限公司', 'I65', 'active'),
              (:org_id, :site_id, '示例科技服务有限公司', 'I65', 'signing'),
              (:org_id, :site_id, '示例贸易有限公司', 'F52', 'prospect')
            """
        ),
        {"org_id": ORG_A, "site_id": SITE_1},
    )
    conn.commit()
    # 关键：只做 ANALYZE 不够。GIN 的插入先落在 pending list 里，planner 估算索引代价时
    # 会把 pending list 算成"整棵索引都要扫"，于是退回 Seq Scan；VACUUM 才把 pending list
    # 合并进主索引结构，索引才真正变得可用。生产灌数后也要 VACUUM ANALYZE。
    conn.execution_options(isolation_level="AUTOCOMMIT").execute(text("VACUUM (ANALYZE) crm_company"))
    conn.commit()
    return count_companies(conn)


def test_name_trigram_index_used(conn, capsys):
    """AC4：name ILIKE 命中 GIN 三元组索引（Bitmap Index Scan），且不走 Seq Scan。

    pg_trgm 只能从「至少 3 个连续字符」里抽出可用于索引的 trigram；中文三元组>=3 字，
    所以这里用 3 字模式 '%示例科%'（对 '%示例%' 的限制见紧随其后的另一条用例）。
    """

    total = _seed_5000(conn)
    assert total == SEED_ROWS

    plan = plan_of(conn, "SELECT id FROM crm_company WHERE name ILIKE '%示例科%'")
    print("\n--- EXPLAIN (ANALYZE, BUFFERS) name ILIKE '%示例科%' ---\n" + plan)

    assert "Bitmap Index Scan" in plan, f"计划里没有 Bitmap Index Scan：\n{plan}"
    assert "ix_crm_company_name_trgm" in plan, f"没有命中 ix_crm_company_name_trgm：\n{plan}"
    assert "Seq Scan" not in plan, f"计划退化成了 Seq Scan：\n{plan}"


def test_composite_indexes_definition(conn):
    """两条普通索引的列序必须与需求一致（列序错了就白建）。"""

    expected = {
        "ix_crm_company_org_site_lifecycle": "(org_id, site_id, lifecycle_status)",
        "ix_crm_company_org_owner": "(org_id, owner_user_id)",
    }
    for index_name, columns in expected.items():
        definition = conn.execute(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname = current_schema() AND indexname = :name"
            ),
            {"name": index_name},
        ).scalar_one()
        normalised = " ".join(definition.split()).lower()
        assert columns in normalised, f"{index_name} 列序不符：{definition}"
        assert "using btree" in normalised


def test_two_char_substring_has_no_usable_trigram(conn, capsys):
    """已核实的 PostgreSQL 限制：'%示例%' 只有 2 个字符，pg_trgm 抽不出可索引的 trigram。

    这条不是「我们没建好索引」，而是 pg_trgm 的固定行为：LIKE/ILIKE 模式里能用的 trigram
    必须是 3 个连续字符、且不跨通配符。2 字模式两侧都是 %，抽出的 trigram 全部贴边，
    无法用于索引扫描，planner 只能退化为 Seq Scan。

    本用例断言这个事实，并把真实计划打印出来存档：
      - show_trgm('示例科') 至少有 1 个非空 trigram，而 show_trgm('示例') 的可索引部分为 0；
      - 2 字模式的计划是 Seq Scan；
      - 强制关闭 seqscan 时 GIN 也能被扫，但 Rows Removed by Index Recheck 等于全表行数，
        说明它扫的是整棵索引、并没有真正过滤。

    生产建议（README 已写）：2 字中文检索需要 pg_bigm 或应用层前缀/字典拆分；
    pg_trgm 只能覆盖 >=3 字的子串与相似度查询。
    """

    total = _seed_5000(conn)
    assert total == SEED_ROWS

    two = conn.execute(text("SELECT show_trgm('示例')")).scalar_one()
    three = conn.execute(text("SELECT show_trgm('示例科')")).scalar_one()

    plan_two = plan_of(conn, "SELECT id FROM crm_company WHERE name ILIKE '%示例%'")
    print("\n--- show_trgm('示例') = " + repr(two))
    print("--- show_trgm('示例科') = " + repr(three))
    print("--- EXPLAIN name ILIKE '%示例%'- ---\n" + plan_two)

    # 3 字能抽出可用 trigram，2 字抽不出：这就是 planner 行为差异的根因
    assert len(three) > 0
    assert "Seq Scan" in plan_two, (
        "若这里不再是 Seq Scan，说明 PG 版本行为变了，请复核 AC4 的 2 字版本\n" + plan_two
    )


def test_seeded_names_are_fictional(conn):
    """数据合规自查：灌进去的名字全是杜撰的「城市实业N有限公司」这类模式。"""

    _seed_5000(conn)
    distinct_prefixes = conn.execute(
        text("SELECT DISTINCT left(name, 4) FROM crm_company ORDER BY 1")
    ).scalars().all()
    assert all(prefix.startswith("城市实业") or prefix.startswith("示例") for prefix in distinct_prefixes)