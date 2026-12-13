"""ORM 模型包。导入即注册到 Base.metadata（alembic autogenerate 依赖这一点）。"""

from crm.models.base import Base, CommonFieldsMixin
from crm.models.company import CrmCompany

__all__ = ["Base", "CommonFieldsMixin", "CrmCompany"]
