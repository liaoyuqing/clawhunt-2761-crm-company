"""证据采集脚本：在真实 PostgreSQL 16 上重跑 AC1–AC4 并把原始输出打到 stdout。

用法（DSN 只从环境变量读，不落盘）：

    set CRM_TEST_DSN=postgresql+psycopg://user:pass@host:5432/db
    python scripts/collect_evidence.py > evidence/ac1-ac4-raw.txt 2>&1

脚本自建一个独立 schema、跑迁移往返（head=0002_crm_company_bigram）、灌 5000 行虚构企业名、
VACUUM ANALYZE，然后把 AC4 的 EXPLAIN (ANALYZE, BUFFERS) 原文（2 字 %示例% 走 bigram 索引、
3 字 %示例科% 走 pg_trgm 索引）与 bigram 函数/索引/约束定义逐条打印出来，最后 DROP SCHEMA。
输出不做美化或裁剪，便于审核方核对 README 里贴的原文与这里逐字一致。可重复执行。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from crm.search import set_search_path  # noqa: E402

SEED_ROWS = 5000
SCHEMA = os.environ.get('CRM_EVIDENCE_SCHEMA', 'crm2761_evidence')
ORG_ID = '11111111-1111-4111-8111-111111111111'
SITE_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
USCC_1 = '91110101MA000ABCD1'


def dsn() -> str:
    value = os.environ.get('CRM_TEST_DSN', '').strip() or os.environ.get('CRM_DB_DSN', '').strip()
    if not value:
        raise SystemExit('未设置 CRM_TEST_DSN / CRM_DB_DSN')
    return value


def header(title: str) -> None:
    print()
    print('=' * 78)
    print(title)
    print('=' * 78)


def explain(conn, sql: str, params: dict) -> str:
    rows = conn.execute(text('EXPLAIN (ANALYZE, BUFFERS) ' + sql), params).fetchall()
    return chr(10).join(row[0] for row in rows)


def alembic(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env['CRM_DB_DSN'] = dsn()
    env['CRM_DB_SCHEMA'] = SCHEMA
    env['PYTHONIOENCODING'] = 'utf-8'
    return subprocess.run(
        [sys.executable, '-m', 'alembic', *args],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True,
        encoding='utf-8', errors='replace', timeout=300,
    )


SEED_SQL = text(
    'INSERT INTO crm_company (org_id, site_id, name, industry_code, lifecycle_status) '
    'SELECT :org, :site, :prefix || g || :suffix, :industry, :status '
    'FROM generate_series(1, :n) AS g'
)

HIT_SQL = text(
    'INSERT INTO crm_company (org_id, site_id, name, industry_code, lifecycle_status) '
    'VALUES (:org, :site, :n1, :industry, :active), '
    '       (:org, :site, :n2, :industry, :signing), '
    '       (:org, :site, :n3, :industry2, :prospect)'
)


INSERT_ONE = text(
    'INSERT INTO crm_company (org_id, site_id, name, uscc, industry_code, '
    '                         lifecycle_status, health_score) '
    'VALUES (:org, :site, :name, :uscc, :industry, :status, :score) '
    'RETURNING id'
)


def insert_one(conn, name: str, *, uscc=None, health_score=None,
               lifecycle_status='prospect', industry_code='I65'):
    return conn.execute(INSERT_ONE, {
        'org': ORG_ID, 'site': SITE_ID, 'name': name, 'uscc': uscc,
        'industry': industry_code, 'status': lifecycle_status,
        'score': health_score,
    }).scalar_one()


def probe(conn, func, *args, **kwargs) -> str:
    """执行一次预期失败的写入，返回 SQLSTATE + 约束名，失败即回滚。"""
    try:
        func(conn, *args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - 证据脚本要把异常面貌原样打印
        orig = getattr(exc, 'orig', exc)
        diag = getattr(orig, 'diag', None)
        sqlstate = getattr(orig, 'sqlstate', None) or getattr(orig, 'pgcode', None)
        constraint = getattr(diag, 'constraint_name', None) if diag else None
        return 'REJECTED sqlstate=' + str(sqlstate) + ' constraint=' + str(constraint)
    finally:
        conn.rollback()
    return 'ACCEPTED（不应发生）'


def main() -> int:
    engine = create_engine(dsn(), future=True)
    with engine.begin() as connection:
        connection.execute(text('DROP SCHEMA IF EXISTS "' + SCHEMA + '" CASCADE'))
        connection.execute(text('CREATE SCHEMA "' + SCHEMA + '"'))

    header('AC1  alembic upgrade head -> downgrade -1 -> upgrade head, then alembic check')
    for args in (('upgrade', 'head'), ('downgrade', '-1'), ('upgrade', 'head'),
                 ('current',), ('check',)):
        result = alembic(*args)
        print('$ alembic ' + ' '.join(args))
        body = (result.stdout + result.stderr).strip()
        print(body if body else '(no output)')
        print('[EXIT ' + str(result.returncode) + ']')
        print()

    header('AC2  partial unique (org_id, uscc) WHERE deleted_at IS NULL AND uscc IS NOT NULL')
    with engine.connect() as conn:
        set_search_path(conn, SCHEMA)
        first = insert_one(conn, '示例科技有限公司', uscc=USCC_1)
        conn.commit()
        print('1) INSERT 甲公司 uscc=' + USCC_1 + ' -> OK id=' + str(first))
        print('2) INSERT 乙公司 同 org 同 uscc（未删） ->')
        print('   ' + probe(conn, insert_one, '示例二号有限公司', uscc=USCC_1))
        conn.rollback()
        print('3) 软删 甲公司（UPDATE deleted_at = now()） -> ' +
              str(conn.execute(text('UPDATE crm_company SET deleted_at = now() WHERE id = :i'),
                               {'i': first}).rowcount) + ' row')
        conn.commit()
        reuse = insert_one(conn, '示例三号有限公司', uscc=USCC_1)
        conn.commit()
        print('4) 软删后重插同 uscc -> OK id=' + str(reuse))
        print('5) 行数 = ' + str(conn.execute(text('SELECT count(*) FROM crm_company')).scalar_one()) +
              '（1 条已软删 + 1 条在用）')
        conn.execute(text('TRUNCATE crm_company'))
        conn.commit()

    header('AC3  CHECK 约束：health_score 0-100 与 lifecycle_status 枚举')
    with engine.connect() as conn:
        set_search_path(conn, SCHEMA)
        for value in (101, -1):
            print('health_score=' + str(value) + ' -> ' +
                  probe(conn, insert_one, '示例健康分', health_score=value))
            conn.rollback()
        for value in ('renewing', 'PROSPECT', 'unknown'):
            print('lifecycle_status=' + repr(value) + ' -> ' +
                  probe(conn, insert_one, '示例状态', lifecycle_status=value))
            conn.rollback()
        ok = insert_one(conn, '示例边界', health_score=100, lifecycle_status='at_risk')
        conn.commit()
        print('health_score=100 + lifecycle_status=at_risk -> OK id=' + str(ok))
        conn.execute(text('TRUNCATE crm_company'))
        conn.commit()

    header('AC2/AC3  constraint definitions')
    with engine.connect() as conn:
        set_search_path(conn, SCHEMA)
        for row in conn.execute(text(
            'SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint '
            'WHERE conrelid = to_regclass(:rel) ORDER BY conname',
        ), {'rel': SCHEMA + '.crm_company'}):
            print('  ' + row[0] + ': ' + row[1])

    header('AC4  seed ' + str(SEED_ROWS) + ' rows of fictional names -> VACUUM (ANALYZE)')
    with engine.connect() as conn:
        set_search_path(conn, SCHEMA)
        conn.execute(SEED_SQL, {'org': ORG_ID, 'site': SITE_ID, 'prefix': '城市实业',
                                'suffix': '有限公司', 'industry': 'I65',
                                'status': 'active', 'n': SEED_ROWS - 3})
        conn.execute(HIT_SQL, {'org': ORG_ID, 'site': SITE_ID,
                               'n1': '示例科技有限公司', 'n2': '示例科技服务有限公司',
                               'n3': '示例贸易有限公司', 'industry': 'I65',
                               'industry2': 'F52', 'active': 'active',
                               'signing': 'signing', 'prospect': 'prospect'})
        conn.commit()
        conn.execution_options(isolation_level='AUTOCOMMIT').execute(
            text('VACUUM (ANALYZE) crm_company')
        )

        header('环境')
        print('version   : ' + conn.execute(text('SELECT version()')).scalar_one())
        print('locale    : ' + conn.execute(text(
            "SELECT datcollate || ' / ' || datctype FROM pg_database "
            "WHERE datname = current_database()"
        )).scalar_one())
        print('search_path: ' + conn.execute(text('SHOW search_path')).scalar_one())
        print('enable_seqscan: ' + conn.execute(text('SHOW enable_seqscan')).scalar_one() +
              '（未使用任何强制开关）')
        print('rows      : ' + str(conn.execute(text('SELECT count(*) FROM crm_company')).scalar_one()))
        print('pages     : ' + conn.execute(text(
            "SELECT format('heap=%s trgm_gin=%s bigram_gin=%s', "
            "(SELECT relpages FROM pg_class WHERE relname = 'crm_company' AND relnamespace = to_regnamespace(:s)), "
            "(SELECT relpages FROM pg_class WHERE relname = 'ix_crm_company_name_trgm' AND relnamespace = to_regnamespace(:s)), "
            "(SELECT relpages FROM pg_class WHERE relname = 'ix_crm_company_name_bigram' AND relnamespace = to_regnamespace(:s)))"
        ), {'s': SCHEMA}).scalar_one())

        header('AC4-a  为什么 pg_trgm 不行：show_trgm 对 2 字中文抽不出可区分三元组')
        for sample in ('示例', '示例科', '示例科技', '城市实业1'):
            got = conn.execute(text('SELECT show_trgm(:s)'), {'s': sample}).scalar_one()
            print('show_trgm(' + sample + ') -> ' + str(len(got)) + ' trigrams: ' + str(got))

        header('AC4-b  bigram 函数取值（lower 归一化；% 与 _ 当分隔符；无字面片段返回空数组）')
        for sample in ('示例科技', 'AbC', '示'):
            got = conn.execute(text('SELECT bigrams(:s)'), {'s': sample}).scalar_one()
            print('bigrams(' + sample + ') = ' + str(got))
        for pat in ('%示例%', '示例%', '%示例_技%', '%示_%', '%有限公司%'):
            got = conn.execute(text('SELECT bigrams_literal(:p)'), {'p': pat}).scalar_one()
            print('bigrams_literal(' + repr(pat) + ') = ' + str(got))

        header('AC4-c  EXPLAIN (ANALYZE, BUFFERS)  name ILIKE \'%示例%\'（订单原文，2 字）—— bigram GIN 索引')
        print(explain(conn, 'SELECT id FROM crm_company WHERE name ILIKE :pat',
                      {'pat': '%示例%'}))
        print('rows matched: ' + str(conn.execute(
            text('SELECT count(*) FROM crm_company WHERE name ILIKE :pat'), {'pat': '%示例%'}).scalar_one()))

        header('AC4-d  EXPLAIN (ANALYZE, BUFFERS)  name ILIKE \'%示例科%\'（3 字）—— pg_trgm GIN 索引')
        print(explain(conn, 'SELECT id FROM crm_company WHERE name ILIKE :pat',
                      {'pat': '%示例科%'}))

        header('AC4-e  语义等价：自定义 ~~* 与 pg_catalog 原生 ILIKE 计数一致')
        for pat in ('%示例%', '%示例科%', '示例%', '%示例_技%', '%示_%',
                    '%有限公司%', '%不存在%', '%Example Mixed%'):
            real = conn.execute(
                text('SELECT count(*) FROM crm_company WHERE name OPERATOR(pg_catalog.~~*) :p'),
                {'p': pat},
            ).scalar_one()
            shim = conn.execute(
                text('SELECT count(*) FROM crm_company WHERE name ILIKE :p'), {'p': pat},
            ).scalar_one()
            print('  ' + repr(pat) + ' : pg_catalog ILIKE=' + str(real) + '  shim=' + str(shim) +
                  '  ' + ('OK' if real == shim else 'MISMATCH'))

        header('AC4-f  对照：name LIKE \'%示例%\'（LIKE，不是 ILIKE）不走 bigram 索引')
        print(explain(conn, 'SELECT id FROM crm_company WHERE name LIKE :pat', {'pat': '%示例%'}))

        header('索引清单')
        for row in conn.execute(text(
            'SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = :s ORDER BY indexname',
        ), {'s': SCHEMA}):
            print(row[0])
            print('    ' + row[1])

        header('0002 新增对象：运算符与函数')
        for row in conn.execute(text(
            'SELECT o.oprname, o.oid::regoperator::text FROM pg_operator o '
            'JOIN pg_namespace n ON n.oid = o.oprnamespace WHERE n.nspname = :s ORDER BY 1',
        ), {'s': SCHEMA}):
            print('operator ' + row[0] + ' ' + row[1])
        for row in conn.execute(text(
            'SELECT p.proname, p.provolatile, p.proisstrict, pg_get_function_identity_arguments(p.oid) '
            'FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace '
            'WHERE n.nspname = :s AND p.proname IN (\'bigrams\', \'bigrams_literal\', \'short_ilike\') '
            'ORDER BY 1',
        ), {'s': SCHEMA}):
            print('function ' + row[0] + '(' + row[3] + ') volatility=' + row[1] + ' strict=' + str(row[2]))

    header('清理')
    with engine.begin() as connection:
        connection.execute(text('DROP SCHEMA IF EXISTS "' + SCHEMA + '" CASCADE'))
    print('DROP SCHEMA "' + SCHEMA + '" CASCADE')
    engine.dispose()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())