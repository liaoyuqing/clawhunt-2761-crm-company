"""用例共用的小工具：所有数据都是虚构的示例企业名。"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.engine import Connection

#: 固定组织 / 站点，方便断言部分唯一索引的作用域
ORG_A = "11111111-1111-4111-8111-111111111111"
ORG_B = "22222222-2222-4222-8222-222222222222"
SITE_1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

#: 虚构的统一社会信用代码（18 位，字符集合规；全部为测试杜撰，不对应任何真实企业）
USCC_1 = "91110101MA000ABCD1"
USCC_2 = "91310101MB000EFGH2"

INSERT_SQL = text(
    """
    INSERT INTO crm_company (
        org_id, site_id, name, short_name, uscc, industry_code,
        lifecycle_status, health_score, staff_size, owner_user_id, deleted_at
    ) VALUES (
        :org_id, :site_id, :name, :short_name, :uscc, :industry_code,
        :lifecycle_status, :health_score, :staff_size, :owner_user_id, :deleted_at
    )
    RETURNING id
    """
)


def insert_company(
    conn,
    *,
    name="示例科技有限公司",
    org_id=ORG_A,
    site_id=SITE_1,
    short_name="示例科技",
    uscc=None,
    industry_code="I65",
    lifecycle_status="prospect",
    health_score=None,
    staff_size=None,
    owner_user_id=None,
    deleted_at=None,
):
    """插一行后返回 id；调用方自己 commit / 捕获异常。"""

    row = conn.execute(
        INSERT_SQL,
        {
            "org_id": org_id,
            "site_id": site_id,
            "name": name,
            "short_name": short_name,
            "uscc": uscc,
            "industry_code": industry_code,
            "lifecycle_status": lifecycle_status,
            "health_score": health_score,
            "staff_size": staff_size,
            "owner_user_id": owner_user_id,
            "deleted_at": deleted_at,
        },
    ).one()
    return row[0]


def soft_delete(conn, company_id):
    conn.execute(
        text("UPDATE crm_company SET deleted_at = now() WHERE id = :id"),
        {"id": company_id},
    )


def count_companies(conn):
    return conn.execute(text("SELECT count(*) FROM crm_company")).scalar_one()


def pgcode_of(exc):
    """从 SQLAlchemy / psycopg 抛出的异常里取出 PostgreSQL SQLSTATE。"""

    orig = getattr(exc, "orig", exc)
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def constraint_name_of(exc):
    """取出被撞的约束/索引名（psycopg 放在 diag.constraint_name）。"""

    orig = getattr(exc, "orig", exc)
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) if diag is not None else None
