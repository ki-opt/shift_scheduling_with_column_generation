"""動作確認用のシフトスケジューリングインスタンスを生成する。"""

from __future__ import annotations

import argparse
import calendar
import json
from datetime import date, datetime, timedelta
from pathlib import Path


def generate_instance(
    year: int | None = None, month: int | None = None, num_employees: int = 60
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
    # 日ごとにシフト別需要を少しずつ変え、均一な割当にならない例にする。
    if num_employees != 60:
        raise ValueError(
            "実行可能性を保証するサンプルは従業員60人（各シフト20人）で生成してください。"
        )

    # 各従業員を一つのシフトに固定した基準ロスターを内部生成する。
    # 4勤務・2休日の繰り返しに休日を追加し、月10日以上の休日を確保する。
    reference_roster: dict[str, dict[str, str]] = {}
    employee_shifts: dict[str, str] = {}
    employee_workdays: dict[str, list[bool]] = {}
    employees_per_shift = num_employees // len(shifts)
    shift_counts = {day: {shift: 0 for shift in shifts} for day in dates}
    for employee_index, employee in enumerate(employees):
        shift = shifts[employee_index // employees_per_shift]
        if shift == "night":
            # 夜勤は2勤務・1休日として、3日連続を避ける。
            phase = employee_index % 3
            works = [((day_index + phase) % 3) < 2 for day_index in range(num_days)]
        else:
            phase = employee_index % 6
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

    # 生成したロスターを含む範囲に必要人数を設定し、ゼロペナルティ解を保証する。
    min_staff = {day: {shift: 12 for shift in shifts} for day in dates}
    max_staff = {day: {shift: 15 for shift in shifts} for day in dates}
    for day in dates:
        for shift in shifts:
            if not min_staff[day][shift] <= shift_counts[day][shift] <= max_staff[day][shift]:
                raise RuntimeError(f"基準ロスターの必要人数範囲を満たしません: {day}/{shift}")

    return {
        "employees": employees,
        "dates": dates,
        "shifts": shifts,
        "prohibited_shifts": ["night"],
        "min_staff": min_staff,
        "max_staff": max_staff,
        "max_assignments": {
            employee: {"day": 24, "evening": 24, "night": 24}
            for employee in employees
        },
        "minimum_days_off": minimum_days_off,
        "max_consecutive_work_days": 5,
        "max_consecutive_off_days": 2,
        "max_consecutive_prohibited_shift_days": 2,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, default=None, help="対象年（既定: 実行時の年）")
    parser.add_argument("--month", type=int, default=None, help="対象月（既定: 実行時の月）")
    parser.add_argument("--employees", type=int, default=60)
    parser.add_argument(
        "--output", type=Path, default=Path("data/input/sample_instance.json")
    )
    args = parser.parse_args()

    data = generate_instance(args.year, args.month, args.employees)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"インスタンスを生成しました: {args.output}")


if __name__ == "__main__":
    main()
