"""動作確認用のシフトスケジューリングインスタンスを生成する。"""

from __future__ import annotations

import argparse
import calendar
import json
from datetime import date, datetime, timedelta
from pathlib import Path


def generate_instance(
    year: int | None = None,
    month: int | None = None,
    num_employees: int = 90,
    force_penalty: bool = False,
) -> dict:
    """基準となる実行可能ロスターを持つサンプルデータを作る。"""
    today = datetime.now().date()
    year = today.year if year is None else year
    month = today.month if month is None else month
    if not 1 <= month <= 12:
        raise ValueError("month は1〜12で指定してください。")
    num_days = calendar.monthrange(year, month)[1]
    if num_days < 10:
        raise ValueError("対象月の日数が最低休日数より少ないため生成できません。")
    if num_employees < 1:
        raise ValueError("num_employees は1以上にしてください。")

    employees = [f"E{i:02d}" for i in range(1, num_employees + 1)]
    shifts = ["day", "evening", "night"]
    minimum_days_off = 10
    dates = [
        (date(year, month, 1) + timedelta(days=offset)).isoformat()
        for offset in range(num_days)
    ]
    if num_employees != 90:
        raise ValueError(
            "実行可能性を保証するサンプルは従業員90人（各シフト30人）で生成してください。"
        )

    # シフトごとの偏りを持つ基準ロスターを内部生成する。
    # 4勤務・2休日（夜勤は2勤務・1休日）を基本に、月10日以上の休日を確保する。
    reference_roster: dict[str, dict[str, str]] = {}
    employee_shifts: dict[str, str] = {}
    employee_workdays: dict[str, list[bool]] = {}
    employees_per_shift = num_employees // len(shifts)
    phase_lists = [
        [phase for phase, count in enumerate([6, 4, 5, 5, 4, 6]) for _ in range(count)],
        [phase for phase, count in enumerate([5, 5, 6, 4, 6, 4]) for _ in range(count)],
        [phase for phase, count in enumerate([12, 8, 10]) for _ in range(count)],
    ]
    shift_counts = {day: {shift: 0 for shift in shifts} for day in dates}
    for employee_index, employee in enumerate(employees):
        shift_index = employee_index // employees_per_shift
        shift = shifts[shift_index]
        phase = phase_lists[shift_index][employee_index % employees_per_shift]
        if shift == "night":
            # 夜勤は2勤務・1休日として、3日連続を避ける。
            works = [((day_index + phase) % 3) < 2 for day_index in range(num_days)]
        else:
            works = [((day_index + phase) % 6) < 4 for day_index in range(num_days)]
        for day_index, day in enumerate(dates):
            if works[day_index]:
                shift_counts[day][shift] += 1
        employee_shifts[employee] = shift
        employee_workdays[employee] = works

    def longest_streak(values: list[bool]) -> int:
        best = current = 0
        for value in values:
            current = current + 1 if value else 0
            best = max(best, current)
        return best

    for employee in employees:
        shift = employee_shifts[employee]
        works = employee_workdays[employee]
        while works.count(False) < minimum_days_off:
            # そのシフトの割当が多い日から休日を追加して必要人数範囲を保つ。
            candidate_days = sorted(
                range(num_days),
                key=lambda day_index: shift_counts[dates[day_index]][shift],
                reverse=True,
            )
            chosen_day = None
            for day_index in candidate_days:
                if not works[day_index] or shift_counts[dates[day_index]][shift] <= 12:
                    continue
                candidate = works.copy()
                candidate[day_index] = False
                if longest_streak([not value for value in candidate]) <= 2:
                    chosen_day = day_index
                    break
            if chosen_day is None:
                raise RuntimeError("実行可能な基準ロスターを構成できませんでした。")
            works[chosen_day] = False
            shift_counts[dates[chosen_day]][shift] -= 1

    for employee in employees:
        shift = employee_shifts[employee]
        works = employee_workdays[employee]
        reference_roster[employee] = {
            day: shift if works[day_index] else "休日"
            for day_index, day in enumerate(dates)
        }
        if works.count(False) < minimum_days_off:
            raise RuntimeError(f"基準ロスターの休日数が不足しています: {employee}")
        if longest_streak(works) > 5 or longest_streak([not value for value in works]) > 2:
            raise RuntimeError(f"基準ロスターの連勤・連休制約に違反しています: {employee}")
        if shift == "night" and longest_streak(works) > 2:
            raise RuntimeError(f"基準ロスターの夜勤連続制約に違反しています: {employee}")

    # 需要を基準ロスターに厳密一致させ、各日の配置バランスをタイトにする。
    min_staff = {day: dict(shift_counts[day]) for day in dates}
    max_staff = {day: dict(shift_counts[day]) for day in dates}

    if force_penalty:
        # Require one more assignment than employees can provide on the first day.
        # The intervals remain consistent (minimum == maximum), but shortage is
        # unavoidable because each employee can take at most one shift per day.
        target_total = num_employees + 1
        demand_day = dates[0]
        while sum(min_staff[demand_day].values()) < target_total:
            shift = min(shifts, key=lambda candidate: min_staff[demand_day][candidate])
            min_staff[demand_day][shift] += 1
            max_staff[demand_day][shift] += 1

    # 基準ロスターは従業員ごとに異なる上限内に収まる。
    max_assignments = {}
    for employee_index, employee in enumerate(employees):
        primary_shift = employee_shifts[employee]
        primary_count = sum(employee_workdays[employee])
        limits = {}
        for shift_index, shift in enumerate(shifts):
            if shift == primary_shift:
                limits[shift] = primary_count
            else:
                limits[shift] = (employee_index * 3 + shift_index * 2) % 5
        max_assignments[employee] = limits
        if any(
            sum(value == shift for value in reference_roster[employee].values())
            > limits[shift]
            for shift in shifts
        ):
            raise RuntimeError(f"基準ロスターのシフト上限に違反しています: {employee}")

    # Small deterministic costs break assignment symmetry while keeping the
    # total tie-break cost below one penalty unit for this sample instance.
    total_cost_entries = len(employees) * len(dates) * len(shifts)
    assignment_costs = {}
    for employee_index, employee in enumerate(employees):
        assignment_costs[employee] = {}
        for day_index, day in enumerate(dates):
            assignment_costs[employee][day] = {}
            for shift_index, shift in enumerate(shifts):
                rank = (
                    employee_index * len(dates) + day_index
                ) * len(shifts) + shift_index
                factor = 1.0 + rank / max(1, total_cost_entries - 1)
                assignment_costs[employee][day][shift] = 1e-5 * factor

    return {
        "employees": employees,
        "dates": dates,
        "shifts": shifts,
        "prohibited_shifts": ["night"],
        "min_staff": min_staff,
        "max_staff": max_staff,
        "max_assignments": max_assignments,
        "assignment_costs": assignment_costs,
        "minimum_days_off": minimum_days_off,
        "max_consecutive_work_days": 5,
        "max_consecutive_off_days": 2,
        "max_consecutive_prohibited_shift_days": 2,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, default=None, help="対象年（既定: 実行時の年）")
    parser.add_argument("--month", type=int, default=None, help="対象月（既定: 実行時の月）")
    parser.add_argument("--employees", type=int, default=90)
    parser.add_argument(
        "--force-penalty",
        action="store_true",
        help="最初の日の必要人数合計を従業員数より1人多くして、避けられない不足を作る",
    )
    parser.add_argument(
        "--output", type=Path, default=Path("data/input/sample_instance.json")
    )
    args = parser.parse_args()

    data = generate_instance(
        args.year, args.month, args.employees, force_penalty=args.force_penalty
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"インスタンスを生成しました: {args.output}")
    if args.force_penalty:
        print(
            f"{data['dates'][0]}は必要人数合計を従業員数より1人多く設定しました。"
        )


if __name__ == "__main__":
    main()
