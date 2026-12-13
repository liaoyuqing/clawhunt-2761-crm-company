"""pytest 公共夹具：真实 PostgreSQL 16 + 每会话一个独立 schema。

连接串只从环境变量读取（CRM_TEST_DSN，缺省回落到 CRM_DB_DSN）；没有就整体 skip，
绝不硬编码口令。每个会话建一个随机 schema，跑 alembic upgrade head，退出时 DROP SCHEMA CASCADE，
因此不会污染同库其他工单的表。
"""

from __future__ import annotations

import os
import secrets
import string
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

REPO_ROOT = Path(__file__).resolve().parents[1]


def _dsn() -> str | None:
    for name in ("CRM_TEST_DSN", "CRM_DB_DSN"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


DSN = _dsn()

# 注意：conftest.py 里的 pytestmark 只对 conftest 自己生效，不会传播到测试模块。
# 真正让用例在无 DSN 时 skip 的是各测试模块文件头的 pytestmark（见 tests/test_crm_company_*.py）。
# 这里保留一份仅作说明，避免后来者误以为写在这里就够了。
pytestmark = pytest.mark.skipif(DSN is None, reason="未设置 CRM_TEST_DSN / CRM_DB_DSN，跳过真实 PG 用例")


def trgm_schema(connection) -> str | None:
    """pg_trgm 实际所在的 schema。扩展是库级共享资产，可能被别的工单装进了非 public schema。"""

    row = connection.execute(
        text(
            "SELECT n.nspname FROM pg_extension e "
            "JOIN pg_namespace n ON n.oid = e.extnamespace "
            "WHERE e.extname = 'pg_trgm'"
        )
    ).first()
    return row[0] if row else None


def search_path_for(connection, schema: str) -> str:
    """目标 schema → public → pg_trgm 所在 schema，保证 gin_trgm_ops 能解析。"""

    parts = [f'"{schema}"', "public"]
    ext = trgm_schema(connection)
    if ext and ext not in (schema, "public"):
        parts.append(f'"{ext}"')
    return ", ".join(parts)


def run_alembic(*args: str, schema: str, dsn: str | None = None) -> subprocess.CompletedProcess[str]:
    """在指定 schema 上跑 alembic，返回 CompletedProcess（测试断言 returncode 与输出）。"""

    env = dict(os.environ)
    env["CRM_DB_DSN"] = dsn or DSN or ""
    env["CRM_DB_SCHEMA"] = schema
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )


def random_schema(prefix: str = "crm_t") -> str:
    suffix = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(10))
    return f"{prefix}_{suffix}"


@pytest.fixture(scope="session")
def dsn() -> str:
    assert DSN is not None
    return DSN


@pytest.fixture(scope="session")
def schema_name() -> str:
    return random_schema()


@pytest.fixture(scope="session")
def engine(dsn: str, schema_name: str) -> Iterator[Engine]:
    eng = create_engine(dsn, future=True)
    with eng.begin() as conn:
        # 先清掉同名残留：上一轮异常中断（Ctrl-C、连接断）可能没跑到 teardown，
        # 直接 CREATE SCHEMA 会抛 DuplicateSchema 让整组用例全 ERROR。
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
        conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
    result = run_alembic("upgrade", "head", schema=schema_name)
    if result.returncode != 0:
        with eng.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
        pytest.fail(f"alembic upgrade head 失败：\n{result.stdout}\n{result.stderr}")
    try:
        yield eng
    finally:
        with eng.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
        eng.dispose()


@pytest.fixture()
def conn(engine: Engine, schema_name: str) -> Iterator[Connection]:
    """每个用例拿一条连接，search_path 只指向本会话 schema（public 在后，为了 pg_trgm 函数）。"""

    with engine.connect() as connection:
        connection.execute(text(f'SET search_path TO {search_path_for(connection, schema_name)}'))
        connection.execute(text("TRUNCATE TABLE crm_company"))
        connection.commit()
        try:
            yield connection
        finally:
            connection.rollback()
            connection.execute(text("TRUNCATE TABLE crm_company"))
            connection.commit()
