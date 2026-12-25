"""Восстановление схемы процесса по журналу событий (Кейс 2 ELMA).

Скрипт читает исходный журнал students.csv, восстанавливает трассы заявок
по (ProcessInstanceId, int(EventIndex)), строит:
  1) variants.csv — полную таблицу вариантов маршрутов;
  2) student_transitions.csv — таблицу уникальных непосредственных переходов;
  3) process_schema.svg — наглядную схему процесса с легендой и частотами.

Запуск:
    python scripts/discover_process.py
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET


def load_traces(csv_path: Path) -> tuple[dict[str, list[dict]], int, set[str]]:
    """Загружает CSV и сортирует события внутри каждой заявки по числовому EventIndex."""
    traces: dict[str, list[dict]] = defaultdict(list)
    activities: set[str] = set()
    total_rows = 0

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            total_rows += 1
            row["_eidx"] = int(row["EventIndex"])
            traces[row["ProcessInstanceId"]].append(row)
            activities.add(row["ActivityName"])

    for evs in traces.values():
        evs.sort(key=lambda r: r["_eidx"])

    return dict(traces), total_rows, activities


def build_variants(traces: dict[str, list[dict]]) -> list[tuple[str, str, int, float, str]]:
    """Строит полную таблицу вариантов (Variant, Route, NumberOfCases, Share, SamplePid)."""
    route_counts: Counter[str] = Counter()
    sample_pid: dict[str, str] = {}

    for pid in sorted(traces):
        route = " > ".join(ev["ActivityName"] for ev in traces[pid])
        route_counts[route] += 1
        sample_pid.setdefault(route, pid)

    total_cases = len(traces)
    rows: list[tuple[str, str, int, float, str]] = []
    for idx, (route, cnt) in enumerate(
        sorted(route_counts.items(), key=lambda x: (-x[1], x[0])), start=1
    ):
        share = cnt / total_cases
        rows.append((f"V{idx}", route, cnt, share, sample_pid[route]))
    return rows


def build_transitions(traces: dict[str, list[dict]]) -> Counter[tuple[str, str]]:
    """Подсчитывает частоты непосредственно следующих пар активностей."""
    pairs: Counter[tuple[str, str]] = Counter()
    for evs in traces.values():
        for i in range(len(evs) - 1):
            pairs[(evs[i]["ActivityName"], evs[i + 1]["ActivityName"])] += 1
    return pairs


def write_variants_csv(
    variants: list[tuple[str, str, int, float, str]], out_path: Path
) -> None:
    with out_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, delimiter=",", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(["Variant", "Route", "NumberOfCases", "Share"])
        for var_id, route, cnt, share, _ in variants:
            writer.writerow([var_id, route, cnt, f"{share:.4f}"])


def write_transitions_csv(
    transitions: Counter[tuple[str, str]], out_path: Path
) -> None:
    with out_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, delimiter=",", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(["SourceActivity", "TargetActivity"])
        for (src, dst), _ in sorted(transitions.items(), key=lambda x: (-x[1], x[0])):
            writer.writerow([src, dst])


def write_process_svg(
    transitions: Counter[tuple[str, str]],
    traces: dict[str, list[dict]],
    variant_count: int,
    out_path: Path,
) -> None:
    """Генерирует читаемую SVG-схему восстановленного процесса с легендой."""
    case_counts = Counter()
    executions = Counter()
    budgets = defaultdict(list)
    loops = []
    for events in traces.values():
        actions = [event["ActivityName"] for event in events]
        case_counts.update(set(actions))
        executions.update(actions)
        if "Доработка заявки" in actions:
            loops.append(actions.count("Доработка заявки"))
        for event, following in zip(events, events[1:]):
            if event["ActivityName"] == "Проверка бюджета":
                budgets[following["ActivityName"]].append(Decimal(event["Amount"]))

    def label(action):
        cases = case_counts[action]
        if executions[action] != cases:
            return f"{cases} ({executions[action]})"
        return str(cases)

    def money(value):
        return f"{value:,.2f}".replace(",", " ").replace(".", ",")

    direct = budgets["Исполнение закупки"]
    approval = budgets["Дополнительное согласование"]
    direct_limit = money(max(direct)) if direct else "нет данных"
    approval_limit = money(min(approval)) if approval else "нет данных"
    loop_range = "0"
    if loops:
        loop_range = str(min(loops)) if min(loops) == max(loops) else f"{min(loops)}–{max(loops)}"
    total = len(traces)
    events_count = sum(executions.values())
    c_reg_chk = transitions[("Регистрация заявки", "Первичная проверка")]
    c_chk_mgr = transitions[("Первичная проверка", "Согласование руководителем")]
    c_chk_rej = transitions[("Первичная проверка", "Заявка отклонена")]
    c_mgr_bud = transitions[("Согласование руководителем", "Проверка бюджета")]
    c_mgr_rew = transitions[("Согласование руководителем", "Доработка заявки")]
    c_rew_chk = transitions[("Доработка заявки", "Первичная проверка")]
    c_mgr_rej = transitions[("Согласование руководителем", "Заявка отклонена")]
    c_mgr_can = transitions[("Согласование руководителем", "Заявка отменена")]
    c_bud_exe = transitions[("Проверка бюджета", "Исполнение закупки")]
    c_bud_dir = transitions[("Проверка бюджета", "Дополнительное согласование")]
    c_dir_exe = transitions[("Дополнительное согласование", "Исполнение закупки")]
    c_exe_ful = transitions[("Исполнение закупки", "Заявка выполнена")]

    svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1320 680" width="1320" height="680">
  <defs>
    <style>
      .bg {{ fill: #f8fafc; }}
      .title {{ font: 700 20px 'Segoe UI', Arial, sans-serif; fill: #0f172a; }}
      .subtitle {{ font: 400 13px 'Segoe UI', Arial, sans-serif; fill: #475569; }}
      .node-title {{ font: 600 13px 'Segoe UI', Arial, sans-serif; fill: #0f172a; text-anchor: middle; }}
      .node-sub {{ font: 400 11px 'Segoe UI', Arial, sans-serif; fill: #475569; text-anchor: middle; }}
      .edge-lbl {{ font: 600 11px 'Segoe UI', Arial, sans-serif; fill: #1e293b; text-anchor: middle; }}
      .edge-sub {{ font: 400 10px 'Segoe UI', Arial, sans-serif; fill: #475569; text-anchor: middle; }}
      .leg-title {{ font: 700 12px 'Segoe UI', Arial, sans-serif; fill: #0f172a; }}
      .leg-text {{ font: 400 11px 'Segoe UI', Arial, sans-serif; fill: #334155; }}
      .start-box {{ fill: #ecfdf5; stroke: #059669; stroke-width: 2.2; rx: 24; }}
      .end-ok {{ fill: #ecfdf5; stroke: #059669; stroke-width: 2.5; rx: 24; }}
      .end-rej {{ fill: #fef2f2; stroke: #dc2626; stroke-width: 2.2; rx: 24; }}
      .end-can {{ fill: #fff7ed; stroke: #ea580c; stroke-width: 2.2; rx: 24; }}
      .task-main {{ fill: #eff6ff; stroke: #2563eb; stroke-width: 2; rx: 10; }}
      .task-opt {{ fill: #f5f3ff; stroke: #7c3aed; stroke-width: 2; stroke-dasharray: 6 3; rx: 10; }}
      .task-loop {{ fill: #fefce8; stroke: #ca8a04; stroke-width: 2; stroke-dasharray: 6 3; rx: 10; }}
      .gw {{ fill: #ffffff; stroke: #334155; stroke-width: 2; }}
      .edge-main {{ stroke: #1d4ed8; stroke-width: 2.2; fill: none; }}
      .edge-opt {{ stroke: #7c3aed; stroke-width: 2; fill: none; }}
      .edge-loop {{ stroke: #ca8a04; stroke-width: 2; stroke-dasharray: 6 3; fill: none; }}
      .edge-stop {{ stroke: #dc2626; stroke-width: 1.8; fill: none; }}
      .edge-can {{ stroke: #ea580c; stroke-width: 1.8; fill: none; }}
    </style>
    <marker id="arr-blue" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#1d4ed8"/>
    </marker>
    <marker id="arr-purple" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#7c3aed"/>
    </marker>
    <marker id="arr-amber" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#ca8a04"/>
    </marker>
    <marker id="arr-red" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#dc2626"/>
    </marker>
    <marker id="arr-orange" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#ea580c"/>
    </marker>
  </defs>

  <rect class="bg" x="0" y="0" width="1320" height="680"/>
  <text class="title" x="30" y="38">Восстановленная схема процесса закупок (Кейс 2 ELMA)</text>
  <text class="subtitle" x="30" y="60">Заявок — {total}, событий — {events_count}, маршрутов — {variant_count}, видов переходов — {len(transitions)}</text>

  <!-- START -->
  <rect class="start-box" x="28" y="245" width="150" height="58"/>
  <text class="node-title" x="103" y="270">Регистрация заявки</text>
  <text class="node-sub" x="103" y="288">system • {label("Регистрация заявки")}</text>

  <!-- Первичная проверка -->
  <rect class="task-main" x="228" y="242" width="164" height="64"/>
  <text class="node-title" x="310" y="269">Первичная проверка</text>
  <text class="node-sub" x="310" y="288">specialist • {label("Первичная проверка")}</text>

  <!-- XOR 1 -->
  <polygon class="gw" points="432,250 456,274 432,298 408,274"/>
  <text class="node-title" x="432" y="279">×</text>

  <!-- Согласование руководителем -->
  <rect class="task-main" x="506" y="242" width="184" height="64"/>
  <text class="node-title" x="598" y="258">Согласование<tspan x="598" dy="15">руководителем</tspan></text>
  <text class="node-sub" x="598" y="294">manager • {label("Согласование руководителем")}</text>

  <!-- XOR 2 -->
  <polygon class="gw" points="732,250 756,274 732,298 708,274"/>
  <text class="node-title" x="732" y="279">×</text>

  <!-- Доработка заявки (Loop) -->
  <rect class="task-loop" x="425" y="102" width="176" height="60"/>
  <text class="node-title" x="513" y="128">Доработка заявки</text>
  <text class="node-sub" x="513" y="146">requester • {label("Доработка заявки")}</text>

  <!-- Проверка бюджета -->
  <rect class="task-main" x="806" y="242" width="156" height="64"/>
  <text class="node-title" x="884" y="269">Проверка бюджета</text>
  <text class="node-sub" x="884" y="288">finance • {label("Проверка бюджета")}</text>

  <!-- XOR 3 -->
  <polygon class="gw" points="1002,250 1026,274 1002,298 978,274"/>
  <text class="node-title" x="1002" y="279">×</text>

  <!-- Дополнительное согласование (Optional) -->
  <rect class="task-opt" x="960" y="102" width="210" height="60"/>
  <text class="node-title" x="1065" y="118">Дополнительное<tspan x="1065" dy="15">согласование</tspan></text>
  <text class="node-sub" x="1065" y="151">director • {label("Дополнительное согласование")}</text>

  <!-- Исполнение закупки -->
  <rect class="task-main" x="1096" y="242" width="166" height="64"/>
  <text class="node-title" x="1179" y="269">Исполнение закупки</text>
  <text class="node-sub" x="1179" y="288">procurement • {label("Исполнение закупки")}</text>

  <!-- END: Выполнена -->
  <rect class="end-ok" x="1096" y="388" width="166" height="58"/>
  <text class="node-title" x="1179" y="413">Заявка выполнена</text>
  <text class="node-sub" x="1179" y="431">fulfilled • {label("Заявка выполнена")}</text>

  <!-- END: Отклонена -->
  <rect class="end-rej" x="456" y="422" width="170" height="58"/>
  <text class="node-title" x="541" y="447">Заявка отклонена</text>
  <text class="node-sub" x="541" y="465">rejected • {label("Заявка отклонена")}</text>

  <!-- END: Отменена -->
  <rect class="end-can" x="676" y="422" width="170" height="58"/>
  <text class="node-title" x="761" y="447">Заявка отменена</text>
  <text class="node-sub" x="761" y="465">cancelled • {label("Заявка отменена")}</text>

  <!-- EDGES -->
  <!-- Регистрация -> Первичная проверка -->
  <line class="edge-main" x1="178" y1="274" x2="225" y2="274" marker-end="url(#arr-blue)"/>
  <text class="edge-lbl" x="202" y="264">{c_reg_chk}</text>

  <!-- Первичная проверка -> XOR 1 -->
  <line class="edge-main" x1="392" y1="274" x2="407" y2="274"/>

  <!-- XOR 1 -> Согласование руководителем -->
  <line class="edge-main" x1="456" y1="274" x2="503" y2="274" marker-end="url(#arr-blue)"/>
  <text class="edge-lbl" x="480" y="256">accept</text>
  <text class="edge-sub" x="480" y="268">{c_chk_mgr}</text>

  <!-- XOR 1 -> Заявка отклонена -->
  <path class="edge-stop" d="M 432 298 L 432 451 L 453 451" marker-end="url(#arr-red)"/>
  <text class="edge-lbl" x="398" y="380">reject</text>
  <text class="edge-sub" x="398" y="393">{c_chk_rej}</text>

  <!-- Согласование руководителем -> XOR 2 -->
  <line class="edge-main" x1="690" y1="274" x2="707" y2="274"/>

  <!-- XOR 2 -> Проверка бюджета -->
  <line class="edge-main" x1="756" y1="274" x2="803" y2="274" marker-end="url(#arr-blue)"/>
  <text class="edge-lbl" x="780" y="256">accept</text>
  <text class="edge-sub" x="780" y="268">{c_mgr_bud}</text>

  <!-- XOR 2 -> Доработка заявки (Loop) -->
  <path class="edge-loop" d="M 732 250 L 732 132 L 604 132" marker-end="url(#arr-amber)"/>
  <text class="edge-lbl" x="676" y="114">return</text>
  <text class="edge-sub" x="676" y="126">{c_mgr_rew}</text>

  <!-- Доработка заявки -> Первичная проверка (Loop) -->
  <path class="edge-loop" d="M 425 132 L 310 132 L 310 239" marker-end="url(#arr-amber)"/>
  <text class="edge-lbl" x="355" y="114">accept</text>
  <text class="edge-sub" x="355" y="126">{c_rew_chk}</text>

  <!-- XOR 2 -> Заявка отклонена -->
  <path class="edge-stop" d="M 720 286 L 720 356 L 541 356 L 541 419" marker-end="url(#arr-red)"/>
  <text class="edge-lbl" x="625" y="346">reject ({c_mgr_rej})</text>

  <!-- XOR 2 -> Заявка отменена -->
  <path class="edge-can" d="M 744 286 L 744 356 L 761 356 L 761 419" marker-end="url(#arr-orange)"/>
  <text class="edge-lbl" x="807" y="385">cancel ({c_mgr_can})</text>

  <!-- Проверка бюджета -> XOR 3 -->
  <line class="edge-main" x1="962" y1="274" x2="977" y2="274"/>

  <!-- XOR 3 -> Исполнение закупки (<150k) -->
  <line class="edge-main" x1="1026" y1="274" x2="1093" y2="274" marker-end="url(#arr-blue)"/>
  <text class="edge-lbl" x="1060" y="253">{c_bud_exe}</text>
  <text class="edge-sub" x="1060" y="266">напрямую</text>

  <!-- XOR 3 -> Дополнительное согласование (>=150k) -->
  <path class="edge-opt" d="M 1002 250 L 1002 165" marker-end="url(#arr-purple)"/>
  <text class="edge-lbl" x="952" y="200">{c_bud_dir}</text>
  <text class="edge-sub" x="952" y="213">к директору</text>

  <!-- Дополнительное согласование -> Исполнение закупки -->
  <path class="edge-opt" d="M 1170 132 L 1179 132 L 1179 239" marker-end="url(#arr-purple)"/>
  <text class="edge-lbl" x="1232" y="188">accept ({c_dir_exe})</text>

  <!-- Исполнение закупки -> Заявка выполнена -->
  <line class="edge-main" x1="1179" y1="306" x2="1179" y2="385" marker-end="url(#arr-blue)"/>
  <text class="edge-lbl" x="1212" y="350">{c_exe_ful}</text>

  <!-- LEGEND -->
  <rect x="28" y="520" width="1264" height="136" fill="#ffffff" stroke="#cbd5e1" stroke-width="1.5" rx="10"/>
  <text class="leg-title" x="48" y="544">Легенда и пояснения</text>

  <rect class="start-box" x="48" y="558" width="28" height="18"/>
  <text class="leg-text" x="86" y="571">Стартовое / успешное конечное событие (system)</text>

  <rect class="end-rej" x="48" y="586" width="28" height="18"/>
  <text class="leg-text" x="86" y="599">Досрочное завершение: отказ (rejected) или отмена (cancelled)</text>

  <polygon class="gw" points="62,616 74,626 62,636 50,626"/>
  <text class="leg-text" x="86" y="630">Наблюдаемая XOR-развилка (выбор ровно одной ветви)</text>

  <rect class="task-main" x="470" y="558" width="28" height="18"/>
  <text class="leg-text" x="508" y="571">Основной этап (обязателен для всех успешных заявок)</text>

  <rect class="task-opt" x="470" y="586" width="28" height="18"/>
  <text class="leg-text" x="508" y="599">Дополнительная подпись после бюджета ({len(approval)} из {len(direct) + len(approval)})</text>

  <rect class="task-loop" x="470" y="614" width="28" height="18"/>
  <text class="leg-text" x="508" y="627">Доработка ({loop_range} за заявку, всего заявок — {len(loops)})</text>

  <text class="leg-text" x="860" y="571">Числа на стрелках — фактическое число переходов в журнале.</text>
  <text class="leg-text" x="860" y="593">В блоках указаны число заявок и в скобках число выполнений.</text>
  <text class="leg-text" x="860" y="615">Максимум без дополнительной подписи — {direct_limit} руб.</text>
  <text class="leg-text" x="860" y="632">Минимум с дополнительной подписью — {approval_limit} руб.</text>
</svg>
"""
    out_path.write_text(svg, encoding="utf-8")


def verify_outputs(
    variants_path: Path,
    transitions_path: Path,
    expected_cases: int,
    valid_activities: set[str],
) -> None:
    with variants_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        assert header == ["Variant", "Route", "NumberOfCases", "Share"], f"Неверный заголовок: {header}"
        rows = list(reader)
        total_cases = sum(int(r[2]) for r in rows)
        total_share = sum(float(r[3]) for r in rows)
        assert total_cases == expected_cases, f"Сумма заявок {total_cases} != {expected_cases}"
        assert abs(total_share - 1.0) < 1e-6, f"Сумма долей {total_share} != 1.0"
        for r in rows:
            for act in r[1].split(" > "):
                assert act in valid_activities, f"Неизвестная активность в Route: {act}"

    with transitions_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        assert header == ["SourceActivity", "TargetActivity"], f"Неверный заголовок: {header}"
        pairs = list(reader)
        seen: set[tuple[str, str]] = set()
        for src, dst in pairs:
            assert src in valid_activities and dst in valid_activities, f"Неизвестная активность: {src} -> {dst}"
            assert (src, dst) not in seen, f"Дубликат перехода: {src} -> {dst}"
            seen.add((src, dst))


def main() -> None:
    script_dir = Path(__file__).resolve().parent
    default_input = script_dir.parent / "data" / "students.csv"
    default_out = script_dir.parent / "results"

    parser = argparse.ArgumentParser(description="Восстановление схемы процесса по журналу (Кейс 2 ELMA).")
    parser.add_argument("--input", type=Path, default=default_input, help="Путь к исходному students.csv")
    parser.add_argument("--out-dir", type=Path, default=default_out, help="Папка для сохранения результатов")
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    traces, total_rows, activities = load_traces(args.input)
    variants = build_variants(traces)
    transitions = build_transitions(traces)


    variants_path = args.out_dir / "variants.csv"
    transitions_path = args.out_dir / "student_transitions.csv"
    svg_path = args.out_dir / "process_schema.svg"

    write_variants_csv(variants, variants_path)
    write_transitions_csv(transitions, transitions_path)
    write_process_svg(transitions, traces, len(variants), svg_path)
    verify_outputs(variants_path, transitions_path, len(traces), activities)
    ET.parse(svg_path)

    print(f"Прочитано событий: {total_rows}, заявок: {len(traces)}, активностей: {len(activities)}")
    print(f"Сохранено вариантов в {variants_path}: {len(variants)} (сумма заявок = {sum(v[2] for v in variants)})")
    print(f"Сохранено уникальных переходов в {transitions_path}: {len(transitions)}")
    print(f"Сохранена схема в {svg_path}")
    print("Проверены CSV и корректность XML схемы.")


if __name__ == "__main__":
    main()
