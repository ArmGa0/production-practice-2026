"""Сверка числителей и знаменателей гипотез 1, 2, 4, 5 с результатами скриптов."""
import argparse
import csv
import json
import sqlite3
from pathlib import Path
case = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--db-dir', type=Path, default=case / 'data/db')
parser.add_argument('--results', type=Path, default=case / 'results')
args = parser.parse_args()
src = args.db_dir / 'yandex_dump'

def results(name):
    with (args.results / name).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))

def numbers(row, *fields):
    return tuple(int(row[field]) for field in fields)

metrics = json.loads((args.results / 'trial_metrics.json').read_text(encoding='utf-8'))
groups = metrics['groups']
with (src / 'payment_providers.csv').open(encoding='utf-8-sig', newline='') as f:
    provider_ids = {row[1]: row[0] for row in csv.reader(f, delimiter=';')}
providers = sorted((provider_ids[r['provider']], *numbers(r, 'orders', 'pending'))
                   for r in results('providers.csv') if r['sample'] == 'common_30d_full')
repeats = sorted((int(r['group'] == 'prior_trial'), *numbers(r, 'users', 'repeat_35d', 'paid_25_35d'))
                 for r in results('repeat.csv') if r['month'] == 'all')
recovery = [numbers(r, 'users', 'next_order', 'paid_24h', 'paid_7d')
            for r in results('recovery.csv') if r['month'] == 'all']
# В справочниках этой выгрузки у Lite код 5, у периода «1 месяц» код 1.
db=sqlite3.connect(':memory:')
db.execute('CREATE TABLE orders(id TEXT, u TEXT, p TEXT, amount REAL, status TEXT, created TEXT, updated TEXT, flag TEXT, trial TEXT, period TEXT, provider TEXT)')
with (src/'orders.csv').open(encoding='utf-8-sig',newline='') as f:
    db.executemany('INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?)',csv.reader(f,delimiter=';'))
db.executescript("""
CREATE INDEX lookup ON orders(u,created);
CREATE TABLE base AS SELECT u,
  min(CASE WHEN status='paid' AND trial='t' THEN created END) AS trial_date,
  min(CASE WHEN status='paid' AND trial='f' THEN created END) AS full_date,
  min(CASE WHEN status='failed' AND trial='f' THEN created END) AS fail_date
FROM orders WHERE amount>0 GROUP BY u;
CREATE UNIQUE INDEX users ON base(u);
CREATE VIEW dates AS SELECT julianday(max(created)) AS last_day FROM orders;
""")
def check(query, expected):
    rows=list(db.execute(query))
    print(rows)
    if rows != expected:
        raise ValueError(f'Расхождение SQL {rows} и результатов {expected}')
check("""SELECT count(*),sum(trial_date<full_date),sum(trial_date IS NULL),sum(trial_date>full_date),sum(trial_date=full_date) FROM base WHERE full_date IS NOT NULL""",[(sum(groups.values()),groups['after'],groups['direct'],groups['before'],0)])
check("""SELECT count(*),sum(coalesce(julianday(full_date)-julianday(trial_date)<=7,0)),
sum((full_date IS NULL OR julianday(full_date)-julianday(trial_date)>7) AND EXISTS
(SELECT 1 FROM orders o WHERE o.u=b.u AND o.status='failed' AND o.trial='f' AND 24*(julianday(o.created)-julianday(b.trial_date)) BETWEEN 71 AND 74))
FROM base b,dates WHERE julianday(trial_date)<=last_day-7 AND (full_date IS NULL OR full_date>=trial_date)""",[numbers(metrics['trial'], 'eligible', 'converted', 'failed_in_window')])
check("""SELECT provider,count(*),sum(status='pending') FROM orders,dates WHERE trial='f' AND amount>0 AND provider<>'' AND created>=(SELECT max(dt) FROM (SELECT min(created) dt FROM orders WHERE provider<>'' GROUP BY provider)) AND julianday(created)<=last_day-30 GROUP BY provider ORDER BY provider""",providers)
check("""SELECT coalesce(b.trial_date<b.full_date,0) prior_trial, count(*),
sum(EXISTS(SELECT 1 FROM orders o WHERE o.u=b.u AND o.created>b.full_date AND julianday(o.created)<=julianday(b.full_date)+35 AND o.status='paid' AND o.trial='f' AND o.amount>0)),
sum(EXISTS(SELECT 1 FROM orders o WHERE o.u=b.u AND julianday(o.created)-julianday(b.full_date) BETWEEN 25 AND 35 AND o.status='paid' AND o.trial='f' AND o.amount>0))
FROM base b JOIN orders f ON f.u=b.u AND f.created=b.full_date, dates WHERE f.p='5' AND f.period='1' AND julianday(b.full_date)<=last_day-35 GROUP BY prior_trial""",repeats)
check("""SELECT count(*), sum(EXISTS(SELECT 1 FROM orders o WHERE o.u=b.u AND o.trial='f' AND o.amount>0 AND o.created>b.fail_date AND julianday(o.created)<=julianday(b.fail_date)+7)),
sum(coalesce(julianday(full_date)-julianday(fail_date)<=1,0)),sum(coalesce(julianday(full_date)-julianday(fail_date)<=7,0))
FROM base b,dates WHERE julianday(fail_date)<=last_day-7 AND (full_date IS NULL OR full_date>fail_date)""",recovery)


print('Сверка результатов с SQL выполнена успешно.')
