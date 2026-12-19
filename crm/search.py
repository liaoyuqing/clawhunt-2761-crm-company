"""会话 search_path 接入点：让 crm_company.name 的短关键字 ILIKE 走 bigram GIN 索引。

背景（详见 README「AC4：2 字中文关键字的索引方案」）：
  pg_trgm 以「3 个连续字符」为片段，两个汉字抽不出可区分三元组，所以 name ILIKE '%示例%'
  在 pg_trgm 下永远只能 Seq Scan。迁移 0002 在业务 schema 内补充了：
    1) 不可变函数 bigrams(text) / bigrams_literal(text)（相邻 2 字切片，lower 归一化）；
    2) 自定义 ~~* 运算符（即 ILIKE 的底层运算符）short_ilike(a, p)，
       语义等价于 a ILIKE p，并额外要求 bigrams(a) @> bigrams_literal(p) 以便走索引；
    3) 表达式 GIN 索引 ix_crm_company_name_bigram ON crm_company USING gin (bigrams(name))。

PostgreSQL 默认把 pg_catalog 隐式放在 search_path 最前面；只有把业务 schema 写在前面、
并把 pg_catalog 显式放到最后，`name ILIKE ...` 才会解析到我们定义的 ~~* 运算符。
所以每个会话必须执行本模块给出的 search_path：

    from crm.search import configure_engine
    engine = configure_engine(create_engine(dsn), schema="crm_company_dev")

或对已有连接：

    from crm.search import set_search_path
    set_search_path(connection, "crm_company_dev")

得到的 search_path 形如： "crm_company_dev", public, "<pg_trgm 所在 schema>", pg_catalog
（pg_trgm 所在 schema 自动探测；扩展未安装时省略该段）。
"""

from __future__ import annotations

from sqlalchemy import event, text

__all__ = [
    "trgm_schema",
    "build_search_path",
    "search_path_for",
    "set_search_path",
    "configure_engine",
]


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


def build_search_path(schema: str | None, ext_schema: str | None = None) -> str:
    """按「业务 schema → public → pg_trgm 所在 schema → pg_catalog」拼 search_path。

    pg_catalog 必须显式放在最后，否则 PostgreSQL 会把它隐式提前，自定义 ~~* 运算符就不会被选中。
    """

    parts: list[str] = []
    if schema:
        parts.append(f'"{schema}"')
    parts.append("public")
    if ext_schema and ext_schema not in (schema, "public"):
        parts.append(f'"{ext_schema}"')
    parts.append("pg_catalog")
    return ", ".join(parts)


def search_path_for(connection, schema: str | None) -> str:
    """在给定连接上探测 pg_trgm 的 schema 并拼出完整 search_path。"""

    return build_search_path(schema, trgm_schema(connection))


def set_search_path(connection, schema: str | None) -> str:
    """在当前事务里把会话 search_path 设好，返回实际设置的值。"""

    value = search_path_for(connection, schema)
    connection.execute(text(f"SET search_path TO {value}"))
    return value


def configure_engine(engine, schema: str | None):
    """给 SQLAlchemy Engine 挂 connect 事件，每个新连接自动 SET search_path。

    用法：`engine = configure_engine(create_engine(DSN), "crm_company_dev")`。
    注意：SET search_path 必须在连接建立后立即提交，否则连接归还连接池时的 rollback 会把它撤掉；
    这里在 connect 事件里执行后显式 commit（psycopg 在非 autocommit 模式下会先自动开启事务）。
    """

    def _on_connect(dbapi_connection, connection_record):  # noqa: ARG001 - SQLAlchemy 事件签名
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute(
                "SELECT n.nspname FROM pg_extension e "
                "JOIN pg_namespace n ON n.oid = e.extnamespace "
                "WHERE e.extname = 'pg_trgm'"
            )
            row = cursor.fetchone()
            ext = row[0] if row else None
            cursor.execute(f"SET search_path TO {build_search_path(schema, ext)}")
        finally:
            cursor.close()
        # psycopg 默认非 autocommit：SET 在隐式事务里，如果不提交，回到连接池 rollback 就丢了
        commit = getattr(dbapi_connection, "commit", None)
        if commit is not None and not getattr(dbapi_connection, "autocommit", False):
            commit()

    event.listen(engine, "connect", _on_connect)
    return engine
