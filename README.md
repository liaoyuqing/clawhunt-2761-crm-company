# crm_company — 会员企业主档（SQLAlchemy 2 + Alembic + PostgreSQL 16）

CRM 其余 7 个对象都以 `crm_company(id)` 为外键根，本仓库交付这张根表的**模型、枚举、迁移、约束与测试**。

- ORM：SQLAlchemy 2.x `Mapped` / `mapped_column` 声明式写法
- 迁移：Alembic 单条 revision（`0001_crm_company`），autogenerate 生成后逐项人工审阅
- 数据库：PostgreSQL 16 + `pg_trgm`（`name` 的 GIN 三元组索引）
- 枚举：`varchar + 具名 CHECK`，不用 PG 原生 ENUM（加值只改 CHECK，可回滚）

## 目录

```
crm/
  enums.py               LifecycleStatus / StaffSize + 中文标签 + CHECK 取值渲染
  models/base.py         Base（命名约定）+ CommonFieldsMixin（7 个公共字段）
  models/company.py      CrmCompany 模型、约束名/索引名常量、5 个 CHECK + 4 个索引
alembic/
  env.py                 只从环境变量读 DSN 与 schema；排除 alembic_version 的 include_object
  versions/0001_crm_company.py
tests/
  conftest.py            pytest fixture：临时 schema + alembic 子进程 + conn
  _helpers.py            虚构测试数据与 SQLSTATE/约束名断言工具
  test_crm_company_constraints.py   AC2 / AC3 + 反向断言
  test_crm_company_migration.py     AC1 / AC4 + 反向断言 + 结构断言
scripts/collect_evidence.py         在真实库上重跑 AC1–AC4 并打印原始输出
```

## 依赖与运行环境

| 组件 | 版本（本次实测） |
| --- | --- |
| Python | 3.11.9（`StrEnum` 需 3.11+） |
| PostgreSQL | 16.16，需 `pg_trgm` 与 `gen_random_uuid()`（后者 PG13+ 内置） |
| SQLAlchemy | 2.0.36 |
| Alembic | 1.14.0 |
| psycopg | 3.2.3（驱动 `postgresql+psycopg://`） |
| pytest | 8.3.4 |

数据库必须用 UTF-8 编码、`LC_CTYPE` 为 `C.UTF-8` 或 `zh_CN.UTF-8`，否则 `show_trgm()` 抽不出
中文三元组、GIN 索引形同虚设（见「pg_trgm 与中文：已核实的边界」）。本次实测库为
`ENCODING UTF8 / zh_CN.UTF-8`。

```bash
pip install -r requirements.txt
```

### 连接与迁移

DSN **只从环境变量读**，不写进任何文件；`CRM_DB_SCHEMA` 用于隔离，缺省 `public`。

```bash
# 例：postgresql+psycopg://<user>:<password>@<host>:5432/<db>
export CRM_DB_DSN='postgresql+psycopg://...'      # Windows: $env:CRM_DB_DSN='...'
export CRM_DB_SCHEMA='crm_company_dev'            # 建议非 public，按 schema 隔离

python -m alembic upgrade head
python -m alembic downgrade -1
python -m alembic upgrade head
python -m alembic check          # 期望：No new upgrade operations detected
```

`alembic/env.py` 会先 `CREATE SCHEMA IF NOT EXISTS` 再 `SET search_path TO <schema>, public`，
版本表也落在该 schema 里，因此同一实例上多份工单可以互不干扰。

### 测试

```bash
export CRM_TEST_DSN='postgresql+psycopg://...'    # 缺省回落到 CRM_DB_DSN
python -m pytest tests -q
```

每个用例在独立随机 schema（`crm_t<10位>`）里跑完整 `upgrade head`，退出时 `DROP SCHEMA ... CASCADE`，
不会污染已有表。未提供 DSN 时整组 **60 条全部 skipped、退出码 0**（不是报错）：

```
$ python -m pytest tests -q          # 未设 CRM_TEST_DSN / CRM_DB_DSN
60 skipped in 0.15s
[EXIT 0]
```

skip 由两个测试模块文件头的 `pytestmark` 保证——**conftest.py 里的 `pytestmark` 不会传播到测试模块**，
只写在 conftest 里会让 fixture 直接抛 ERROR（实测 1 failed + 59 errors）。另外 `pg_trgm` 若被装在别的 schema，
`alembic/env.py` 与 `tests/conftest.py` 都会先探测扩展的真实 schema 再拼 `search_path`，否则建 GIN 索引时报
`operator class "gin_trgm_ops" does not exist`（实测在一个扩展装在 `crm2761_dev` 的脏库上仍 60 passed）。

## 字段表 `crm_company`

| 列 | 类型 | 可空 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | uuid | NOT NULL | `gen_random_uuid()` | 主键 |
| `org_id` | uuid | NOT NULL | — | 组织（租户）隔离键，所有查询必带 |
| `site_id` | uuid | NULL | — | 会员空间站点维度 |
| `created_at` | timestamptz | NOT NULL | `now()` | 创建时间 |
| `created_by` | uuid | NULL | — | 创建人（IAM 用户 id，不建跨模块外键） |
| `updated_at` | timestamptz | NOT NULL | `now()` | 更新时间，ORM `onupdate` 维护 |
| `deleted_at` | timestamptz | NULL | — | 软删除时间；非空即已删除 |
| `name` | varchar(200) | NOT NULL | — | 企业全称 |
| `short_name` | varchar(50) | NULL | — | 简称 |
| `uscc` | varchar(18) | NULL | — | 统一社会信用代码；可空，靠部分唯一索引去重 |
| `industry_code` | varchar(8) | NULL | — | GB/T 4754-2017 门类字母 + 两位大类，如 `I65` |
| `lifecycle_status` | varchar(20) | NOT NULL | `'prospect'` | 生命周期状态 |
| `lifecycle_changed_at` | timestamptz | NULL | — | 状态最近变更时间 |
| `health_score` | smallint | NULL | — | 健康分，CHECK 0–100 |
| `health_score_at` | timestamptz | NULL | — | 健康分计算时间 |
| `staff_size` | varchar(20) | NULL | — | 人员规模区间 |
| `owner_user_id` | uuid | NULL | — | 客户经理（IAM 用户 id，不建跨模块外键） |
| `merged_into_id` | uuid | NULL | — | 被合并到的企业 id，自引用 FK `ON DELETE SET NULL` |

公共字段的列定义集中在 `crm/models/base.py` 的 `CommonFieldsMixin`。

## 枚举表

`crm_company.lifecycle_status`（`crm/enums.py::LifecycleStatus`），默认 `prospect`：

| 取值 | 中文 | 含义 |
| --- | --- | --- |
| `prospect` | 潜在 | 已建档未签约 |
| `signing` | 签约中 | 合同流程进行中 |
| `active` | 在册会员 | 权益生效 |
| `at_risk` | 流失风险 | 到期/活跃度下滑 |
| `churned` | 已流失 | 不再续费 |

`crm_company.staff_size`（`crm/enums.py::StaffSize`），可空：

| 取值 | 中文 |
| --- | --- |
| `s1_20` | 1-20 人 |
| `s21_50` | 21-50 人 |
| `s51_200` | 51-200 人 |
| `s201_500` | 201-500 人 |
| `s500_plus` | 500 人以上 |

两处取值都由 `sql_values()` 渲染进 CHECK 字面量，模型和迁移读同一份枚举，不存在两处漂移。

## 约束与索引

| 对象 | 定义 | 作用 |
| --- | --- | --- |
| `pk_crm_company` | PRIMARY KEY (id) | — |
| `fk_crm_company_merged_into_crm_company` | FK (merged_into_id) → crm_company(id) ON DELETE SET NULL | 软合并链 |
| `ck_crm_company_health_score` | `health_score IS NULL OR (health_score >= 0 AND health_score <= 100)` | 健康分域 |
| `ck_crm_company_lifecycle_status` | `lifecycle_status IN ('prospect','signing','active','at_risk','churned')` | 枚举域 |
| `ck_crm_company_staff_size` | `staff_size IS NULL OR staff_size IN ('s1_20',...,'s500_plus')` | 枚举域 |
| `ck_crm_company_industry_code` | `industry_code IS NULL OR industry_code ~ '^[A-T][0-9]{2}$'` | GB/T 4754-2017 格式 |
| `ck_crm_company_uscc_format` | `uscc IS NULL OR uscc ~ '^[0-9A-HJ-NPQRTUWXY]{2}[0-9]{6}[0-9A-HJ-NPQRTUWXY]{10}$'` | 18 位字符集（排除 I/O/S/V/Z） |
| `uq_crm_company_org_uscc` | UNIQUE (org_id, uscc) **WHERE deleted_at IS NULL AND uscc IS NOT NULL** | 同租户信用代码去重，且软删后可重录 |
| `ix_crm_company_org_site_lifecycle` | btree (org_id, site_id, lifecycle_status) | 会员空间内按状态筛选 |
| `ix_crm_company_org_owner` | btree (org_id, owner_user_id) | 客户经理名下企业 |
| `ix_crm_company_name_trgm` | gin (name gin_trgm_ops) | 企业名模糊检索 |

部分唯一索引是「软删除不阻塞重新录入」的关键：唯一性只对 `deleted_at IS NULL AND uscc IS NOT NULL`
的行生效，历史行随意堆积。

## 迁移审阅（autogenerate 之后人工改了 6 处）

1. 补 `CREATE EXTENSION IF NOT EXISTS pg_trgm` —— autogenerate 生成不出扩展，缺了它 `gin_trgm_ops`
   直接报 opclass 不存在。
2. `downgrade` **不** 执行 `DROP EXTENSION pg_trgm` —— 同库其他模块的三元组索引还在用，
   `CASCADE` 会连带删掉它们。扩展是库级共享资产，谁建谁不拆。
3. 删掉 autogenerate 误报的 `op.drop_table('alembic_version')` / `op.create_table('alembic_version')`：
   版本表被当成业务表比较了。同时在 `alembic/env.py` 里用 `include_object` 永久排除。
4. 列顺序按「公共字段在前、业务字段在后」重排，与 mixin 顺序一致（纯外观）。
5. 保留 `ck_crm_company_uscc_format`：18 位字符集约束，autogenerate 从模型带出，确认要。
6. 部分唯一索引的 `postgresql_where` 显式写死，与模型逐字一致，`downgrade` 同步带 where 子句。

## AC1–AC4 实测

全部在本机真实 PostgreSQL 16.16 上跑，原始输出见 `evidence/`（下文引用即其原文）。

### AC1 迁移往返 + 无漂移

```
$ alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_crm_company, crm_company: 会员企业主档（CRM 其余 7 个对象的外键根）。
[EXIT 0]
$ alembic downgrade -1
INFO  [alembic.runtime.migration] Running downgrade 0001_crm_company -> , crm_company: 会员企业主档（CRM 其余 7 个对象的外键根）。
[EXIT 0]
$ alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_crm_company, crm_company: 会员企业主档（CRM 其余 7 个对象的外键根）。
[EXIT 0]
$ alembic check
No new upgrade operations detected.
[EXIT 0]
```

### AC2 部分唯一索引：撞 23505，软删后可重插

```
1) INSERT 甲公司 uscc=91110101MA000ABCD1 -> OK id=2d35b84a-93f6-4825-9ae8-0c926a5dbbc4
2) INSERT 乙公司 同 org 同 uscc（未删） ->
   REJECTED sqlstate=23505 constraint=uq_crm_company_org_uscc
3) 软删 甲公司（UPDATE deleted_at = now()） -> 1 row
4) 软删后重插同 uscc -> OK id=dc2ed048-e9e7-4887-b1a1-ff9862a0a7bd
5) 行数 = 2（1 条已软删 + 1 条在用）
```

### AC3 CHECK 拒绝越界与枚举外值（SQLSTATE 23514）

```
health_score=101 -> REJECTED sqlstate=23514 constraint=ck_crm_company_health_score
health_score=-1 -> REJECTED sqlstate=23514 constraint=ck_crm_company_health_score
lifecycle_status='renewing' -> REJECTED sqlstate=23514 constraint=ck_crm_company_lifecycle_status
lifecycle_status='PROSPECT' -> REJECTED sqlstate=23514 constraint=ck_crm_company_lifecycle_status
lifecycle_status='unknown' -> REJECTED sqlstate=23514 constraint=ck_crm_company_lifecycle_status
health_score=100 + lifecycle_status=at_risk -> OK id=15ad6b2b-1d82-439e-9d65-32e26cb172d0
```

### AC4 5000 行虚构企业名 + `VACUUM (ANALYZE)` + EXPLAIN

灌 5000 行（4997 行 `城市实业N有限公司` + 3 行 `示例科技*`）后执行 `VACUUM (ANALYZE) crm_company`：
`rows=5000`，`heap=87` 页，`gin=187` 页。

命中（3 字模式）：

```
Bitmap Heap Scan on crm_company  (cost=12.81..16.82 rows=1 width=16) (actual time=0.021..0.023 rows=2 loops=1)
  Recheck Cond: ((name)::text ~~* '%示例科%'::text)
  Heap Blocks: exact=1
  Buffers: shared hit=4
  ->  Bitmap Index Scan on ix_crm_company_name_trgm  (cost=0.00..12.81 rows=1 width=0) (actual time=0.015..0.015 rows=2 loops=1)
        Index Cond: ((name)::text ~~* '%示例科%'::text)
        Buffers: shared hit=3
Execution Time: 0.046 ms
```

对照：同样的查询、只把模式改成 2 个汉字 `%示例%`，planner 退回 Seq Scan：

```
Seq Scan on crm_company  (cost=0.00..149.50 rows=1 width=16) (actual time=2.391..2.393 rows=3 loops=1)
  Filter: ((name)::text ~~* '%示例%'::text)
  Rows Removed by Filter: 4997
  Buffers: shared hit=87
Execution Time: 2.401 ms
```

## pg_trgm 与中文：已核实的边界（本单最重要的工程结论）

`pg_trgm` 是把字符串切成**三字符**片段建索引。中文一个汉字就是一个字符，所以**只有两个字的中文
子串抽不出任何可用的三元组**：

```
show_trgm(示例) -> 3 trigrams: ['0xd2754b', '0xe27294', '0xeb8294']
show_trgm(示例科) -> 4 trigrams: ['0xe27294', '0xeb8294', '0x068554', '0x2f1322']
show_trgm(示例科技) -> 5 trigrams: ['0xe27294', '0xeb8294', '0x2f1322', '0x637088', '0x661746']
```

两条汉字的 `show_trgm` 只回 3 个条目，且都是两边补位（padding）产生的、对过滤毫无区分度的片段；
两条以上才开始出现真正跨字的三元组（`示例科` 的 `0x068554`、`0x2f1322`）。
在纯 `C` locale 的库上 `show_trgm('示例')` 直接返回空数组，索引完全失效。

结论与对策（已写进用例 `test_two_char_substring_has_no_usable_trigram` 固化）：

- 3 个汉字及以上的 `LIKE/ILIKE '%…%'` 正常走 Bitmap Index Scan（实测 0.05 ms / 5000 行）。
- **2 个汉字的模糊查询必然 Seq Scan**：即使 `SET enable_seqscan = off` 强行走 GIN，
  也会退化为扫整棵索引 + 全表 recheck（`Rows Removed by Index Recheck` 等于总行数），比 Seq Scan 更慢。
  因此不能靠调 planner 参数绕过。
- 2 个汉字但**锚定前缀**（`name LIKE '示例%'`）可命中索引，因为前缀能取到 2 个字符的 trigram：

```
Bitmap Heap Scan on crm_company  (cost=21.49..25.51 rows=1 width=16) (actual time=0.014..0.016 rows=3 loops=1)
  ->  Bitmap Index Scan on ix_crm_company_name_trgm  (cost=0.00..21.49 rows=1 width=0)
        Index Cond: ((name)::text ~~ '示例%'::text)
```

- 生产建议：企业名搜索框若允许 2 字输入，需**应用层限制最少 2 字但要求前端做前缀匹配**，
  或换 `pg_bigm`（二元组）扩展；`pg_trgm` 保持现状即满足 3 字以上的模糊检索需求，
  不必为 2 字场景额外加索引。

另外一条容易踩的坑：**灌数后必须 `VACUUM (ANALYZE)`，只 `ANALYZE` 不够。** GIN 的插入先落
pending list，planner 估代价时把 pending list 当成整棵索引要扫，于是退回 Seq Scan。
实测同一张 5000 行表：只 `ANALYZE` → Seq Scan；`VACUUM (ANALYZE)` → 上文的 Bitmap Heap Scan。
所以 `_seed_5000()` 与 `scripts/collect_evidence.py` 都用
`AUTOCOMMIT` 连接执行 `VACUUM (ANALYZE) crm_company`，且第二次批量插入后必须再 VACUUM 一次。

## 用例矩阵

`python -m pytest tests -q` → **60 passed**（真实 PG16；`evidence/pytest-verbose.txt` 53.13 s，干净副本 `evidence/pytest-clean.txt` 54.33 s，扩展装在别 schema 的脏库 `evidence/pytest-dirty-db.txt` 45.45 s）。两条 AC 之外的反向断言：

| 用例 | 断言 |
| --- | --- |
| `test_uscc_reusable_after_soft_delete` | 反向：软删后同 `uscc` 可重插，且第三条仍被拒 |
| `test_downgrade_keeps_pg_trgm` | 反向：`downgrade -1` 后 `pg_extension` 里 `pg_trgm` 仍在 |
| `test_two_char_substring_has_no_usable_trigram` | 把 2 字中文的限制固化成断言，防止日后误判「索引没建好」 |
| `test_database_locale_extracts_cjk_trigrams` | 部署陷阱守卫：库 locale 抽不出中文 trigram 时直接失败并提示建库参数 |
| `test_alembic_check_detects_no_drift` | `alembic check` 无漂移（模型 ↔ 迁移一致） |
| `test_partial_unique_index_definition` / `test_gin_trigram_index_definition` / `test_composite_indexes_definition` | 索引结构逐字核对（列序、`USING gin`、`gin_trgm_ops`、`WHERE` 子句） |
| `test_seeded_names_are_fictional` | 证据数据全是虚构名（左四字只允许 `城市实业` / `示例`），不含真实企业 |

## 对接点（平台骨架集成）

`crm/models/base.py` 是全项目唯一依赖基类的地方。骨架若已提供同名的 `CommonFieldsMixin`，
**把本文件的 mixin 整段删掉、让 `CrmCompany` 继承骨架那个即可**：七列的名字、类型、可空性、
`server_default` 与本文档「字段表」完全一致，因此**不需要回改迁移脚本**。若骨架的列名不同
（例如 `tenant_id` 而非 `org_id`），则需同步改 `alembic/versions/0001_crm_company.py` 的列定义
与三个含 `org_id` 的索引，并重跑 `alembic check` 确认无漂移。