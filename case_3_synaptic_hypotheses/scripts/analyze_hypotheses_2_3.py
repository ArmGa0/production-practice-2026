"""Статусы заказов и первые покупки после периода наблюдения за рекламой."""

import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from math import sqrt
from pathlib import Path

from analyze_trial_funnel import csv_rows, load_orders

WINDOW = timedelta(days=30)
BUCKETS = [(1, "1"), (2, "2–5"), (6, "6–20"), (21, "21–50"), (51, "51–100"), (101, "101+")]


def write_table(path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(header)
        writer.writerows(rows)


def percent(value, total):
    return f"{100 * value / total:.4f}" if total else ""


def payment_tables(orders, providers, end, output):
    # Сравнение за общий период исключает месяцы, когда одного из провайдеров ещё нет.
    first_seen = {}
    for order in orders:
        provider = order["provider_id"]
        if provider:
            created = order["created_at"]
            first_seen[provider] = min(created, first_seen.get(provider, created))
    common_start = max(first_seen.values())
    print("Общее окно", common_start, end - WINDOW)
    stats = defaultdict(Counter)
    flags = defaultdict(Counter)
    for order in orders:
        name = providers[order["provider_id"]]
        created = order["created_at"]
        status = order["status"]
        stats["all", name][status] += 1
        flags[name, order["trial"], order["pre_payment"]][status] += 1
        if created <= end - WINDOW:
            stats["age_30d", name][status] += 1
            if created >= common_start and order["provider_id"]:
                stats["common_30d", name][status] += 1
                if order["trial"] == "f" and order["amount"] > 0:
                    stats["common_30d_full", name][status] += 1

    def summarize(counts):
        total = sum(counts.values())
        if set(counts) - {"paid", "failed", "pending"}:
            raise ValueError("Неизвестный статус заказа")
        return [total, counts["paid"], counts["failed"], counts["pending"],
                percent(counts["paid"], total), percent(counts["pending"], total)]

    columns = ["orders", "paid", "failed", "pending", "paid_pct", "pending_pct"]
    write_table(output / "providers.csv", ["sample", "provider", *columns],
                [(*key, *summarize(values)) for key, values in sorted(stats.items())])
    write_table(output / "payment_flags.csv", ["provider", "trial", "pre_payment", *columns],
                [(*key, *summarize(values)) for key, values in sorted(flags.items())])


def ad_events(path):
    for _, user, created in csv_rows(path):
        yield user, datetime.fromisoformat(created)


def draw_ads(rows, path):
    """Доли первых полных оплат и 95%-е интервалы Уилсона по пользователям."""
    points = []
    z = 1.96
    for label, _, eligible, paid, *_ in rows:
        if not eligible:
            continue
        rate = paid / eligible
        divisor = 1 + z**2 / eligible
        center = (rate + z**2 / (2 * eligible)) / divisor
        radius = z * sqrt(rate * (1 - rate) / eligible + z**2 / (4 * eligible**2)) / divisor
        points.append((label, paid, eligible, rate, center - radius, center + radius))
    if not points:
        raise ValueError("Нет пользователей с полным окном наблюдения")
    maximum = max(point[-1] for point in points) * 1.08

    def x(value):
        return 175 + 522 * value / maximum

    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="420" viewBox="0 0 1000 420">',
        '<rect width="1000" height="420" fill="white"/>',
        '<g font-family="Arial, sans-serif" fill="#163250" font-size="17">',
        '<text x="24" y="34" font-size="23" font-weight="bold">Первая полная оплата в следующие 30 дней</text>',
        '<text x="24" y="66">Просмотры</text><text x="735" y="66">Доля</text>',
        '<text x="825" y="66">Оплатили / всего</text>',
    ]
    for i in range(6):
        tick = i * maximum / 5
        parts.append(f'<path d="M{x(tick)} 78 V341" stroke="#d7e1eb"/>')
        value = f"{tick:.2%}".replace(".", ",")
        parts.append(f'<text x="{x(tick)}" y="366" text-anchor="middle">{value}</text>')
    for i, (label, paid, eligible, rate, low, high) in enumerate(points):
        y = 99 + i * 44
        value = f"{rate:.3%}".replace(".", ",")
        parts.extend([
            f'<text x="24" y="{y+6}">{label}</text>',
            f'<path d="M{x(low)} {y} H{x(high)}" stroke="#4684ac" stroke-width="4"/>',
            f'<circle cx="{x(rate)}" cy="{y}" r="7" fill="#054d79"/>',
            f'<text x="727" y="{y+6}" font-weight="bold">{value}</text>',
            f'<text x="972" y="{y+6}" text-anchor="end">{paid} / {eligible}</text>',
        ])
    parts.append('<text x="24" y="400" fill="#425b70">Просмотры за первые 30 дней. Отрезки показывают 95%-е интервалы Уилсона.</text></g></svg>')
    path.write_text("\n".join(parts), encoding="utf-8")


def analyze_ads(path, users, end, output):
    first_view = {}
    latest_view = datetime.min
    total_views = 0
    for user, timestamp in ad_events(path):
        total_views += 1
        first_view[user] = min(timestamp, first_view.get(user, timestamp))
        latest_view = max(timestamp, latest_view)
    # Два прохода позволяют обработать неотсортированный файл без хранения всех просмотров.
    cutoff = min(end, latest_view)
    first_paid = {"full": {}, "trial": {}}
    for uid, trace in users.items():
        for order in trace:
            if order["status"] == "paid" and order["amount"] > 0:
                times = first_paid["trial" if order["trial"] == "t" else "full"]
                times[uid] = min(order["created_at"], times.get(uid, datetime.max))
    print("Просмотры", total_views, len(first_view), min(first_view.values()), latest_view)
    for outcome, dates in first_paid.items():
        shared = first_view.keys() & dates.keys()
        print(outcome, "пересечение", len(shared), "до первого просмотра",
              sum(dates[uid] < first_view[uid] for uid in shared))
    landmark = {uid: ts + WINDOW for uid, ts in first_view.items() if ts + 2 * WINDOW <= cutoff}
    views = Counter()
    for uid, timestamp in ad_events(path):
        if uid in landmark and timestamp < landmark[uid]:
            views[uid] += 1
    assert views.keys() == landmark.keys()
    stats = defaultdict(Counter)
    for uid, start in landmark.items():
        bucket = max(low for low, _ in BUCKETS if views[uid] >= low)
        stats[bucket]["observed"] += 1
        for outcome, dates in first_paid.items():
            first = dates.get(uid, datetime.max)
            if first >= start:
                stats[bucket][outcome + "_eligible"] += 1
                stats[bucket][outcome] += first < start + WINDOW
    rows = []
    for low, label in BUCKETS:
        count = stats[low]
        row = [label, count["observed"]]
        for outcome in first_paid:
            eligible = count[outcome + "_eligible"]
            value = count[outcome]
            row.extend([eligible, value, percent(value, eligible)])
        rows.append(row)
    write_table(output / "ads.csv",
                ["views", "observed", "full_eligible", "full", "full_pct",
                 "trial_eligible", "trial", "trial_pct"], rows)
    draw_ads(rows, output / "ads.svg")


def main():
    case = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-dir", type=Path, default=case / "data/db")
    parser.add_argument("--out-dir", type=Path, default=case / "results")
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    dump = args.db_dir / "yandex_dump"
    providers = {row[0]: row[1] for row in csv_rows(dump / "payment_providers.csv")}
    providers[""] = "Без провайдера"
    orders, users = load_orders(dump / "orders.csv")
    end = max(order["created_at"] for order in orders.values())
    payment_tables(orders.values(), providers, end, args.out_dir)
    analyze_ads(args.db_dir / "adv_view_history.csv", users, end, args.out_dir)


if __name__ == "__main__":
    main()
