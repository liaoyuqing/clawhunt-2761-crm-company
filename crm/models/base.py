"""ORM 基类与公共字段 mixin。

【对接点 / 平台骨架】
平台骨架若已提供同名的 CommonFieldsMixin（id / org_id / site_id / created_at / created_by /
updated_at / deleted_at），本文件整个 mixin 可以直接删掉，company.py 改成继承骨架里的那个；
两边的列名、类型、默认值、server_default 完全一致（见下表），因此不需要回改迁移：

  id          UUID        PK，server_default gen_random_uuid()
  org_id      UUID        NOT NULL，多租户隔离键，每个查询都必须带上
  site_id     UUID        可空，会员空间站点维度
  created_at  timestamptz NOT NULL DEFAULT now()
  created_by  UUID        可空，操作人（IAM 用户 id，不建跨模块外键）
  updated_at  timestamptz NOT NULL DEFAULT now()，由 ORM onupdate 维护
  deleted_at  timestamptz 可空；非空 = 软删除，所有唯一约束都必须按 deleted_at IS NULL 设部分索引

骨架尚未落地期间由本文件提供，保证 company.py 与迁移脚本都只依赖这一处。
"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import DateTime, MetaData, func, text
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

#: 统一命名约定：约束/索引名由 SQLAlchemy 按模板生成，
#: alembic autogenerate 才能与库里既有对象对上名，报不出虚假漂移。
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """全项目唯一的 Declarative 基类；metadata 带命名约定。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class CommonFieldsMixin:
    """七个公共字段；声明为 mixin（非 abstract）以便被多个模型复用同一套列定义。"""

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
        comment="主键",
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), nullable=False, index=False, comment="组织（租户）id"
    )
    site_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), nullable=True, comment="站点 id"
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间"
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), nullable=True, comment="创建人（IAM 用户 id）"
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
        comment="更新时间",
    )
    deleted_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="软删除时间；非空即已删除"
    )

    @declared_attr.directive
    def __table_args__(cls) -> tuple:  # noqa: N805 - SQLAlchemy 约定
        """每个业务表都建 (org_id, 部分条件) 需要的 org_id 前缀索引在子类里补；这里只给公共的。"""

        return ()
