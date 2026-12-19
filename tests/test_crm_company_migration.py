"""迁移往返 / 索引结构 / EXPLAIN 用例（AC1 + AC4 + 反向断言）。

AC1：空 schema 上 upgrade head → downgrade -1（从 0002 回到 0001 仍成功）→ upgrade head，
     三步都 returncode 0，最后 alembic check 输出 No new upgrade operations detected。
AC4：灌 5000 行虚构企业名 → VACUUM (ANALYZE) → EXPLAIN (ANALYZE, BUFFERS) 命中：
     - 2 字模式 name ILIKE '%示例%'（订单原文）→ Bitmap Index Scan on ix_crm_company_name_bigram
       （bigram GIN 表达式索引；pg_trgm 对 2 字中文抽不出三元组，故补了这套短关键字通道）；
     - 3 字模式 name ILIKE '%示例科%' → ix_crm_company_name_trgm（pg_trgm 三元组索引）。
反向断言：downgrade -1 之后 pg_trgm 仍在，只撤销本迁移的 bigram 索引/运算符/函数，不碰表与既有约束。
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


def trgm_usable(conn) -> bool:
    """当前库 locale 能否给中文抽出 pg_trgm 可用三元组。

    纯 C locale 下 CJK 不算 alnum，show_trgm('示例科') 返回空数组，pg_trgm 的 3 字路径
    不可用（bigram 路径不受 locale 影响）。据此对依赖三元组的用例做运行时 skip。
    """

    values = conn.execute(text("SELECT show_trgm('示例科')")).scalar_one()
    return bool(values)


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

        # 第一次 upgrade 后表与 5 个索引都在（head = 0002）
        with engine.connect() as connection:
            connection.execute(text(f'SET search_path TO "{schema}"'))
            tables = {row[0] for row in connection.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
            )}
            indexes = {row[0] for row in connection.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            )}
            operators = {row[0] for row in connection.execute(
                text(
                    "SELECT o.oprname FROM pg_operator o "
                    "JOIN pg_namespace n ON n.oid = o.oprnamespace "
                    "WHERE n.nspname = current_schema()"
                )
            )}
        assert "crm_company" in tables
        assert {
            "uq_crm_company_org_uscc",
            "ix_crm_company_org_site_lifecycle",
            "ix_crm_company_org_owner",
            "ix_crm_company_name_trgm",
            "ix_crm_company_name_bigram",
        } <= indexes
        assert "~~*" in operators, f"自定义 ILIKE 运算符不在本 schema：{operators}"

        down = run_alembic("downgrade", "-1", schema=schema)
        assert down.returncode == 0, f"downgrade -1 失败\n{down.stdout}\n{down.stderr}"

        # 只有两个 revision：downgrade -1 回到 0001 —— 表与原有约束/索引都还在，
        # 仅 0002 的 bigram 索引 + 运算符 + 函数被撤销。
        with engine.connect() as connection:
            connection.execute(text(f'SET search_path TO "{schema}"'))
            tables_after_down = {row[0] for row in connection.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
            )}
            indexes_after_down = {row[0] for row in connection.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            )}
            operators_after_down = {row[0] for row in connection.execute(
                text(
                    "SELECT o.oprname FROM pg_operator o "
                    "JOIN pg_namespace n ON n.oid = o.oprnamespace "
                    "WHERE n.nspname = current_schema()"
                )
            )}
            functions_after_down = {row[0] for row in connection.execute(
                text(
                    "SELECT p.proname FROM pg_proc p "
                    "JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = current_schema()"
                )
            )}
        assert "crm_company" in tables_after_down
        assert "ix_crm_company_name_trgm" in indexes_after_down
        assert "ix_crm_company_name_bigram" not in indexes_after_down
        assert "~~*" not in operators_after_down
        assert not {"bigrams", "bigrams_literal", "short_ilike"} & functions_after_down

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
            # 0002 的运算符也必须随 downgrade 撤销（只留表与 0001 的对象）
            leftover_op = connection.execute(
                text(
                    "SELECT count(*) FROM pg_operator o "
                    "JOIN pg_namespace n ON n.oid = o.oprnamespace "
                    "WHERE n.nspname = :s AND o.oprname = '~~*'"
                ),
                {"s": schema},
            ).scalar_one()
        assert remaining == [("pg_trgm",)], "downgrade 后 pg_trgm 扩展不见了，会连带废掉其他表的三元组索引"
        assert leftover_op == 0, "downgrade 后自定义 ~~* 运算符仍残留"
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def test_alembic_check_detects_no_drift(engine, schema_name: str) -> None:
    """alembic check：模型与库完全一致，没有未生成的变更。

    必须显式依赖 session 级 engine fixture，否则在随机用例顺序下该测试可能先于任何 conn 用例
    运行，此时 session schema 还没建、更没 upgrade，alembic check 会报 Target database is not up to date。
    """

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
    """部署提示：库 locale 能否给中文抽 trigram（影响 pg_trgm 3 字路径，不影响 bigram 路径）。

    纯 C locale 下 show_trgm() 对中文返回空数组，名称的 GIN 三元组索引建得出却「索引不到词」，
    3 字模糊查询会静默退回 Seq Scan。此时本用例与 3 字命中用例都 skip 并说明原因；
    订单 AC4 的 2 字关键字走的是 bigram 表达式索引，不依赖 locale。
    """

    trigrams = conn.execute(text("SELECT show_trgm('示例科')")).scalar_one()
    if not trigrams:
        pytest.skip(
            "当前数据库 locale 抽不出中文三元组（show_trgm('示例科') 为空，多为纯 C locale）；"
            "建议用 ENCODING UTF8 + LC_CTYPE C.UTF-8 或 zh_CN.UTF-8 建库。"
            "bigram 路径（AC4 的 2 字关键字）不受影响，因此整套用例仍为绿色。"
        )
    assert isinstance(trigrams, list) and len(trigrams) > 0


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


def test_name_short_ilike_uses_bigram_index(conn, capsys):
    """AC4（订单原文）：name ILIKE '%示例%' —— 2 字中文关键字命中新建的 bigram GIN 索引。

    字面 SQL 原样执行（不包 COALESCE、不改写法、不关 enable_seqscan）；
    依赖的是会话 search_path 把本 schema 放在 pg_catalog 之前，让 ~~* 解析到 short_ilike，
    该函数里的 bigrams(a) @> bigrams_literal(p) 与表达式索引 bigrams(name) 对上。
    """

    total = _seed_5000(conn)
    assert total == SEED_ROWS
    # 确认没有用 enable_seqscan=off 之类的强制开关
    assert conn.execute(text("SHOW enable_seqscan")).scalar_one() == "on"

    plan = plan_of(conn, "SELECT id FROM crm_company WHERE name ILIKE '%示例%'")
    print("\n--- EXPLAIN (ANALYZE, BUFFERS) name ILIKE '%示例%' ---\n" + plan)

    assert "Bitmap Index Scan" in plan, f"计划里没有 Bitmap Index Scan：\n{plan}"
    assert "ix_crm_company_name_bigram" in plan, f"没有命中 bigram 索引：\n{plan}"
    assert "Seq Scan" not in plan, f"计划退化成了 Seq Scan：\n{plan}"
    # pg_trgm 对 2 字中文抽不出可区分三元组，这里不应该是三元组索引
    assert "ix_crm_company_name_trgm" not in plan, f"2 字模式不该命中三元组索引：\n{plan}"

    matched = conn.execute(
        text("SELECT count(*) FROM crm_company WHERE name ILIKE '%示例%'")
    ).scalar_one()
    assert matched == 3, f"期望命中 3 行示例企业，实际 {matched}"


def test_name_trigram_index_used(conn, capsys):
    """AC4 对照：3 字模式 name ILIKE '%示例科%' 命中 pg_trgm 的 GIN 三元组索引。

    pg_trgm 只能从「至少 3 个连续字符」里抽出可用于索引的 trigram；本用例在
    支持中文 trigram 的库（zh_CN.UTF-8 / 实测 C.UTF-8 亦可）上运行，locale 不支持时 skip。
    """

    if not trgm_usable(conn):
        pytest.skip("当前数据库 locale 抽不出中文三元组，pg_trgm 的 3 字路径不可用；bigram 路径不受 locale 影响")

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


def test_bigram_functions_semantics(conn):
    """bigram 函数语义 + short_ilike 与真实 ILIKE 等价（不改变查询结果）。"""

    # 1) 2 字切片、lower 归一化、不足 2 字返回空、NULL 保持 NULL（STRICT）
    assert set(conn.execute(text("SELECT bigrams('示例科技')")).scalar_one()) == {"示例", "例科", "科技"}
    assert set(conn.execute(text("SELECT bigrams('AbC')")).scalar_one()) == {"ab", "bc"}
    assert conn.execute(text("SELECT bigrams('示')")).scalar_one() == []
    assert conn.execute(text("SELECT bigrams('')")).scalar_one() == []
    assert conn.execute(text("SELECT bigrams(NULL)")).scalar_one() is None

    # 2) 模式里只取字面片段（% 与 _ 当分隔符）的 2 字切片；无法取时返回空数组
    assert set(conn.execute(text("SELECT bigrams_literal('%示例%')")).scalar_one()) == {"示例"}
    assert set(conn.execute(text("SELECT bigrams_literal('示例%')")).scalar_one()) == {"示例"}
    assert set(conn.execute(text("SELECT bigrams_literal('%示例_技%')")).scalar_one()) == {"示例"}
    assert conn.execute(text("SELECT bigrams_literal('%示_%')")).scalar_one() == []
    assert conn.execute(text("SELECT bigrams_literal('%有限公司%')")).scalar_one() != []

    # 3) short_ilike / 自定义 ~~* 与 pg_catalog 原生 ILIKE 结果完全一致
    _seed_5000(conn)
    conn.execute(
        text(
            "INSERT INTO crm_company (org_id, name) VALUES "
            "(:org, 'Example Mixed Case Ltd'), (:org, '示例贸易(香港)有限公司')"
        ),
        {"org": ORG_A},
    )
    conn.commit()
    patterns = [
        "%示例%",
        "%示例科%",
        "示例%",
        "%示例_技%",
        "%示_%",
        "%有限公司%",
        "%有限公司",
        "%不存在%",
        "%Example Mixed%",
        "%example mixed%",
        "%(香港)%",
        "%示",
        "%",
        "_",
    ]
    for pattern in patterns:
        real = conn.execute(
            text("SELECT count(*) FROM crm_company WHERE name OPERATOR(pg_catalog.~~*) :p"),
            {"p": pattern},
        ).scalar_one()
        shim = conn.execute(
            text("SELECT count(*) FROM crm_company WHERE name ILIKE :p"),
            {"p": pattern},
        ).scalar_one()
        assert real == shim, f"模式 {pattern!r} 下 short_ilike 与原生 ILIKE 结果不一致：{real} != {shim}"

    # 4) NULL 语义与 ILIKE 一致
    assert conn.execute(text("SELECT short_ilike(NULL, '%x%')")).scalar_one() is None
    assert conn.execute(text("SELECT short_ilike('abc', NULL)")).scalar_one() is None


def test_bigram_index_definition(conn):
    """bigram 索引必须是 GIN 表达式索引 ON bigrams(name)，且不能包 COALESCE（否则规划器对不上）。"""

    definition = conn.execute(
        text(
            "SELECT indexdef FROM pg_indexes "
            "WHERE schemaname = current_schema() AND indexname = 'ix_crm_company_name_bigram'"
        )
    ).scalar_one()
    normalised = " ".join(definition.split()).lower()
    assert "using gin" in normalised
    assert "bigrams" in normalised and "(name)" in normalised
    assert "coalesce" not in normalised


def test_seeded_names_are_fictional(conn):
    """数据合规自查：灌进去的名字全是杜撰的「城市实业N有限公司」这类模式。"""

    _seed_5000(conn)
    distinct_prefixes = conn.execute(
        text("SELECT DISTINCT left(name, 4) FROM crm_company ORDER BY 1")
    ).scalars().all()
    assert all(prefix.startswith("城市实业") or prefix.startswith("示例") for prefix in distinct_prefixes)