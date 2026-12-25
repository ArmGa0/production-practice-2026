"""Проверка гипотезы о триале и первой полной оплате (кейс 3 «Синаптик»).

Запуск из папки кейса: python scripts/analyze_trial_funnel.py --data-dir data/db/yandex_dump
Входные CSV остаются в data/db/yandex_dump. Скрипт сохраняет JSON и SVG.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import median
from xml.etree import ElementTree

TRIAL_WINDOW = timedelta(days=7)
REPEAT_WINDOW = timedelta(days=35)
FAILED_WINDOW = (timedelta(hours=71), timedelta(hours=74))
NEAR_72H = (timedelta(hours=71.5), timedelta(hours=73))
SENIOR_TIERS = {"Silver", "Gold", "Diamond"}
LONG_PERIODS = {"6 месяцев", "1 год", "2 года"}


def csv_rows(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        yield from csv.reader(handle, delimiter=";", strict=True)


def load_lookup(path: Path) -> dict[str, str]:
    return {row[0]: row[1] for row in csv_rows(path)}


def load_orders(path: Path) -> tuple[dict[str, dict], dict[str, list[dict]]]:
    by_id: dict[str, dict] = {}
    by_user: dict[str, list[dict]] = defaultdict(list)
    for row in csv_rows(path):
        oid, uid, pid, amount, status, created, _, pre_payment, trial, period, provider = row
        if oid in by_id:
            raise ValueError("Повтор id заказа")
        order = {
            "id": oid, "user_id": uid, "product_id": pid, "amount": Decimal(amount),
            "status": status, "created_at": datetime.fromisoformat(created),
            "trial": trial, "period_id": period, "provider_id": provider, "pre_payment": pre_payment,
        }
        by_id[oid] = order
        by_user[uid].append(order)
    return by_id, dict(by_user)


def check_subscribe_join(path: Path, orders: dict[str, dict]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    by_order: Counter[str] = Counter()
    users = set()
    for row in csv_rows(path):
        counts["rows"] += 1
        users.add(row[1])
        order = orders.get(row[5])
        if order is None:
            counts["unlinked"] += 1
            continue
        by_order[row[5]] += 1
        counts["linked"] += 1
        counts["non_paid"] += order["status"] != "paid"
        counts["user_mismatch"] += row[1] != order["user_id"]
        counts["product_mismatch"] += row[2] != order["product_id"]
    counts["users"] = len(users)
    counts["orders_with_multiple_subs"] = sum(n > 1 for n in by_order.values())
    counts["paid_orders_without_sub"] = sum(
        order["status"] == "paid" and oid not in by_order for oid, order in orders.items()
    )
    return dict(counts)


def compute_metrics(
    orders: dict[str, dict],
    users: dict[str, list[dict]],
    products: dict[str, str],
    periods: dict[str, str],
) -> dict:
    timestamps = [order["created_at"] for order in orders.values()]
    end = max(timestamps)
    monthly: dict[str, Counter[str]] = defaultdict(Counter)
    groups: Counter[str] = Counter()
    trial: Counter[str] = Counter()
    plans: dict[str, Counter[str]] = defaultdict(Counter)
    times_after_trial = []

    for user_orders in users.values():
        trace = sorted(user_orders, key=lambda order: (order["created_at"], order["id"]))
        paid = [o for o in trace if o["status"] == "paid" and o["amount"] > 0]
        trial_dates = [o["created_at"] for o in paid if o["trial"] == "t"]
        full_orders = [o for o in paid if o["trial"] == "f"]
        t0 = trial_dates[0] if trial_dates else None
        first_full = full_orders[0] if full_orders else None
        f0 = first_full["created_at"] if first_full else None

        if t0 is not None:
            trial["paid_trial_users"] += 1
            if end - t0 >= TRIAL_WINDOW:
                if f0 is not None and f0 < t0:
                    trial["already_paid"] += 1
                else:
                    trial["eligible"] += 1
                    if f0 is not None and f0 - t0 <= TRIAL_WINDOW:
                        trial["converted"] += 1
                    else:
                        trial["not_converted"] += 1
                        trial["failed_in_window"] += any(
                            o["trial"] == "f" and o["status"] == "failed"
                            and FAILED_WINDOW[0] <= o["created_at"] - t0 <= FAILED_WINDOW[1]
                            for o in trace
                        )

        if first_full is None:
            continue
        if t0 is None:
            group = "direct"
        elif f0 >= t0:
            group = "after"
            times_after_trial.append(f0 - t0)
        else:
            group = "before"
        groups[group] += 1
        monthly[f0.strftime("%Y-%m")][group] += 1

        if group == "before":
            continue
        plan = plans[group]
        product = products.get(first_full["product_id"], "")
        period = periods.get(first_full["period_id"], "")
        plan["lite"] += product == "Lite"
        plan["senior"] += product in SENIOR_TIERS
        plan["long"] += period in LONG_PERIODS
        plan["month"] += period == "1 месяц"
        plan["unknown_period"] += not period

        if end - f0 >= REPEAT_WINDOW:
            plan["repeat_eligible"] += 1
            plan["repeated"] += any(
                f0 < o["created_at"] <= f0 + REPEAT_WINDOW
                for o in full_orders[1:]
            )
        if group == "direct":
            plan["trial_attempt_before_full"] += any(
                o["trial"] == "t" and o["created_at"] < f0 for o in trace
            )

    return {
        "start": min(timestamps).isoformat(sep=" "),
        "end": end.isoformat(sep=" "),
        "trial_cutoff": (end - TRIAL_WINDOW).isoformat(sep=" "),
        "repeat_cutoff": (end - REPEAT_WINDOW).isoformat(sep=" "),
        "orders": len(orders),
        "users": len(users),
        "zero_full_orders": sum(
            o["trial"] == "f" and o["status"] == "paid" and o["amount"] == 0
            for o in orders.values()
        ),
        "groups": groups,
        "monthly": monthly,
        "trial": trial,
        "plans": plans,
        "time_after_trial_median_h": median(times_after_trial).total_seconds() / 3600,
        "time_after_trial_near_72h": sum(NEAR_72H[0] <= dt <= NEAR_72H[1] for dt in times_after_trial),
    }


def pct(a: int, b: int) -> float:
    return 100 * a / b if b else 0.0


def count(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def verify_metrics(metrics: dict) -> None:
    groups = metrics["groups"]
    monthly = metrics["monthly"]
    trial = metrics["trial"]
    for group, n in groups.items():
        assert n == sum(month[group] for month in monthly.values())
    assert trial["eligible"] == trial["converted"] + trial["not_converted"]
    assert trial["failed_in_window"] <= trial["not_converted"]
    for group, values in metrics["plans"].items():
        assert values["repeated"] <= values["repeat_eligible"] <= groups[group]
        assert values["long"] + values["month"] + values["unknown_period"] == groups[group]


def write_chart_svg(metrics: dict, out_path: Path) -> None:
    groups = metrics["groups"]
    monthly = metrics["monthly"]
    months = sorted(monthly)
    total = sum(groups.values())
    colors = {"after": "#2563eb", "direct": "#a64b00", "before": "#64748b"}
    group_labels = {
        "after": "Сначала триал",
        "direct": "Без оплаченного триала",
        "before": "Сначала полная оплата",
    }

    left, top, width, height = 68, 128, 618, 286
    maximum = max(sum(c.values()) for c in monthly.values())
    scale = ((maximum + 999) // 1000) * 1000
    step = width / len(months)
    bar_w = step * 0.64

    grid = []
    for tick in range(0, scale + 1, 1000):
        y = top + height - height * tick / scale
        grid.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + width}" y2="{y:.1f}" stroke="#e2e8f0"/>')
        grid.append(f'<text x="{left - 7}" y="{y + 3:.1f}" class="axis">{count(tick)}</text>')

    bars = []
    for i, month in enumerate(months):
        counts = monthly[month]
        x = left + i * step + (step - bar_w) / 2
        y = top + height
        for group, color in colors.items():
            h = height * counts[group] / scale
            y -= h
            bars.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{h:.1f}" fill="{color}"/>')
        cx = x + bar_w / 2
        bars.append(f'<text x="{cx:.1f}" y="433" class="axis" transform="rotate(-35 {cx:.1f},433)">{month[2:]}</text>')
        if sum(counts.values()) >= 1000:
            bars.append(f'<text x="{cx:.1f}" y="{y - 5:.1f}" class="percent">{pct(counts["direct"], sum(counts.values())):.0f}%</text>')

    legend = []
    for group, x in zip(colors, [44, 230, 472]):
        legend.append(f'<rect x="{x}" y="458" width="12" height="12" fill="{colors[group]}"/>')
        legend.append(f'<text x="{x + 19}" y="469" class="sub">{group_labels[group]} — {count(groups[group])}</text>')

    trial = metrics["trial"]
    trial_n = trial["eligible"]
    converted = trial["converted"]
    failed = trial["failed_in_window"]
    other = trial["not_converted"] - failed
    trial_rows = [
        (converted, "#15803d", "Положительная оплата за 7 дней"),
        (failed, "#b91c1c", "Без оплаты за 7 дней, есть failed через 71–74 ч"),
        (other, "#64748b", "Остальные без оплаты за 7 дней"),
    ]
    trial_bar = []
    start_x = 746.0
    for i, (n, color, label) in enumerate(trial_rows):
        w = 468 * n / trial_n
        trial_bar.append(f'<rect x="{start_x:.1f}" y="122" width="{w:.1f}" height="38" fill="{color}"/>')
        trial_bar.append(f'<text x="{start_x + w / 2:.1f}" y="146" class="onbar">{pct(n, trial_n):.1f}%</text>')
        y = 181 + 21 * i
        trial_bar.append(f'<rect x="746" y="{y - 9}" width="12" height="12" fill="{color}"/>')
        trial_bar.append(f'<text x="766" y="{y + 1}" class="sub">{label} — {count(n)}</text>')
        start_x += w

    def comparison(metric: str, eligible: str | None, y: int) -> str:
        items = []
        for i, group in enumerate(("after", "direct")):
            plan = metrics["plans"][group]
            n, den = plan[metric], plan[eligible] if eligible else groups[group]
            width = 3.4 * pct(n, den)
            row_y = y + 24 * i
            items.append(f'<rect x="746" y="{row_y}" width="{width:.1f}" height="16" fill="{colors[group]}" rx="3"/>')
            items.append(f'<text x="{755 + width:.1f}" y="{row_y + 12}" class="sub">{group_labels[group]}: {pct(n, den):.2f}%</text>')
        return "".join(items)

    svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1260" height="525" viewBox="0 0 1260 525">
  <style>
    .title {{font:700 19px 'Segoe UI',Arial,sans-serif;fill:#0f172a}}
    .heading {{font:700 15px 'Segoe UI',Arial,sans-serif;fill:#0f172a}}
    .sub {{font:12px 'Segoe UI',Arial,sans-serif;fill:#334155}}
    .axis {{font:10px 'Segoe UI',Arial,sans-serif;fill:#475569;text-anchor:end}}
    .percent {{font:700 10px 'Segoe UI',Arial,sans-serif;fill:#92400e;text-anchor:middle}}
    .onbar {{font:700 12px 'Segoe UI',Arial,sans-serif;fill:white;text-anchor:middle}}
  </style>
  <rect width="1260" height="525" fill="#f8fafc"/>
  <text class="title" x="28" y="34">Триал и полные оплаты по данным сервиса</text>
  <rect x="24" y="54" width="684" height="451" rx="10" fill="white" stroke="#e2e8f0"/>
  <text class="heading" x="44" y="80">1. Пользователи по месяцу первой полной оплаты</text>
  <text class="sub" x="44" y="101">{count(total)} всего. Процент — доля без оплаченного триала среди всех групп месяца.</text>
  {''.join(grid)}
  {''.join(bars)}
  {''.join(legend)}
  <text class="sub" x="44" y="491">Период создания заказов с {datetime.fromisoformat(metrics["start"]):%d.%m.%Y} по {datetime.fromisoformat(metrics["end"]):%d.%m.%Y}.</text>
  <rect x="724" y="54" width="512" height="451" rx="10" fill="white" stroke="#e2e8f0"/>
  <text class="heading" x="746" y="80">2. Исход первых 7 дней триала</text>
  <text class="sub" x="746" y="101">Без предыдущей полной оплаты, с окном 7 дней — {count(trial_n)}.</text>
  {''.join(trial_bar)}
  <text class="sub" x="746" y="253">Статус failed в этом окне не устанавливает причину.</text>
  <text class="heading" x="746" y="289">3. Повтор за 35 дней по всем тарифам</text>
  {comparison("repeated", "repeat_eligible", 302)}
  <text class="heading" x="746" y="388">4. Старший тариф при первой полной оплате</text>
  {comparison("senior", None, 401)}
  <text class="sub" x="746" y="474">Старшие тарифы — Silver, Gold и Diamond.</text>
</svg>
"""
    ElementTree.fromstring(svg)
    out_path.write_text(svg, encoding="utf-8")


def main() -> None:
    script_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Анализ триала и оплаты сервиса подписок")
    parser.add_argument("--data-dir", type=Path, default=script_dir.parent / "data" / "db" / "yandex_dump")
    parser.add_argument("--out-dir", type=Path, default=script_dir.parent / "results")
    args = parser.parse_args()
    products = load_lookup(args.data_dir / "product.csv")
    periods = load_lookup(args.data_dir / "product_periods.csv")
    orders, users = load_orders(args.data_dir / "orders.csv")
    metrics = compute_metrics(orders, users, products, periods)
    metrics["join"] = check_subscribe_join(args.data_dir / "subscribe.csv", orders)
    verify_metrics(metrics)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    write_chart_svg(metrics, args.out_dir / "trial_funnel_chart.svg")
    (args.out_dir / "trial_metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
