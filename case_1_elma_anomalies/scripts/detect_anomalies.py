"""Поиск нетипичного поведения заявок на закупку (Кейс 1 ELMA).

Скрипт читает журнал событий students.csv, восстанавливает историю каждой заявки
по (ProcessInstanceId, int(EventIndex)), связывает создание и закрытие заданий
по TaskId, рассчитывает рабочую (Пн-Пт, 09:00-18:00) и календарную длительность
и формирует итоговый файл anomalies.csv с проверяемыми объяснениями.

Запуск:
    python scripts/detect_anomalies.py
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import statistics

CUTOFF_TS = datetime.fromisoformat("2026-07-01T00:00:00+03:00")
WORK_START_HOUR = 9
WORK_END_HOUR = 18

EXPECTED_ROLE_BY_ACTIVITY: dict[str, str] = {
    "Проверка заявки": "specialist",
    "Согласование руководителем": "manager",
    "Доработка заявки": "requester",
    "Согласование бюджета": "finance",
    "Проверка договора": "legal",
    "Исполнение заявки": "procurement",
    "Внеплановая проверка": "auditor",
}


@dataclass(frozen=True)
class TaskSpan:
    task_id: str
    activity: str
    created_idx: int
    created_ts: datetime
    completed_idx: int | None
    completed_ts: datetime | None
    user_id: str
    role: str
    result: str
    work_seconds: float
    cal_seconds: float


@dataclass(frozen=True)
class AnomalyRecord:
    process_id: str
    anomaly_type: str
    explanation: str


def calc_working_seconds(start: datetime, end: datetime) -> float:
    """Рабочее время в секундах по календарю Пн-Пт, 09:00-18:00 (без учёта праздников и обеда)."""
    if end <= start:
        return 0.0
    total = 0.0
    day = start.date()
    end_day = end.date()
    tz = start.tzinfo
    while day <= end_day:
        if day.weekday() < 5:
            win_start = datetime(day.year, day.month, day.day, WORK_START_HOUR, 0, 0, tzinfo=tz)
            win_end = datetime(day.year, day.month, day.day, WORK_END_HOUR, 0, 0, tzinfo=tz)
            seg_start = max(start, win_start)
            seg_end = min(end, win_end)
            if seg_end > seg_start:
                total += (seg_end - seg_start).total_seconds()
        day += timedelta(days=1)
    return total


def load_processes(csv_path: Path) -> tuple[dict[str, list[dict]], int]:
    """Загружает CSV и группирует события по ProcessInstanceId с сортировкой по числовому EventIndex."""
    processes: dict[str, list[dict]] = defaultdict(list)
    total_rows = 0
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            total_rows += 1
            row["_eidx"] = int(row["EventIndex"])
            row["_ts"] = datetime.fromisoformat(row["Timestamp"])
            processes[row["ProcessInstanceId"]].append(row)

    for evs in processes.values():
        evs.sort(key=lambda r: r["_eidx"])

    return dict(processes), total_rows


def extract_tasks(events: list[dict], cutoff: datetime) -> list[TaskSpan]:
    """Связывает task_created и task_completed по TaskId в порядке создания."""
    created_map: dict[str, dict] = {}
    completed_map: dict[str, dict] = {}
    order: list[str] = []

    for ev in events:
        tid = ev["TaskId"]
        if not tid:
            continue
        if ev["EventType"] == "task_created":
            created_map[tid] = ev
            order.append(tid)
        elif ev["EventType"] == "task_completed":
            completed_map[tid] = ev

    spans: list[TaskSpan] = []
    for tid in order:
        c_ev = created_map[tid]
        f_ev = completed_map.get(tid)
        if f_ev is not None:
            ws = calc_working_seconds(c_ev["_ts"], f_ev["_ts"])
            cs = (f_ev["_ts"] - c_ev["_ts"]).total_seconds()
            spans.append(
                TaskSpan(
                    task_id=tid,
                    activity=c_ev["ActivityName"],
                    created_idx=c_ev["_eidx"],
                    created_ts=c_ev["_ts"],
                    completed_idx=f_ev["_eidx"],
                    completed_ts=f_ev["_ts"],
                    user_id=f_ev["UserId"],
                    role=f_ev["Role"],
                    result=f_ev["Result"],
                    work_seconds=ws,
                    cal_seconds=cs,
                )
            )
        else:
            ws = calc_working_seconds(c_ev["_ts"], cutoff)
            cs = (cutoff - c_ev["_ts"]).total_seconds()
            spans.append(
                TaskSpan(
                    task_id=tid,
                    activity=c_ev["ActivityName"],
                    created_idx=c_ev["_eidx"],
                    created_ts=c_ev["_ts"],
                    completed_idx=None,
                    completed_ts=None,
                    user_id="",
                    role="",
                    result="",
                    work_seconds=ws,
                    cal_seconds=cs,
                )
            )
    return spans


def compute_baselines(processes: dict[str, list[dict]], cutoff: datetime) -> dict[tuple[str, str], dict[str, float]]:
    """Рассчитывает базовые медианы длительностей этапов по (RequestType, ActivityName)."""
    buckets: dict[tuple[str, str], list[float]] = defaultdict(list)
    for evs in processes.values():
        rt = evs[0]["RequestType"]
        for span in extract_tasks(evs, cutoff):
            if span.completed_ts is not None:
                buckets[(rt, span.activity)].append(span.work_seconds / 3600.0)

    stats: dict[tuple[str, str], dict[str, float]] = {}
    for key, vals in buckets.items():
        vals_sorted = sorted(vals)
        stats[key] = {
            "median_h": statistics.median(vals_sorted),
            "p95_h": vals_sorted[int(0.95 * (len(vals_sorted) - 1))],
        }
    return stats


def detect_anomalies(processes: dict[str, list[dict]], cutoff: datetime) -> list[AnomalyRecord]:
    """Применяет набор проверяемых правил к каждой заявке и возвращает список отклонений."""
    baselines = compute_baselines(processes, cutoff)
    findings: list[AnomalyRecord] = []
    histories = {pid: extract_tasks(events, cutoff) for pid, events in processes.items()}
    returns = Counter(sum(task.result == "return" for task in tasks) for tasks in histories.values())
    audits = Counter(sum(task.activity == "Внеплановая проверка" and task.completed_ts is not None
                         for task in tasks) for tasks in histories.values())
    # Группа сравнения для коротких заданий исключает заявки, целиком прошедшие за секунды.
    minimum_seconds = {}
    for pid, tasks in histories.items():
        durations = [task.work_seconds for task in tasks if task.completed_ts is not None]
        if durations and max(durations) > 30:
            request_type = processes[pid][0]["RequestType"]
            minimum_seconds[request_type] = min(min(durations), minimum_seconds.get(request_type, float("inf")))

    for pid in sorted(processes):
        evs = processes[pid]
        rt = evs[0]["RequestType"]
        initiator = evs[0]["UserId"]
        spans = histories[pid]
        completed_spans = [s for s in spans if s.completed_ts is not None]
        open_spans = [s for s in spans if s.completed_ts is None]

        finished = evs[-1]["EventType"] == "process_completed"
        outcome = evs[-1]["Result"] if finished else "open"
        completed_names = [s.activity for s in completed_spans]

        # 1. Пропуск обязательного этапа «Согласование руководителем» у исполненной заявки
        if outcome == "fulfilled" and "Согласование руководителем" not in completed_names:
            seq_str = " -> ".join(completed_names)
            findings.append(
                AnomalyRecord(
                    process_id=pid,
                    anomaly_type="Пропуск согласования руководителем",
                    explanation=(
                        f"Заявка ({rt}) завершена со статусом fulfilled без этапа "
                        f"«Согласование руководителем» (фактическая последовательность: {seq_str}). "
                        f"По правилам процесса согласование руководителем обязательно перед бюджетом."
                    ),
                )
            )

        # 2. Нарушение порядка этапов: «Исполнение заявки» выполнено до «Согласование бюджета»
        if "Исполнение заявки" in completed_names and "Согласование бюджета" in completed_names:
            exec_pos = completed_names.index("Исполнение заявки")
            budget_pos = completed_names.index("Согласование бюджета")
            if exec_pos < budget_pos:
                exec_span = completed_spans[exec_pos]
                budget_span = completed_spans[budget_pos]
                extra = ""
                if rt == "contract" and "Проверка договора" in completed_names:
                    legal_pos = completed_names.index("Проверка договора")
                    if exec_pos < legal_pos:
                        extra = " и до «Проверка договора»"
                findings.append(
                    AnomalyRecord(
                        process_id=pid,
                        anomaly_type="Нарушение порядка этапов",
                        explanation=(
                            f"Для заявки ({rt}) этап «Исполнение заявки» (EventIndex={exec_span.completed_idx}, "
                            f"{exec_span.completed_ts.isoformat()}) выполнен раньше «Согласование бюджета» "
                            f"(EventIndex={budget_span.completed_idx}, {budget_span.completed_ts.isoformat()}){extra}. "
                            f"По регламенту исполнение допустимо только после согласования бюджета"
                            f"{' и проверки договора' if rt == 'contract' else ''}."
                        ),
                    )
                )

        # 3. Нарушение ролевой модели на этапе (фактическая роль не соответствует этапу)
        for sp in completed_spans:
            exp_role = EXPECTED_ROLE_BY_ACTIVITY.get(sp.activity)
            if exp_role and sp.role != exp_role:
                self_note = (
                    " (UserId совпадает с инициатором заявки)"
                    if sp.user_id == initiator
                    else ""
                )
                findings.append(
                    AnomalyRecord(
                        process_id=pid,
                        anomaly_type="Нарушение ролевой модели",
                        explanation=(
                            f"Этап «{sp.activity}» (EventIndex={sp.completed_idx}, Result={sp.result}) "
                            f"закрыт пользователем с ролью {sp.role} вместо ожидаемой {exp_role}{self_note}. "
                            f"В норме этот этап выполняет только роль {exp_role}."
                        ),
                    )
                )

        # 4. Повторное выполнение этапа «Проверка заявки» подряд без возврата на доработку
        for i in range(1, len(completed_spans)):
            prev_sp = completed_spans[i - 1]
            curr_sp = completed_spans[i]
            if prev_sp.activity == "Проверка заявки" and curr_sp.activity == "Проверка заявки":
                findings.append(
                    AnomalyRecord(
                        process_id=pid,
                        anomaly_type="Повтор этапа без возврата",
                        explanation=(
                            f"Этап «Проверка заявки» выполнен дважды подряд без возврата на доработку: "
                            f"EventIndex={prev_sp.completed_idx} (TaskId={prev_sp.task_id}, Result={prev_sp.result}) и "
                            f"EventIndex={curr_sp.completed_idx} (TaskId={curr_sp.task_id}, Result={curr_sp.result}). "
                            f"По правилам процесса повторная проверка допустима только после return и «Доработка заявки»."
                        ),
                    )
                )

        # 5. Многократные возвраты на доработку
        returns_count = sum(1 for sp in completed_spans if sp.result == "return")
        if returns_count >= 5:
            total_wh = calc_working_seconds(evs[0]["_ts"], evs[-1]["_ts"]) / 3600.0
            findings.append(
                AnomalyRecord(
                    process_id=pid,
                    anomaly_type="Чрезмерное число возвратов",
                    explanation=(
                        f"Заявка ({rt}) возвращалась на доработку {returns_count} раз "
                        f"(общая рабочая длительность {total_wh:.2f} ч). В журнале "
                        f"без возвратов — {returns[0]}, с одним — {returns[1]}, с 2–4 — {sum(returns[i] for i in range(2, 5))}."
                    ),
                )
            )

        # 6. Необычно короткая длительность всех закрытых заданий (каждое <= 30 с)
        if completed_spans and all(sp.work_seconds <= 30.0 for sp in completed_spans):
            comparison = ""
            if rt in minimum_seconds:
                comparison = (
                    f" В остальных заявках типа {rt}, где хотя бы одно задание длилось более 30 с, "
                    f"минимум среди закрытых заданий — {minimum_seconds[rt]:.0f} рабочих секунд."
                )
            per_task = ", ".join(f"{sp.activity}: {int(round(sp.work_seconds))} с" for sp in completed_spans)
            total_task_s = int(round(sum(sp.work_seconds for sp in completed_spans)))
            findings.append(
                AnomalyRecord(
                    process_id=pid,
                    anomaly_type="Мгновенное прохождение этапов",
                    explanation=(
                        f"Все закрытые задания ({len(completed_spans)} шт.) заявки ({rt}) длились не более 30 раб. с каждое "
                        f"(суммарно {total_task_s} с, {per_task}).{comparison}"
                    ),
                )
            )

        # 7. Аномальная задержка на этапе «Проверка заявки» (>= 5 раб. ч)
        for sp in completed_spans:
            if sp.activity == "Проверка заявки":
                wh = sp.work_seconds / 3600.0
                ch = sp.cal_seconds / 3600.0
                med_h = baselines[(rt, "Проверка заявки")]["median_h"]
                if wh >= 5.0:
                    ratio = wh / med_h if med_h > 0 else 0.0
                    findings.append(
                        AnomalyRecord(
                            process_id=pid,
                            anomaly_type="Аномальная задержка проверки заявки",
                            explanation=(
                                f"Этап «Проверка заявки» (EventIndex={sp.created_idx}->{sp.completed_idx}) "
                                f"длился {wh:.2f} раб. ч ({ch:.1f} кал. ч). Медиана по всем закрытым заданиям "
                                f"этого этапа для {rt}: {med_h:.2f} раб. ч (разница в {ratio:.0f} раз)."
                            ),
                        )
                    )

        # 8. Длительное зависание незавершённой заявки (открыта > 100 раб. ч к дате среза)
        if not finished and open_spans:
            sp = open_spans[-1]
            open_wh = sp.work_seconds / 3600.0
            open_cd = sp.cal_seconds / 86400.0
            if open_wh > 100.0:
                med_h = baselines[(rt, sp.activity)]["median_h"]
                findings.append(
                    AnomalyRecord(
                        process_id=pid,
                        anomaly_type="Длительное зависание заявки",
                        explanation=(
                            f"Заявка ({rt}) не завершена и остаётся открытой на этапе «{sp.activity}» "
                            f"с {sp.created_ts.isoformat()} — к срезу {cutoff.isoformat()} прошло "
                            f"{open_wh:.1f} раб. ч ({open_cd:.1f} кал. дн.). Медиана по всем закрытым "
                            f"заданиям этого этапа для {rt}: {med_h:.2f} раб. ч."
                        ),
                    )
                )

        # 9. Двойная внеплановая проверка в рамках одной заявки (после руководителя и после бюджета)
        unplanned_spans = [sp for sp in completed_spans if sp.activity == "Внеплановая проверка"]
        if len(unplanned_spans) >= 2:
            ev_desc = ", ".join(
                f"EventIndex={sp.created_idx}->{sp.completed_idx} (TaskId={sp.task_id}, Role={sp.role})"
                for sp in unplanned_spans
            )
            seq_str = " -> ".join(completed_names)
            findings.append(
                AnomalyRecord(
                    process_id=pid,
                    anomaly_type="Двойная внеплановая проверка",
                    explanation=(
                        f"В заявке ({rt}) выполнены {len(unplanned_spans)} внеплановые проверки: {ev_desc}. "
                        f"Последовательность: {seq_str}. Без внеплановых проверок — {audits[0]} заявок, "
                        f"с одной — {audits[1]}. Причину повторного аудита следует уточнить у ответственного за контроль."
                    ),
                )
            )

    # Удаляем возможные полные дубликаты, сохраняя детерминированный порядок
    unique_findings = list(dict.fromkeys(findings))
    unique_findings.sort(key=lambda r: (r.anomaly_type, r.process_id))
    return unique_findings


def write_anomalies_csv(records: list[AnomalyRecord], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, delimiter=",", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(["ProcessInstanceId", "AnomalyType", "Explanation"])
        for rec in records:
            writer.writerow([rec.process_id, rec.anomaly_type, rec.explanation])


def verify_output(output_path: Path, valid_pids: set[str]) -> None:
    with output_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh, strict=True)
        header = next(reader)
        assert header == ["ProcessInstanceId", "AnomalyType", "Explanation"], f"Неверный заголовок: {header}"
        seen: set[tuple[str, str, str]] = set()
        rows = list(reader)
        for row in rows:
            assert len(row) == 3, f"Неверное число колонок: {row}"
            pid, atype, expl = row
            assert pid in valid_pids, f"Неизвестный ProcessInstanceId: {pid}"
            assert atype.strip() and expl.strip(), f"Пустые поля в строке: {row}"
            key = (pid, atype, expl)
            assert key not in seen, f"Найден дубликат строки: {key}"
            seen.add(key)


def main() -> None:
    script_dir = Path(__file__).resolve().parent
    default_input = script_dir.parent / "data" / "students.csv"
    default_output = script_dir.parent / "results" / "anomalies.csv"

    parser = argparse.ArgumentParser(description="Поиск отклонений в журнале заявок на закупку (Кейс 1 ELMA).")
    parser.add_argument("--input", type=Path, default=default_input, help="Путь к исходному students.csv")
    parser.add_argument("--output", type=Path, default=default_output, help="Путь для сохранения anomalies.csv")
    parser.add_argument("--as-of-cutoff", action="store_true", help="Исключить события после даты среза")
    args = parser.parse_args()

    processes, total_rows = load_processes(args.input)
    if args.as_of_cutoff:
        processes = {
            pid: [ev for ev in events if ev["_ts"] <= CUTOFF_TS]
            for pid, events in processes.items() if any(ev["_ts"] <= CUTOFF_TS for ev in events)
        }
        total_rows = sum(map(len, processes.values()))
    records = detect_anomalies(processes, CUTOFF_TS)
    write_anomalies_csv(records, args.output)
    verify_output(args.output, set(processes.keys()))

    by_type = Counter(r.anomaly_type for r in records)
    unique_pids = len({r.process_id for r in records})

    print(f"Прочитано событий: {total_rows}, заявок: {len(processes)}")
    print(f"Сохранено строк в {args.output}: {len(records)} (уникальных заявок: {unique_pids})")
    for atype, cnt in sorted(by_type.items()):
        print(f"  - {atype}: {cnt}")
    print("Самопроверка anomalies.csv пройдена успешно.")


if __name__ == "__main__":
    main()
