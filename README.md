# crm_company — 会员企业主档（SQLAlchemy 2 + Alembic + PostgreSQL 16）

CRM 其余 7 个对象都以 `crm_company(id)` 为外键根，本仓库交付这张根表的**模型、枚举、迁移、约束与测试**。

- ORM：SQLAlchemy 2.x `Mapped` / `mapped_column` 声明式写法
- 迁移：两条 revision —— `0001_crm_company`（表/约束/索引）+ `0002_crm_company_bigram`（AC4 返修：2 字中文关键字 ILIKE 走索引）
- 数据库：PostgreSQL 16 + `pg_trgm`（3 字及以上用 GIN 三元组索引）+ bigram GIN 表达式索引（2 字中文关键字）
- 枚举：`varchar + 具名 CHECK`，不用 PG 原生 ENUM（加值只改 CHECK，可回滚）

## 目录

```
crm/
  enums.py               LifecycleStatus / StaffSize + 中文标签 + CHECK 取值渲染
  search.py              会话 search_path 接入点（configure_engine / set_search_path）
  models/base.py         Base（命名约定）+ CommonFieldsMixin（7 个公共字段）
  models/company.py      CrmCompany 模型、约束名/索引名常量、5 个 CHECK + 5 个索引
alembic/
  env.py                 只从环境变量读 DSN 与 schema；排除 alembic_version；search_path 拼装
  versions/0001_crm_company.py
  versions/0002_crm_company_bigram.py   bigram 函数 / ~~* 运算符 / 表达式索引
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

```bash
pip install -r requirements.txt
```

**locale 注意**：`pg_trgm` 对中文抽三元组依赖库的 `LC_CTYPE`。本次实测 `zh_CN.UTF-8` 与 `C.UTF-8`
两库都能抽出中文三元组（两库各 62 passed）；但纯 `C` locale（`LC_CTYPE=C`）下 `show_trgm('示例科')`
返回空数组，三元组索引「建得出却索引不到词」，3 字模糊查询会静默退回 Seq Scan。
用例不写死 locale 名，而是在运行时探测 `show_trgm('示例科')`：为空则 3 字用例与 locale 用例 skip 并说明原因，
2 字 bigram 路径不受 locale 影响、仍正常跑。生产建库建议显式用 `ENCODING UTF8` +
`LC_CTYPE='zh_CN.UTF-8'`（或 `C.UTF-8`），并在部署后跑一次 `pytest tests -q` 确认无 skip。

### 连接与迁移

DSN **只从环境变量读**，不写进任何文件；`CRM_DB_SCHEMA` 用于隔离，缺省 `public`。

```bash
# 例：postgresql+psycopg://<user>:<password>@<host>:5432/<db>
export CRM_DB_DSN='postgresql+psycopg://...'      # Windows: $env:CRM_DB_DSN='...'
export CRM_DB_SCHEMA='crm_company_dev'            # 建议非 public，按 schema 隔离

python -m alembic upgrade head                   # head = 0002_crm_company_bigram
python -m alembic downgrade -1                   # 撤掉 0002 的 bigram 对象，回到 0001（表仍在）
python -m alembic upgrade head
python -m alembic check          # 期望：No new upgrade operations detected
```

`alembic/env.py` 先 `CREATE SCHEMA IF NOT EXISTS` 再 `SET search_path`，版本表落在该 schema；
search_path 由 `crm/search.py::build_search_path` 拼成
`"<schema>", public, "<pg_trgm 所在 schema>", pg_catalog`（去重）。
**`pg_catalog` 必须显式放在最后**：PostgreSQL 默认把它隐式排在 search_path 最前面，那样 0002 自定义的
`~~*`（ILIKE）运算符不会被选中，2 字查询又会回到 Seq Scan。`alembic/env.py` 与测试 fixture 都已按此设置。

### 应用侧接入（search_path）

0002 的短关键字索引依赖会话 search_path 把业务 schema 放在 `pg_catalog` 之前。应用创建 Engine 时接上即可：

```python
from sqlalchemy import create_engine
from crm.search import configure_engine

engine = configure_engine(create_engine(dsn), schema="crm_company_dev")
```

`configure_engine` 挂在 SQLAlchemy 的 `connect` 事件上，每个新连接自动执行
`SET search_path TO "crm_company_dev", public, "<pg_trgm schema>", pg_catalog` 并提交。
已有连接可调用 `crm.search.set_search_path(connection, schema)`。
**直接用 psql 或其他工具时**需要手动 `SET search_path` 同样的值，否则 `name ILIKE '%示例%'` 仍会走 Seq Scan
（结果依然正确，只是没走索引）。

### 测试

```bash
export CRM_TEST_DSN='postgresql+psycopg://...'    # 缺省回落到 CRM_DB_DSN
python -m pytest tests -q
```

每个用例在独立随机 schema（`crm_t<10位>`）里跑完整 `upgrade head`，退出时 `DROP SCHEMA ... CASCADE`，
不会污染已有表。未提供 DSN 时整组 **62 条全部 skipped、退出码 0**（不是报错）：

```
$ python -m pytest tests -q          # 未设 CRM_TEST_DSN / CRM_DB_DSN
62 skipped in 0.10s
[EXIT 0]
```

skip 由两个测试模块文件头的 `pytestmark` 保证——**conftest.py 里的 `pytestmark` 不会传播到测试模块**，
只写在 conftest 里会让 fixture 直接抛 ERROR。`pg_trgm` 若被装在别的 schema，
`alembic/env.py`、`tests/conftest.py` 与 `crm/search.py` 都会先探测扩展的真实 schema 再拼 `search_path`，
否则建 GIN 索引时报 `operator class "gin_trgm_ops" does not exist`（实测在 `pg_trgm` 装在
`crm2761_dev` 的 `crm2761_test16` 库上仍 62 passed）。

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

公共字段的列定义集中在 `crm/models/base.py` 的 `CommonFieldsMixin`。0002 返修**没有**加列、
没有改任何列定义与既有约束——只新增了 schema 级函数/运算符与一个表达式索引（见 AC4 一节）。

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
| `ix_crm_company_name_trgm` | gin (name gin_trgm_ops) | 3 字及以上企业名模糊检索（pg_trgm） |
| `ix_crm_company_name_bigram` | gin (bigrams(name)) | 2 字中文关键字 ILIKE（AC4 返修） |

部分唯一索引是「软删除不阻塞重新录入」的关键：唯一性只对 `deleted_at IS NULL AND uscc IS NOT NULL`
的行生效，历史行随意堆积。

## 迁移审阅

### 0001_crm_company（autogenerate 之后人工改了 6 处）

1. 补 `CREATE EXTENSION IF NOT EXISTS pg_trgm` —— autogenerate 生成不出扩展，缺了它 `gin_trgm_ops`
   直接报 opclass 不存在。
2. `downgrade` **不** 执行 `DROP EXTENSION pg_trgm` —— 同库其他模块的三元组索引还在用，
   `CASCADE` 会连带删掉它们。扩展是库级共享资产，谁建谁不拆。
3. 删掉 autogenerate 误报的 `op.drop_table('alembic_version')` / `op.create_table('alembic_version')`：
   版本表被当成业务表比较了。同时在 `alembic/env.py` 里用 `include_object` 永久排除。
4. 列顺序按「公共字段在前、业务字段在后」重排，与 mixin 顺序一致（纯外观）。
5. 保留 `ck_crm_company_uscc_format`：18 位字符集约束，autogenerate 从模型带出，确认要。
6. 部分唯一索引的 `postgresql_where` 显式写死，与模型逐字一致，`downgrade` 同步带 where 子句。

### 0002_crm_company_bigram（AC4 返修，手工编写）

`upgrade` 按序创建 5 个对象：`bigrams(text)` 函数 → `bigrams_literal(text)` 函数 → `short_ilike(text,text)` 函数
→ 自定义 `~~*` 运算符 → 表达式索引 `ix_crm_company_name_bigram`。`downgrade` 按逆序只删这 5 个对象，
**不删 pg_trgm 扩展、不动表、不改既有约束**。表达式索引同时在 `crm/models/company.py` 的 `__table_args__`
里用 `Index(..., text("bigrams(name)"), postgresql_using="gin")` 声明，`alembic check` 零漂移（实测）。

## AC1–AC4 实测

全部在真实 PostgreSQL 16.16 上跑，原始输出见 `evidence/`（下文引用即其原文）。

### AC1 迁移往返 + 无漂移

```
$ alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_crm_company, crm_company: 会员企业主档（CRM 其余 7 个对象的外键根）。
INFO  [alembic.runtime.migration] Running upgrade 0001_crm_company -> 0002_crm_company_bigram, crm_company: 2 字中文关键字 ILIKE 走索引的 bigram 方案（AC4 返修）。
[EXIT 0]
$ alembic downgrade -1
INFO  [alembic.runtime.migration] Running downgrade 0002_crm_company_bigram -> 0001_crm_company, crm_company: 2 字中文关键字 ILIKE 走索引的 bigram 方案（AC4 返修）。
[EXIT 0]
$ alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade 0001_crm_company -> 0002_crm_company_bigram, crm_company: 2 字中文关键字 ILIKE 走索引的 bigram 方案（AC4 返修）。
[EXIT 0]
$ alembic current
0002_crm_company_bigram (head)
[EXIT 0]
$ alembic check
No new upgrade operations detected.
[EXIT 0]
```

`downgrade -1` 从 0002 回到 0001：表、约束、0001 的 4 个显式索引（uq + 3 个业务索引，另有主键）与 pg_trgm 都还在，只 0002 的
bigram 索引/运算符/函数被撤销（跨两个 revision，所以 `downgrade -1` 不再删表；用例按这一事实断言）。
用例 `test_upgrade_downgrade_roundtrip`、`test_downgrade_keeps_pg_trgm`、`test_alembic_check_detects_no_drift`。

### AC2 部分唯一索引：撞 23505，软删后可重插（AC4 返修未改动）

```
1) INSERT 甲公司 uscc=91110101MA000ABCD1 -> OK id=f6c504a6-9fdc-45f0-b703-abaf48624ed2
2) INSERT 乙公司 同 org 同 uscc（未删） ->
   REJECTED sqlstate=23505 constraint=uq_crm_company_org_uscc
3) 软删 甲公司（UPDATE deleted_at = now()） -> 1 row
4) 软删后重插同 uscc -> OK id=ba53bd52-c32f-40f4-b761-624d37771213
5) 行数 = 2（1 条已软删 + 1 条在用）
```

### AC3 CHECK 拒绝越界与枚举外值（SQLSTATE 23514；AC4 返修未改动）

```
health_score=101 -> REJECTED sqlstate=23514 constraint=ck_crm_company_health_score
health_score=-1 -> REJECTED sqlstate=23514 constraint=ck_crm_company_health_score
lifecycle_status='renewing' -> REJECTED sqlstate=23514 constraint=ck_crm_company_lifecycle_status
lifecycle_status='PROSPECT' -> REJECTED sqlstate=23514 constraint=ck_crm_company_lifecycle_status
lifecycle_status='unknown' -> REJECTED sqlstate=23514 constraint=ck_crm_company_lifecycle_status
health_score=100 + lifecycle_status=at_risk -> OK id=e04fdd55-6d69-420c-9130-345131d600f2
```

### AC4（订单原文）name ILIKE '%示例%' 命中 bigram GIN 索引

灌 5000 行（4997 行 `城市实业N有限公司` + 3 行 `示例科技*`）后 `VACUUM (ANALYZE)`：
`rows=5000`，`heap=87`，`trgm_gin=187`，`bigram_gin=149` 页；`enable_seqscan=on`（没有强制开关）。
会话 search_path 为 `crm2761_evidence, public, pg_catalog`。

`EXPLAIN (ANALYZE, BUFFERS) SELECT id FROM crm_company WHERE name ILIKE '%示例%'` 原文：

```
Bitmap Heap Scan on crm_company  (cost=8.67..70.10 rows=1 width=16) (actual time=0.025..0.027 rows=3 loops=1)
  Recheck Cond: (bigrams((name)::text) @> '{示例}'::text[])
  Filter: ((name)::text OPERATOR(pg_catalog.~~*) '%示例%'::text)
  Heap Blocks: exact=1
  Buffers: shared hit=4
  ->  Bitmap Index Scan on ix_crm_company_name_bigram  (cost=0.00..8.67 rows=25 width=0) (actual time=0.020..0.020 rows=3 loops=1)
        Index Cond: (bigrams((name)::text) @> '{示例}'::text[])
        Buffers: shared hit=3
Planning:
  Buffers: shared hit=61
Planning Time: 0.735 ms
Execution Time: 0.039 ms
rows matched: 3
```

3 字对照 `name ILIKE '%示例科%'` → `ix_crm_company_name_trgm`（pg_trgm GIN）：

```
Bitmap Heap Scan on crm_company  (cost=12.81..17.08 rows=1 width=16) (actual time=0.128..0.156 rows=2 loops=1)
  Recheck Cond: ((name)::text OPERATOR(pg_catalog.~~*) '%示例科%'::text)
  Filter: (bigrams((name)::text) @> '{例科,示例}'::text[])
  Heap Blocks: exact=1
  Buffers: shared hit=4
  ->  Bitmap Index Scan on ix_crm_company_name_trgm  (cost=0.00..12.81 rows=1 width=0) (actual time=0.008..0.008 rows=2 loops=1)
        Index Cond: ((name)::text OPERATOR(pg_catalog.~~*) '%示例科%'::text)
        Buffers: shared hit=3
Planning:
  Buffers: shared hit=3
Planning Time: 0.521 ms
Execution Time: 0.190 ms
```

## AC4：2 字中文关键字的索引方案（返修新增）

### 为什么 pg_trgm 对 2 字中文无效

`pg_trgm` 以**三字符**片段建索引。中文一字一个字符，2 字模式 `%示例%` 抽出的三元组全部贴边、
无区分度，规划器用不上（实测原样）：

```
show_trgm(示例) -> 3 trigrams: ['0xd2754b', '0xe27294', '0xeb8294']
show_trgm(示例科) -> 4 trigrams: ['0xe27294', '0xeb8294', '0x068554', '0x2f1322']
show_trgm(示例科技) -> 5 trigrams: ['0xe27294', '0xeb8294', '0x2f1322', '0x637088', '0x661746']
```

所以不能靠给 `name` 再加一个 `gin_trgm_ops` 索引解决（同样抽不出），也不能靠调 planner 参数。
在不改字段与约束的前提下，0002 新增一套「相邻 2 字切片」通道：

| 对象 | 定义 | 说明 |
| --- | --- | --- |
| `bigrams(t text) → text[]` | `IMMUTABLE STRICT`；`lower(t)` 后取所有相邻 2 字切片并去重 | 长度 < 2 返回 `{}`；`NULL` 因 STRICT 仍为 NULL |
| `bigrams_literal(p text) → text[]` | `IMMUTABLE`；把 `%` 与 `_` 当分隔符，取字面片段里所有 2 字切片 | 模式没有 ≥2 字的字面片段时返回 `{}`，只可能多返候选行、不会漏行 |
| `short_ilike(a text, p text) → boolean` | `a OPERATOR(pg_catalog.~~*) p AND bigrams(a) @> bigrams_literal(p)` | ILIKE 运算符实现；函数内必须用 `OPERATOR(pg_catalog.~~*)`，直接写 ILIKE 会递归到自身 |
| 运算符 `~~* (text, text)` | 用户 schema 内 `CREATE OPERATOR`，指向 `short_ilike` | `ILIKE` 的底层运算符；只覆盖 `ILIKE`（`LIKE` 是 `~~`，见取舍） |
| `ix_crm_company_name_bigram` | `USING gin (bigrams(name))` | 表达式 GIN 索引；表达式不能包 `COALESCE`，否则与查询侧对不上 |

**为什么必须改 search_path**：PostgreSQL 默认隐式把 `pg_catalog` 排在 search_path 最前，
那样 `ILIKE` 还是原生 `pg_catalog.~~*`。显式把业务 schema 写在最前、`pg_catalog` 放最后后，
`name ILIKE '%示例%'` 解析到 `short_ilike`，其中的 `bigrams(name) @> bigrams_literal(p)`
与表达式索引 `bigrams(name)` 精确匹配、走 Bitmap Index Scan，外层仍保留原生 ILIKE 做精确复核。
`crm/search.py::configure_engine(engine, schema)` 把这个 search_path 挂到 SQLAlchemy 连接上（README「应用侧接入」）。

### 语义等价（不变更查询结果）

`short_ilike` 等价于原生 ILIKE 再附加一个「必然成立」的 bigram 超集条件；实测 8 组模式（含通配符、
大小写混合、无匹配、无字面片段）的计数与 `pg_catalog.~~*` 完全一致（原文）：

```
  '%示例%' : pg_catalog ILIKE=3  shim=3  OK
  '%示例科%' : pg_catalog ILIKE=2  shim=2  OK
  '示例%' : pg_catalog ILIKE=3  shim=3  OK
  '%示例_技%' : pg_catalog ILIKE=2  shim=2  OK
  '%示_%' : pg_catalog ILIKE=3  shim=3  OK
  '%有限公司%' : pg_catalog ILIKE=5000  shim=5000  OK
  '%不存在%' : pg_catalog ILIKE=0  shim=0  OK
  '%Example Mixed%' : pg_catalog ILIKE=0  shim=0  OK
```

用例 `test_bigram_functions_semantics` 对 `test_crm_company_migration.py` 里的同组模式（14 组）做逐条等价断言。

### 取舍与已知限制（必须知道）

1. **search_path 依赖**：只有会话 search_path 把业务 schema 放在 `pg_catalog` 之前，`ILIKE` 才会走 bigram 路径。
   `alembic/env.py`、测试 fixture、`crm/search.py` 已设好；直接用 psql 或未接 `configure_engine` 的连接，
   `name ILIKE '%示例%'` 仍会退回 Seq Scan（**结果正确**，只是不走索引）。
2. **索引体积与写入成本**：每行 `name` 维护第二棵 GIN 索引的 2 字切片集合；5000 行实测
   `bigram_gin=149` 页 vs `trgm_gin=187` 页（bigram 切分更少，体积反而略小）。写入时 INSERT/UPDATE `name`
   会同时维护两棵 GIN 索引，写放大与两棵索引同量级；`bigrams` 是 SQL `IMMUTABLE` 函数，不锁表、可并行。
3. **1 个字 / 模式中无 2 字字面片段**（如 `'%示_%'`、`'%a%'`）：`bigrams_literal` 返回 `{}`，
   `bigrams(name) @> '{}'` 恒真，索引条件失去过滤力，规划器通常会退化为 Seq Scan（实测 `%示_%` 为 Seq Scan，
   结果仍正确）。这是有意为之：宁可退化为全扫，也不能漏行。
4. **只覆盖 `ILIKE`，不覆盖 `LIKE`**：`~~*` 是 ILIKE 的运算符，`LIKE`（`~~`）未动；实测
   `name LIKE '%示例%'` 仍是 Seq Scan（原文 AC4-f）。需求原文写的是 `ILIKE`，不扩大改写的爆炸半径。
5. **locale 依赖**：bigram 路径不依赖 locale（`lower` + `substr` 按字符切，纯 C locale 也可用）；
   pg_trgm 的 3 字路径依赖 `LC_CTYPE`（纯 C locale 下 `show_trgm` 为空，见上）。两套索引互补，任一路径失效都不影响另一套。
6. **为什么不用 pg_bigm**：本实例 `pg_available_extensions` 只有 `pg_trgm`（无 `pg_bigm`/`pgroonga`/`zhparser`），
   客户私有化环境也不能假设有这些扩展；本方案只用库内 SQL 函数、运算符与标准 GIN，随迁移即可安装。
7. **回滚**：`downgrade -1` 逆序删索引 → 运算符 → 三个函数，不删 pg_trgm、不动表与既有约束（实测）。

## 用例矩阵

`python -m pytest tests -q` → **62 passed**（真实 PG16.16；`evidence/pytest-zh.txt` 51.55 s，
`evidence/pytest-verbose.txt` 52.32 s，干净副本 `evidence/pytest-clean.txt` 52.20 s，
`crm2761_test16` 库（`pg_trgm` 装在 `crm2761_dev`）`evidence/pytest-dirty-db.txt` 51.07 s；
不设 DSN → 62 skipped `evidence/pytest-nodsn.txt`）。AC4 返修新增与改写的用例如下：

| 用例 | 断言 |
| --- | --- |
| `test_name_short_ilike_uses_bigram_index` | **AC4 原文**：字面 SQL `name ILIKE '%示例%'` → Bitmap Index Scan on `ix_crm_company_name_bigram`，无 Seq Scan，命中 3 行；`enable_seqscan=on` |
| `test_name_trigram_index_used` | 3 字 `name ILIKE '%示例科%'` → `ix_crm_company_name_trgm`；locale 抽不出 trigram 时 skip |
| `test_bigram_functions_semantics` | bigrams / bigrams_literal 取值、lower 归一化、NULL 语义，以及 14 组模式与原生 ILIKE 结果一致 |
| `test_bigram_index_definition` | 索引是 `USING gin (bigrams(name))`，且未包 `COALESCE` |
| `test_database_locale_extracts_cjk_trigrams` | 库 locale 抽不出中文 trigram 时 skip 并说明（纯 C locale），不再红 |
| `test_downgrade_keeps_pg_trgm` | 反向：`downgrade -1` 后 `pg_trgm` 仍在，且自定义 `~~*` 运算符已撤销 |
| `test_upgrade_downgrade_roundtrip` | AC1：0002→0001→0002 往返成功，`downgrade -1` 后表在、bigram 对象不在，`alembic check` 无漂移 |
| `test_uscc_reusable_after_soft_delete` | 反向：软删后同 `uscc` 可重插，且第三条仍被拒 |
| `test_seeded_names_are_fictional` | 证据数据全是虚构名（左四字只允许 `城市实业` / `示例`），不含真实企业 |

其余 AC2/AC3 用例与 0001 结构断言未改动（详见 `tests/`）。

## 对接点（平台骨架集成）

1. **公共字段**：`crm/models/base.py` 是全项目唯一依赖基类的地方。骨架若已提供同名的 `CommonFieldsMixin`，
   **把本文件的 mixin 整段删掉、让 `CrmCompany` 继承骨架那个即可**：七列的名字、类型、可空性、
   `server_default` 与本文档「字段表」完全一致，因此**不需要回改迁移脚本**。若骨架列名不同（如 `tenant_id`），
   需同步改 `0001_crm_company.py` 的列定义与含 `org_id` 的索引，并重跑 `alembic check`。
2. **search_path**：应用接入必须用 `crm.search.configure_engine` 或等价地设置
   `SET search_path TO "<schema>", public, "<pg_trgm schema>", pg_catalog`，否则 AC4 的 2 字索引不会生效（结果仍正确）。
   若骨架已有统一的连接初始化，把 `crm.search.build_search_path` 的拼法并进去即可。
3. **迁移链**：0002 只依赖 0001 建立的表与 `pg_trgm` 扩展，对 CRM 其余 7 张表无影响；后续工单可继续在 0002 之后接 revision。
