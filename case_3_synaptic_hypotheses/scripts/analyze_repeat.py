"""Повторные покупки и исходы после неуспешного заказа вне триала."""

import argparse
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

from analyze_hypotheses_2_3 import percent, write_table
from analyze_trial_funnel import load_lookup, load_orders, REPEAT_WINDOW

RECOVERY_WINDOW = timedelta(days=7)


def track_repeat(trace, end, products, periods, stats):
    full = [o for o in trace if o["trial"] == "f" and o["status"] == "paid"]
    if not full:
        return
    first = full[0]
    start = first["created_at"]
    if start + REPEAT_WINDOW > end:
        return
    if products[first["product_id"]] != "Lite" or periods[first["period_id"]] != "1 месяц":
        return
    prior_trial = any(o["trial"] == "t" and o["status"] == "paid"
                      and o["created_at"] < start for o in trace)
    group = "prior_trial" if prior_trial else "no_prior_trial"
    later = [o["created_at"] - start for o in full if o["created_at"] > start]
    for month in ("all", start.strftime("%Y-%m")):
        values = stats[month, group]
        values["users"] += 1
        values["repeat"] += any(delta <= REPEAT_WINDOW for delta in later)
        values["near_month"] += any(timedelta(days=25) <= delta <= REPEAT_WINDOW for delta in later)


def track_recovery(trace, end, stats):
    full = [o for o in trace if o["trial"] == "f"]
    failure = next((o for o in full if o["status"] == "failed"), None)
    if failure is None:
        return
    start = failure["created_at"]
    if start + RECOVERY_WINDOW > end:
        return
    if any(o["status"] == "paid" and o["created_at"] <= start for o in full):
        return
    later = [o for o in full if start < o["created_at"] <= start + RECOVERY_WINDOW]
    success = next((o for o in later if o["status"] == "paid"), None)
    for month in ("all", start.strftime("%Y-%m")):
        values = stats[month]
        values["users"] += 1
        values["next_order"] += bool(later)
        if success:
            values["paid_7d"] += 1
            values["paid_24h"] += success["created_at"] - start <= timedelta(days=1)


def main():
    case = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=case / "data/db/yandex_dump")
    parser.add_argument("--out-dir", type=Path, default=case / "results")
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    orders, users = load_orders(args.data_dir / "orders.csv")
    products = load_lookup(args.data_dir / "product.csv")
    periods = load_lookup(args.data_dir / "product_periods.csv")
    end = max(o["created_at"] for o in orders.values())
    repeat = defaultdict(Counter)
    recovery = defaultdict(Counter)
    for history in users.values():
        trace = sorted((o for o in history if o["amount"] > 0),
                       key=lambda o: (o["created_at"], o["id"]))
        track_repeat(trace, end, products, periods, repeat)
        track_recovery(trace, end, recovery)

    rows = []
    for (month, group), values in sorted(repeat.items()):
        total = values["users"]
        assert values["near_month"] <= values["repeat"] <= total
        rows.append([month, group, total, values["repeat"], percent(values["repeat"], total),
                     values["near_month"], percent(values["near_month"], total)])
    write_table(args.out_dir / "repeat.csv",
                ["month", "group", "users", "repeat_35d", "repeat_pct", "paid_25_35d", "near_pct"], rows)
    rows = []
    for month, values in sorted(recovery.items()):
        total, later = values["users"], values["next_order"]
        day, week = values["paid_24h"], values["paid_7d"]
        assert day <= week <= later <= total
        rows.append([month, total, later, day, week, percent(week, total), percent(day, week)])
    write_table(args.out_dir / "recovery.csv",
                ["month", "users", "next_order", "paid_24h", "paid_7d",
                 "paid_7d_pct", "first_day_share_pct"], rows)


if __name__ == "__main__":
    main()
