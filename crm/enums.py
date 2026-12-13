"""CRM 枚举常量。

一律用 varchar + CHECK 落库（不用 PG 原生 ENUM）：后续加值只改 CHECK，不动列类型，
也不会出现 ALTER TYPE ... ADD VALUE 无法回滚的问题。
"""

from __future__ import annotations

from enum import StrEnum

#: 枚举列宽：所有枚举列的 varchar 长度。最长取值 s500_plus / at_risk 为 9 个字符。
ENUM_COLUMN_LENGTH = 20


class LifecycleStatus(StrEnum):
    """企业生命周期状态（crm_company.lifecycle_status）。"""

    PROSPECT = "prospect"    # 潜在
    SIGNING = "signing"      # 签约中
    ACTIVE = "active"        # 在册会员
    AT_RISK = "at_risk"      # 流失风险
    CHURNED = "churned"      # 已流失


class StaffSize(StrEnum):
    """人员规模（crm_company.staff_size），取值即人数区间。"""

    S1_20 = "s1_20"          # 1-20
    S21_50 = "s21_50"        # 21-50
    S51_200 = "s51_200"      # 51-200
    S201_500 = "s201_500"    # 201-500
    S500_PLUS = "s500_plus"  # 500+


#: 中文标签，供前端/文档复用；不进数据库。
LIFECYCLE_LABELS: dict[LifecycleStatus, str] = {
    LifecycleStatus.PROSPECT: "潜在",
    LifecycleStatus.SIGNING: "签约中",
    LifecycleStatus.ACTIVE: "在册会员",
    LifecycleStatus.AT_RISK: "流失风险",
    LifecycleStatus.CHURNED: "已流失",
}

STAFF_SIZE_LABELS: dict[StaffSize, str] = {
    StaffSize.S1_20: "1-20 人",
    StaffSize.S21_50: "21-50 人",
    StaffSize.S51_200: "51-200 人",
    StaffSize.S201_500: "201-500 人",
    StaffSize.S500_PLUS: "500 人以上",
}


def sql_values(enum_cls: type[StrEnum]) -> str:
    """渲染成 CHECK ... IN (...) 里的字面量列表；模型与迁移读同一份取值，避免两处漂移。"""

    return ", ".join(f"'{member.value}'" for member in enum_cls)
