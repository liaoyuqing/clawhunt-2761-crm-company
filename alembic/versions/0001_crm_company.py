"""crm_company: 会员企业主档（CRM 其余 7 个对象的外键根）。

Revision ID: 0001_crm_company
Revises:
Create Date: 2026-12-13 22:13:28.713533

人工审阅记录（autogenerate 之后逐项核对，见 README「迁移审阅」）：

1. 补 `CREATE EXTENSION IF NOT EXISTS pg_trgm`：autogenerate 生成不出扩展，但 name 的
   GIN gin_trgm_ops 索引依赖它，缺了 upgrade 会直接报 opclass 不存在。
2. downgrade **不** 执行 `DROP EXTENSION pg_trgm`：同一数据库里其他工单的三元组索引还在用，
   删扩展会连带废掉它们（CASCADE 甚至删索引）。扩展是库级共享资产，谁建谁不拆。
3. 删掉 autogenerate 误报的 `op.drop_table('alembic_version')` / `op.create_table('alembic_version')`：
   那是 alembic 自己的版本表，被当成业务表比较了，属于工具噪声，不是真实漂移。
   同时在 alembic/env.py 里用 include_object 永久排除它。
4. 表列顺序按「公共字段在前、业务字段在后」重排，与 crm/models/base.py 的 mixin 顺序一致；
   autogenerate 把 mixin 列排在后面，纯外观问题。
5. 补 `ck_crm_company_uscc_format`：18 位统一社会信用代码的字符集约束（排除 I/O/S/V/Z），
   autogenerate 从模型里带出来了，这里确认保留。
6. 部分唯一索引 `uq_crm_company_org_uscc` 的 postgresql_where 显式写成
   `deleted_at IS NULL AND uscc IS NOT NULL`，与模型一致；downgrade 里同步带上 where 子句。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_crm_company"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 与 crm/models/company.py 和 crm/enums.py 保持一致的常量，downgrade 重建对象时需要。
ORG_USCC_WHERE = sa.text("deleted_at IS NULL AND uscc IS NOT NULL")


def upgrade() -> None:
    # 1) 三元组扩展：name 的 GIN 索引依赖 gin_trgm_ops；已存在时 no-op。
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    # 2) 主表。公共字段在前，业务字段在后。
    op.create_table(
        "crm_company",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False,
                  comment="主键"),
        sa.Column("org_id", sa.UUID(), nullable=False, comment="组织（租户）id"),
        sa.Column("site_id", sa.UUID(), nullable=True, comment="站点 id"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False, comment="创建时间"),
        sa.Column("created_by", sa.UUID(), nullable=True, comment="创建人（IAM 用户 id）"),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False, comment="更新时间"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True,
                  comment="软删除时间；非空即已删除"),
        sa.Column("name", sa.String(length=200), nullable=False, comment="企业全称"),
        sa.Column("short_name", sa.String(length=50), nullable=True, comment="简称"),
        sa.Column("uscc", sa.String(length=18), nullable=True,
                  comment="统一社会信用代码/营业执照号码；可空，部分唯一索引去重"),
        sa.Column("industry_code", sa.String(length=8), nullable=True,
                  comment="行业代码（GB/T 4754-2017 门类字母+两位大类，如 I65）"),
        sa.Column("lifecycle_status", sa.String(length=20),
                  server_default=sa.text("'prospect'"), nullable=False,
                  comment="生命周期状态：prospect/signing/active/at_risk/churned"),
        sa.Column("lifecycle_changed_at", sa.DateTime(timezone=True), nullable=True,
                  comment="生命周期状态最近变更时间"),
        sa.Column("health_score", sa.SmallInteger(), nullable=True, comment="健康分 0-100"),
        sa.Column("health_score_at", sa.DateTime(timezone=True), nullable=True,
                  comment="健康分计算时间"),
        sa.Column("staff_size", sa.String(length=20), nullable=True,
                  comment="人员规模：s1_20/s21_50/s51_200/s201_500/s500_plus"),
        sa.Column("owner_user_id", sa.UUID(), nullable=True,
                  comment="客户经理（IAM 用户 id，不建跨模块外键）"),
        sa.Column("merged_into_id", sa.UUID(), nullable=True,
                  comment="被合并到的企业 id（自引用）"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_crm_company")),
        sa.ForeignKeyConstraint(
            ["merged_into_id"], ["crm_company.id"],
            name=op.f("fk_crm_company_merged_into_crm_company"),
            ondelete="SET NULL",
        ),
        # 具名 CHECK：报错信息里能直接看出是哪条规则被撞，也方便测试断言 23514。
        sa.CheckConstraint(
            "lifecycle_status IN ('prospect', 'signing', 'active', 'at_risk', 'churned')",
            name=op.f("ck_crm_company_lifecycle_status"),
        ),
        sa.CheckConstraint(
            "staff_size IS NULL OR staff_size IN "
            "('s1_20', 's21_50', 's51_200', 's201_500', 's500_plus')",
            name=op.f("ck_crm_company_staff_size"),
        ),
        sa.CheckConstraint(
            "health_score IS NULL OR (health_score >= 0 AND health_score <= 100)",
            name=op.f("ck_crm_company_health_score"),
        ),
        # GB/T 4754-2017 门类字母 A-T + 两位大类数字（如 I65）。
        sa.CheckConstraint(
            "industry_code IS NULL OR industry_code ~ '^[A-T][0-9]{2}$'",
            name=op.f("ck_crm_company_industry_code"),
        ),
        # 18 位统一社会信用代码的字符集（排除易混淆的 I/O/S/V/Z）。
        sa.CheckConstraint(
            "uscc IS NULL OR uscc ~ '^[0-9A-HJ-NPQRTUWXY]{2}[0-9]{6}[0-9A-HJ-NPQRTUWXY]{10}$'",
            name=op.f("ck_crm_company_uscc_format"),
        ),
    )

    # 3) 索引。部分唯一索引是「软删后可重录」的关键：只对未删除且有值的行为生效。
    op.create_index(
        "uq_crm_company_org_uscc",
        "crm_company",
        ["org_id", "uscc"],
        unique=True,
        postgresql_where=ORG_USCC_WHERE,
    )
    op.create_index(
        "ix_crm_company_org_site_lifecycle",
        "crm_company",
        ["org_id", "site_id", "lifecycle_status"],
        unique=False,
    )
    op.create_index(
        "ix_crm_company_org_owner",
        "crm_company",
        ["org_id", "owner_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_crm_company_name_trgm",
        "crm_company",
        ["name"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"name": "gin_trgm_ops"},
    )


def downgrade() -> None:
    # 只回收本迁移创建的对象；pg_trgm 是库级共享资产，刻意不 DROP（见文件头审阅记录 2）。
    op.drop_index("ix_crm_company_name_trgm", table_name="crm_company",
                  postgresql_using="gin", postgresql_ops={"name": "gin_trgm_ops"})
    op.drop_index("ix_crm_company_org_owner", table_name="crm_company")
    op.drop_index("ix_crm_company_org_site_lifecycle", table_name="crm_company")
    op.drop_index("uq_crm_company_org_uscc", table_name="crm_company",
                  postgresql_where=ORG_USCC_WHERE)
    op.drop_table("crm_company")
