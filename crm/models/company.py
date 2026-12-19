"""crm_company：会员企业主档，CRM 其余 7 个对象的外键根。

设计要点：
- 公共字段走 crm/models/base.py 的 CommonFieldsMixin（README「对接点」一节）；
- 枚举用 varchar + 具名 CHECK，不用 PG 原生 ENUM，后续加值只改 CHECK；
- uscc 的唯一性用部分唯一索引 (org_id, uscc) WHERE deleted_at IS NULL AND uscc IS NOT NULL，
  保证软删除后同一统一社会信用代码可以重新录入；
- name 上建 GIN gin_trgm_ops 索引供模糊搜索（扩展 pg_trgm 由迁移 CREATE EXTENSION IF NOT EXISTS 确保）；
- merged_into_id 自引用软合并（被合并的旧企业指向新企业），没有任何级联删除动作。
"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from crm.enums import ENUM_COLUMN_LENGTH, LifecycleStatus, StaffSize, sql_values
from crm.models.base import Base, CommonFieldsMixin

__all__ = [
    "CrmCompany",
    "CHECK_HEALTH_SCORE",
    "CHECK_LIFECYCLE_STATUS",
    "CHECK_STAFF_SIZE",
    "CHECK_INDUSTRY_CODE",
    "CHECK_USCC_FORMAT",
    "INDEX_ORG_SITE_LIFECYCLE",
    "INDEX_ORG_OWNER",
    "INDEX_NAME_TRGM",
    "INDEX_NAME_BIGRAM",
    "CONSTRAINT_ORG_USCC",
    "FK_MERGED_INTO",
]

CHECK_PGCODE = "23514"    # check_violation
UNIQUE_PGCODE = "23505"   # unique_violation
HARD_DELETE_PGCODE = "23503"  # foreign_key_violation：被引用的企业不能硬删

CHECK_HEALTH_SCORE = "ck_crm_company_health_score"
CHECK_LIFECYCLE_STATUS = "ck_crm_company_lifecycle_status"
CHECK_STAFF_SIZE = "ck_crm_company_staff_size"
CHECK_INDUSTRY_CODE = "ck_crm_company_industry_code"
CHECK_USCC_FORMAT = "ck_crm_company_uscc_format"

INDEX_ORG_SITE_LIFECYCLE = "ix_crm_company_org_site_lifecycle"
INDEX_ORG_OWNER = "ix_crm_company_org_owner"
INDEX_NAME_TRGM = "ix_crm_company_name_trgm"
INDEX_NAME_BIGRAM = "ix_crm_company_name_bigram"
CONSTRAINT_ORG_USCC = "uq_crm_company_org_uscc"
FK_MERGED_INTO = "fk_crm_company_merged_into_crm_company"

#: GB/T 4754-2017：门类字母 A-T + 两位大类数字，例如 I65（软件和信息技术服务业）。
INDUSTRY_CODE_PATTERN = "^[A-T][0-9]{2}$"
#: 统一社会信用代码 18 位：登记管理部门码 + 机构类别码 + 6 位行政区划 + 9 位主体标识 + 1 位校验码。
USCC_PATTERN = "^[0-9A-HJ-NPQRTUWXY]{2}[0-9]{6}[0-9A-HJ-NPQRTUWXY]{10}$"


class CrmCompany(CommonFieldsMixin, Base):
    """企业主档。"""

    __tablename__ = "crm_company"

    name: Mapped[str] = mapped_column(
        String(200), nullable=False, comment="企业全称"
    )
    short_name: Mapped[str | None] = mapped_column(String(50), comment="简称")
    uscc: Mapped[str | None] = mapped_column(
        String(18), comment="统一社会信用代码/营业执照号码；可空，部分唯一索引去重"
    )
    industry_code: Mapped[str | None] = mapped_column(
        String(8), comment="行业代码（GB/T 4754-2017 门类字母+两位大类，如 I65）"
    )
    lifecycle_status: Mapped[str] = mapped_column(
        String(ENUM_COLUMN_LENGTH),
        nullable=False,
        server_default=text("'prospect'"),
        comment="生命周期状态：prospect/signing/active/at_risk/churned",
    )
    lifecycle_changed_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), comment="生命周期状态最近变更时间"
    )
    health_score: Mapped[int | None] = mapped_column(
        SmallInteger, comment="健康分 0-100"
    )
    health_score_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), comment="健康分计算时间"
    )
    staff_size: Mapped[str | None] = mapped_column(
        String(ENUM_COLUMN_LENGTH), comment="人员规模：s1_20/s21_50/s51_200/s201_500/s500_plus"
    )
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), comment="客户经理（IAM 用户 id，不建跨模块外键）"
    )
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("crm_company.id", name=FK_MERGED_INTO, ondelete="SET NULL"),
        comment="被合并到的企业 id（自引用）",
    )

    merged_into: Mapped["CrmCompany | None"] = relationship(
        "CrmCompany",
        remote_side="CrmCompany.id",
        back_populates="merged_from",
        foreign_keys=[merged_into_id],
    )
    merged_from: Mapped[list["CrmCompany"]] = relationship(
        "CrmCompany",
        back_populates="merged_into",
        foreign_keys=[merged_into_id],
    )

    __table_args__ = (
        CheckConstraint(
            f"lifecycle_status IN ({sql_values(LifecycleStatus)})",
            name="lifecycle_status",
        ),
        CheckConstraint(
            f"staff_size IS NULL OR staff_size IN ({sql_values(StaffSize)})",
            name="staff_size",
        ),
        CheckConstraint(
            "health_score IS NULL OR (health_score >= 0 AND health_score <= 100)",
            name="health_score",
        ),
        CheckConstraint(
            f"industry_code IS NULL OR industry_code ~ '{INDUSTRY_CODE_PATTERN}'",
            name="industry_code",
        ),
        CheckConstraint(
            f"uscc IS NULL OR uscc ~ '{USCC_PATTERN}'",
            name="uscc_format",
        ),
        Index(
            CONSTRAINT_ORG_USCC,
            "org_id",
            "uscc",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND uscc IS NOT NULL"),
        ),
        Index(INDEX_ORG_SITE_LIFECYCLE, "org_id", "site_id", "lifecycle_status"),
        Index(INDEX_ORG_OWNER, "org_id", "owner_user_id"),
        Index(
            INDEX_NAME_TRGM,
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
        # 2 字中文关键字（AC4）：表达式 GIN 索引 ON bigrams(name)，由迁移 0002 创建；
        # 这里声明是为了让 alembic check 能对上库里的表达式索引（零漂移）。
        # 注意：表达式里不能包 COALESCE，否则查询侧对不上、规划器不会用。
        Index(
            INDEX_NAME_BIGRAM,
            text("bigrams(name)"),
            postgresql_using="gin",
        ),
    )

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<CrmCompany {self.name!r} status={self.lifecycle_status}>"