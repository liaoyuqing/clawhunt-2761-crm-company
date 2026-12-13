"""Alembic 运行环境。

连接串只从环境变量 CRM_DB_DSN 读取，不落盘、不进仓库；另外可以用 CRM_DB_SCHEMA 指定 schema，
默认 public，测试用独立 schema 隔离。

【pg_trgm 的 schema 兼容】扩展是库级共享资产，可能被前一个工单装在任意 schema 里（实测踩过：
扩展装在 crm2761_dev，而 search_path 只有 public，于是 CREATE EXTENSION 因「已存在」变成 no-op，
建 GIN 索引时直接报 `operator class "gin_trgm_ops" does not exist`）。这里先查 pg_extension 拿到
扩展的真实 schema，再把它追加进 search_path，保证 upgrade 与 alembic check 都能解析 opclass。
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, text

# 让 alembic 在任意工作目录下都能 import 到 crm 包
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crm.models import Base  # noqa: E402

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _dsn() -> str:
    dsn = os.environ.get("CRM_DB_DSN", "").strip()
    if not dsn:
        raise RuntimeError(
            "环境变量 CRM_DB_DSN 未设置：请按 README「运行与测试」拼出 PostgreSQL 16 连接串，"
            "口令里若含 # 要写成 %23。"
        )
    return dsn


def include_object(obj, name, type_, reflected, compare_to):
    """把 alembic 自己的版本表排除在 autogenerate / alembic check 之外。

    连接串用的是独立 schema（CRM_DB_SCHEMA），alembic 默认只跳过默认 schema 里的版本表，
    不排除的话 alembic check 会一直报 `Detected removed table 'alembic_version'`。
    """

    if type_ == "table" and name == "alembic_version":
        return False
    return True


def _schema() -> str | None:
    schema = os.environ.get("CRM_DB_SCHEMA", "").strip()
    return schema or None


def trgm_schema(connection) -> str | None:
    """pg_trgm 实际所在的 schema；未安装时返回 None（由迁移负责 CREATE EXTENSION）。"""

    row = connection.execute(
        text(
            "SELECT n.nspname FROM pg_extension e "
            "JOIN pg_namespace n ON n.oid = e.extnamespace "
            "WHERE e.extname = 'pg_trgm'"
        )
    ).first()
    return row[0] if row else None


def build_search_path(schema: str | None, ext_schema: str | None) -> str:
    """按「目标 schema → public → 扩展 schema」拼 search_path（去重、保留原始大小写）。"""

    parts: list[str] = []
    if schema:
        parts.append(f'"{schema}"')
    parts.append("public")
    if ext_schema and ext_schema not in (schema, "public"):
        parts.append(f'"{ext_schema}"')
    return ", ".join(parts)


def run_migrations_offline() -> None:
    # offline 模式拿不到连接，无法探测扩展 schema；仅在 DSN 里自带 search_path 时生效。
    context.configure(
        url=_dsn(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=False,
        compare_type=True,
        include_object=include_object,
        version_table_schema=_schema(),
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_dsn(), future=True)
    schema = _schema()
    with engine.connect() as connection:
        if schema:
            connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
        # 扩展可能被别的工单装在其他 schema 里；先探测再拼 search_path，
        # 否则 CREATE EXTENSION 是 no-op、GIN 索引找不到 gin_trgm_ops。
        search_path = build_search_path(schema, trgm_schema(connection))
        connection.execute(text(f'SET search_path TO {search_path}'))
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            version_table_schema=schema,
            # 让 autogenerate 只比较目标 schema 内的对象，不把 public 里其他工单的表算成漂移
            include_schemas=False,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
