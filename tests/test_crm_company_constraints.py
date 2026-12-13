"""crm_company 约束用例（AC2 / AC3 + 反向断言）。

AC2：同 org 两条未删除同 uscc → 23505（命中 uq_crm_company_org_uscc）；
     软删其中一条后同 uscc 可再插入（证明是「部分」唯一索引而不是全表唯一）。
AC3：health_score 101 / -1、lifecycle_status 枚举外值均被 CHECK 拒绝（23514），
     同时用 0 / 100 与全部合法枚举值做对照，证明只拦越界、不误伤边界。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.conftest import DSN

from tests._helpers import (
    ORG_A,
    ORG_B,
    USCC_1,
    USCC_2,
    constraint_name_of,
    count_companies,
    insert_company,
    pgcode_of,
    soft_delete,
)

# conftest 里的 pytestmark 不会传播到测试模块，必须在本模块再声明一次：
# 无 DSN 时整组用例 skip（exit 0），而不是 fixture 报 ERROR。
pytestmark = pytest.mark.skipif(DSN is None, reason="未设置 CRM_TEST_DSN / CRM_DB_DSN，跳过真实 PG 用例")


def run_catching(conn, fn):
    """执行 fn()；若抛 IntegrityError 返回 (SQLSTATE, 约束名)，否则返回 (None, None)。"""

    try:
        fn()
    except IntegrityError as exc:
        return pgcode_of(exc), constraint_name_of(exc)
    return None, None


# --------------------------------------------------------------------------- AC2


def test_uscc_partial_unique(conn):
    """同 org 两条未删除企业用同一 uscc → 23505，且命中的是具名部分唯一索引。"""

    insert_company(conn, uscc=USCC_1)
    conn.commit()

    code, constraint = run_catching(conn, lambda: (insert_company(conn, uscc=USCC_1), conn.commit()))
    conn.rollback()

    assert code == "23505", f"期望 23505 unique_violation，实际 {code}"
    assert constraint == "uq_crm_company_org_uscc", f"期望约束 uq_crm_company_org_uscc，实际 {constraint}"
    assert count_companies(conn) == 1


def test_uscc_reusable_after_soft_delete(conn):
    """反向断言 1：软删一条后，同一 uscc 必须能再次插入（证明部分是索引，不是全表唯一）。"""

    first = insert_company(conn, name="示例科技有限公司", uscc=USCC_1)
    conn.commit()

    soft_delete(conn, first)
    conn.commit()

    # 同 org、同 uscc、未删除 → 允许
    second = insert_company(conn, name="示例科技有限公司（重录）", uscc=USCC_1)
    conn.commit()
    assert second != first
    assert count_companies(conn) == 2, "软删 + 重录后应为 2 行（1 活 1 删）"

    # 再插第三条未删除同 uscc 又该被拒，说明索引仍在生效，不是被软删搞失效了
    code, constraint = run_catching(conn, lambda: (insert_company(conn, uscc=USCC_1), conn.commit()))
    conn.rollback()
    assert code == "23505"
    assert constraint == "uq_crm_company_org_uscc"


def test_uscc_same_code_across_orgs_allowed(conn):
    """跨 org 同 uscc 允许：唯一性作用域是 (org_id, uscc)。"""

    insert_company(conn, org_id=ORG_A, uscc=USCC_1)
    insert_company(conn, org_id=ORG_B, uscc=USCC_1)
    conn.commit()
    assert count_companies(conn) == 2


def test_uscc_null_rows_allowed(conn):
    """uscc 可空：多条 NULL（未采集到信用代码的线索）互不冲突。"""

    insert_company(conn, name="示例线索甲公司", uscc=None)
    insert_company(conn, name="示例线索乙公司", uscc=None)
    insert_company(conn, name="示例线索丙公司", uscc=None)
    conn.commit()
    assert count_companies(conn) == 3


def test_uscc_format_check(conn):
    """18 位信用代码字符集约束：含 I/O/S/V/Z 或位数不足都被拒。"""

    # 长度都必须是 18，否则先撞 varchar(18) 的 22001 截断，测不到 CHECK
    for bad in ("91110101MA000ABCD", "91110101MA000ABCDI", "91110101MA000ABCDZ"):
        code, constraint = run_catching(conn, lambda bad=bad: (insert_company(conn, uscc=bad), conn.commit()))
        conn.rollback()
        assert code == "23514", f"uscc={bad!r} 期望 23514，实际 {code}"
        assert constraint == "ck_crm_company_uscc_format"

    # 合法值可写入
    insert_company(conn, uscc=USCC_2)
    conn.commit()
    assert count_companies(conn) == 1


# --------------------------------------------------------------------------- AC3


@pytest.mark.parametrize("bad_score", [101, -1, 999, -100])
def test_health_score_out_of_range_rejected(conn, bad_score):
    """AC3：health_score 越界（101 / -1 等）→ 23514 ck_crm_company_health_score。"""

    code, constraint = run_catching(
        conn, lambda: (insert_company(conn, health_score=bad_score), conn.commit())
    )
    conn.rollback()
    assert code == "23514", f"health_score={bad_score} 期望 23514，实际 {code}"
    assert constraint == "ck_crm_company_health_score"


@pytest.mark.parametrize("good_score", [0, 1, 60, 99, 100, None])
def test_health_score_boundaries_accepted(conn, good_score):
    """边界对照：0 与 100 必须可写，NULL 也可写（未评分）。"""

    insert_company(conn, health_score=good_score)
    conn.commit()
    stored = conn.execute(text("SELECT health_score FROM crm_company")).scalar_one()
    assert stored == good_score


@pytest.mark.parametrize("bad_status", ["renewing", "PROSPECT", "", "active ", "unknown"])
def test_lifecycle_status_enum_rejected(conn, bad_status):
    """AC3：lifecycle_status 枚举外值（如 renewing）→ 23514 ck_crm_company_lifecycle_status。"""

    code, constraint = run_catching(
        conn, lambda: (insert_company(conn, lifecycle_status=bad_status), conn.commit())
    )
    conn.rollback()
    assert code == "23514", f"lifecycle_status={bad_status!r} 期望 23514，实际 {code}"
    assert constraint == "ck_crm_company_lifecycle_status"


@pytest.mark.parametrize("status", ["prospect", "signing", "active", "at_risk", "churned"])
def test_lifecycle_status_all_legal_values_accepted(conn, status):
    """五个合法枚举值全部可写。"""

    insert_company(conn, lifecycle_status=status)
    conn.commit()
    assert conn.execute(text("SELECT lifecycle_status FROM crm_company")).scalar_one() == status


def test_lifecycle_status_default_is_prospect(conn):
    """不显式给值时默认 prospect（server_default 生效）。"""

    conn.execute(
        text(
            """
            INSERT INTO crm_company (org_id, name)
            VALUES (:org_id, :name)
            """
        ),
        {"org_id": ORG_A, "name": "示例默认状态有限公司"},
    )
    conn.commit()
    assert conn.execute(text("SELECT lifecycle_status FROM crm_company")).scalar_one() == "prospect"


@pytest.mark.parametrize("bad_size", ["s0_10", "s20_50", "500plus", "S1_20"])
def test_staff_size_enum_rejected(conn, bad_size):
    """staff_size 枚举外值同样被 CHECK 拒绝。"""

    code, constraint = run_catching(
        conn, lambda: (insert_company(conn, staff_size=bad_size), conn.commit())
    )
    conn.rollback()
    assert code == "23514", f"staff_size={bad_size!r} 期望 23514，实际 {code}"
    assert constraint == "ck_crm_company_staff_size"


@pytest.mark.parametrize("size", ["s1_20", "s21_50", "s51_200", "s201_500", "s500_plus", None])
def test_staff_size_legal_values_accepted(conn, size):
    insert_company(conn, staff_size=size)
    conn.commit()
    assert conn.execute(text("SELECT staff_size FROM crm_company")).scalar_one() == size


@pytest.mark.parametrize("bad_code", ["65", "I6", "I650", "i65", "A0", "U65"])
def test_industry_code_format_rejected(conn, bad_code):
    """GB/T 4754-2017：门类字母 A-T + 两位大类数字，别的一律拒绝。"""

    code, constraint = run_catching(
        conn, lambda: (insert_company(conn, industry_code=bad_code), conn.commit())
    )
    conn.rollback()
    assert code == "23514", f"industry_code={bad_code!r} 期望 23514，实际 {code}"
    assert constraint == "ck_crm_company_industry_code"


@pytest.mark.parametrize("good_code", ["I65", "A01", "T99", "C39", None])
def test_industry_code_legal_values_accepted(conn, good_code):
    insert_company(conn, industry_code=good_code)
    conn.commit()
    assert conn.execute(text("SELECT industry_code FROM crm_company")).scalar_one() == good_code


# --------------------------------------------------------------------------- 其他字段语义


def test_merged_into_self_reference(conn):
    """merged_into_id 自引用：可指向已存在的企业；指向不存在的 id 触发 23503。"""

    survivor = insert_company(conn, name="示例存续有限公司")
    merged = insert_company(conn, name="示例被合并有限公司")
    conn.execute(
        text("UPDATE crm_company SET merged_into_id = :target WHERE id = :id"),
        {"target": survivor, "id": merged},
    )
    conn.commit()
    assert conn.execute(
        text("SELECT merged_into_id FROM crm_company WHERE id = :id"), {"id": merged}
    ).scalar_one() == survivor

    code, constraint = run_catching(
        conn,
        lambda: conn.execute(
            text("UPDATE crm_company SET merged_into_id = :target WHERE id = :id"),
            {"target": "99999999-9999-4999-8999-999999999999", "id": merged},
        ),
    )
    conn.rollback()
    assert code == "23503", f"指向不存在企业期望 23503，实际 {code}"
    assert constraint == "fk_crm_company_merged_into_crm_company"


def test_soft_delete_keeps_row(conn):
    """软删除只是写 deleted_at，不物理删行（审计与合并追溯需要）。"""

    company_id = insert_company(conn, uscc=USCC_1)
    conn.commit()
    soft_delete(conn, company_id)
    conn.commit()
    assert count_companies(conn) == 1
    assert conn.execute(text("SELECT deleted_at FROM crm_company")).scalar_one() is not None