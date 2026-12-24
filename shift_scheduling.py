"""日付ごとの従業員シフト割当モデル（PySCIPOpt）。"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date as calendar_date
from pathlib import Path
from time import perf_counter
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pyscipopt import Model, quicksum


@dataclass(frozen=True)
class SchedulingInstance:
    """シフトスケジューリング問題の入力データ。"""

    employees: list[str]
    dates: list[str]
    shifts: list[str]
    prohibited_shifts: set[str]
    min_staff: dict[str, dict[str, int]]
    max_staff: dict[str, dict[str, int]]
    max_assignments: dict[str, dict[str, int]]
    assignment_costs: dict[str, dict[str, dict[str, float]]] | None = None
    minimum_days_off: int = 10
    max_consecutive_work_days: int = 5
    max_consecutive_off_days: int = 2
    max_consecutive_prohibited_shift_days: int = 2

    @classmethod
    def from_json(cls, path: str | Path) -> "SchedulingInstance":
        """JSONファイルからインスタンスを読み込む。"""
        with Path(path).open(encoding="utf-8") as file:
            data: dict[str, Any] = json.load(file)
        instance = cls(
            employees=data["employees"],
            dates=data["dates"],
            shifts=data["shifts"],
            prohibited_shifts=set(data["prohibited_shifts"]),
            min_staff=data["min_staff"],
            max_staff=data["max_staff"],
            max_assignments=data["max_assignments"],
            assignment_costs=data.get("assignment_costs"),
            minimum_days_off=data.get("minimum_days_off", 10),
            max_consecutive_work_days=data.get("max_consecutive_work_days", 5),
            max_consecutive_off_days=data.get("max_consecutive_off_days", 2),
            max_consecutive_prohibited_shift_days=data.get(
                "max_consecutive_prohibited_shift_days", 2
            ),
        )
        instance.validate()
        return instance

    def validate(self) -> None:
        """添字や必要人数データの不整合を検出する。"""
        if not self.employees or not self.dates or not self.shifts:
            raise ValueError("employees, dates, shifts は空にできません。")
        if len(set(self.employees)) != len(self.employees):
            raise ValueError("従業員IDは一意にしてください。")
        if len(set(self.dates)) != len(self.dates):
            raise ValueError("日付は一意にしてください。")
        if not self.prohibited_shifts.issubset(self.shifts):
            raise ValueError("prohibited_shifts に未定義のシフトがあります。")
        for date in self.dates:
            for shift in self.shifts:
                if date not in self.min_staff or shift not in self.min_staff[date]:
                    raise ValueError(f"min_staff[{date}][{shift}] がありません。")
                if date not in self.max_staff or shift not in self.max_staff[date]:
                    raise ValueError(f"max_staff[{date}][{shift}] がありません。")
                if self.min_staff[date][shift] > self.max_staff[date][shift]:
                    raise ValueError(f"{date} の {shift}: 最小人数が最大人数を超えています。")
        for employee in self.employees:
            if employee not in self.max_assignments:
                raise ValueError(f"max_assignments に {employee} がありません。")
            for shift in self.shifts:
                if shift not in self.max_assignments[employee]:
                    raise ValueError(f"max_assignments[{employee}][{shift}] がありません。")
        if self.assignment_costs is not None:
            for employee in self.employees:
                if employee not in self.assignment_costs:
                    raise ValueError(f"assignment_costs に {employee} がありません。")
                for date in self.dates:
                    if date not in self.assignment_costs[employee]:
                        raise ValueError(
                            f"assignment_costs[{employee}] に {date} がありません。"
                        )
                    for shift in self.shifts:
                        try:
                            cost = float(self.assignment_costs[employee][date][shift])
                        except (KeyError, TypeError, ValueError) as error:
                            raise ValueError(
                                f"assignment_costs[{employee}][{date}][{shift}] が不正です。"
                            ) from error
                        if not math.isfinite(cost) or cost < 0:
                            raise ValueError(
                                f"assignment_costs[{employee}][{date}][{shift}] は有限の0以上にしてください。"
                            )

    def assignment_cost(self, employee: str, day: int, shift: str) -> float:
        """指定した従業員・日・シフトの割当コストを返す。"""
        if self.assignment_costs is None:
            return 0.0
        return float(self.assignment_costs[employee][self.dates[day]][shift])


class ShiftSchedulingModel:
    """日付ごとの割当変数と制約を管理する最適化モデル。"""

    def __init__(self, instance: SchedulingInstance, name: str = "shift_scheduling"):
        self.instance = instance
        self.model = Model(name)
        # Show SCIP's normal solver messages, with progress updates throttled
        # so the log stays readable for the full ILP solve.
        self.model.setParam("display/verblevel", 4)
        self.model.setParam("display/freq", 10)
        self.work: dict[tuple[str, int, str], Any] = {}
        self.day_off: dict[tuple[str, int], Any] = {}
        self.shortage: dict[tuple[int, str], Any] = {}
        self.excess: dict[tuple[int, str], Any] = {}
        self._build_variables()
        self._build_constraints()
        self._set_objective()

    def _build_variables(self) -> None:
        """勤務・休日・必要人数の不足超過変数を作る。"""
        inst = self.instance
        for employee in inst.employees:
            for day in range(len(inst.dates)):
                self.day_off[employee, day] = self.model.addVar(
                    name=f"off_{employee}_{day}", vtype="B"
                )
                for shift in inst.shifts:
                    self.work[employee, day, shift] = self.model.addVar(
                        name=f"work_{employee}_{day}_{shift}", vtype="B"
                    )
        for day in range(len(inst.dates)):
            for shift in inst.shifts:
                self.shortage[day, shift] = self.model.addVar(
                    name=f"shortage_{day}_{shift}", lb=0.0
                )
                self.excess[day, shift] = self.model.addVar(
                    name=f"excess_{day}_{shift}", lb=0.0
                )

    def _build_constraints(self) -> None:
        """資料に記載された割当、需要、連勤、回数制約を追加する。"""
        inst = self.instance
        num_days = len(inst.dates)

        # 各従業員は各日に一つのシフト、または休日を取る。
        for employee in inst.employees:
            for day in range(num_days):
                self.model.addCons(
                    quicksum(self.work[employee, day, shift] for shift in inst.shifts)
                    + self.day_off[employee, day]
                    == 1,
                    name=f"one_assignment_{employee}_{day}",
                )

        # シフトごとの必要人数。不足・超過は目的関数で最小化する。
        for day, date in enumerate(inst.dates):
            for shift in inst.shifts:
                assigned = quicksum(
                    self.work[employee, day, shift] for employee in inst.employees
                )
                self.model.addCons(
                    assigned + self.shortage[day, shift] >= inst.min_staff[date][shift],
                    name=f"minimum_staff_{day}_{shift}",
                )
                self.model.addCons(
                    assigned - self.excess[day, shift] <= inst.max_staff[date][shift],
                    name=f"maximum_staff_{day}_{shift}",
                )

        # 6日間の窓で勤務を5日以下にし、最大5連勤とする。
        for employee in inst.employees:
            for start in range(max(0, num_days - 5)):
                self.model.addCons(
                    quicksum(
                        self.work[employee, day, shift]
                        for day in range(start, start + 6)
                        for shift in inst.shifts
                    ) <= inst.max_consecutive_work_days,
                    name=f"work_streak_{employee}_{start}",
                )

            # 禁止シフトの3連続を禁止する。
            for shift in inst.prohibited_shifts:
                for start in range(max(0, num_days - 2)):
                    self.model.addCons(
                        quicksum(
                            self.work[employee, day, shift]
                            for day in range(start, start + 3)
                        ) <= inst.max_consecutive_prohibited_shift_days,
                        name=f"prohibited_streak_{employee}_{shift}_{start}",
                    )

            # 休日の3連続を禁止し、最低休日数を確保する。
            for start in range(max(0, num_days - 2)):
                self.model.addCons(
                    quicksum(
                        self.day_off[employee, day] for day in range(start, start + 3)
                    ) <= inst.max_consecutive_off_days,
                    name=f"off_streak_{employee}_{start}",
                )
            # 夜勤の翌日の日勤を禁止する。
            if {"day", "night"}.issubset(inst.shifts):
                for day in range(num_days - 1):
                    self.model.addCons(
                        self.work[employee, day, "night"]
                        + self.work[employee, day + 1, "day"]
                        <= 1,
                        name=f"night_to_day_{employee}_{day}",
                    )
            self.model.addCons(
                quicksum(self.day_off[employee, day] for day in range(num_days))
                >= inst.minimum_days_off,
                name=f"minimum_days_off_{employee}",
            )

            # 従業員ごとのシフト別割当上限。
            for shift in inst.shifts:
                self.model.addCons(
                    quicksum(
                        self.work[employee, day, shift] for day in range(num_days)
                    ) <= inst.max_assignments[employee][shift],
                    name=f"shift_limit_{employee}_{shift}",
                )

    def _set_objective(self) -> None:
        """不足・超過人数と従業員別の割当コストを最小化する。"""
        self.model.setObjective(
            quicksum(self.shortage.values())
            + quicksum(self.excess.values())
            + quicksum(
                self.instance.assignment_cost(employee, day, shift)
                * self.work[employee, day, shift]
                for employee in self.instance.employees
                for day in range(len(self.instance.dates))
                for shift in self.instance.shifts
            ),
            "minimize",
        )

    def solve(self, time_limit: float | None = None) -> dict[str, Any] | None:
        """モデルを解き、割当と不足超過の結果を返す。"""
        if time_limit is not None:
            self.model.setParam("limits/time", time_limit)
        solve_started = perf_counter()
        self.model.optimize()
        solve_time = perf_counter() - solve_started
        if self.model.getNSols() == 0:
            return None

        inst = self.instance
        assignments = []
        for day, date in enumerate(inst.dates):
            for employee in inst.employees:
                shift = next(
                    (
                        shift
                        for shift in inst.shifts
                        if self.model.getVal(self.work[employee, day, shift]) > 0.5
                    ),
                    None,
                )
                assignments.append(
                    {"date": date, "employee": employee, "shift": shift or "休日"}
                )

        staffing = []
        for day, date in enumerate(inst.dates):
            for shift in inst.shifts:
                staffing.append(
                    {
                        "date": date,
                        "shift": shift,
                        "assigned": sum(
                            self.model.getVal(self.work[employee, day, shift]) > 0.5
                            for employee in inst.employees
                        ),
                        "minimum": inst.min_staff[date][shift],
                        "maximum": inst.max_staff[date][shift],
                        "shortage": self.model.getVal(self.shortage[day, shift]),
                        "excess": self.model.getVal(self.excess[day, shift]),
                    }
                )
        staffing_penalty = sum(
            row["shortage"] + row["excess"] for row in staffing
        )
        assignment_cost = sum(
            inst.assignment_cost(employee, day, shift)
            * self.model.getVal(self.work[employee, day, shift])
            for employee in inst.employees
            for day in range(len(inst.dates))
            for shift in inst.shifts
        )
        return {
            "status": str(self.model.getStatus()),
            "objective": self.model.getObjVal(),
            "staffing_penalty": staffing_penalty,
            "assignment_cost": assignment_cost,
            "solve_time_seconds": solve_time,
            "assignments": assignments,
            "staffing": staffing,
        }


def _longest_streak(values: list[bool]) -> int:
    """真となる値が連続する最大日数を返す。"""
    longest = current = 0
    for value in values:
        current = current + 1 if value else 0
        longest = max(longest, current)
    return longest


def _display_date(value: str) -> str:
    """ISO日付は月日表示にし、その他の文字列はそのまま返す。"""
    try:
        return calendar_date.fromisoformat(value).strftime("%m-%d")
    except ValueError:
        return value


def build_validation_rows(
    instance: SchedulingInstance, result: dict[str, Any]
) -> list[list[Any]]:
    """解を再計算して、各ハード制約の検証結果を行形式で返す。"""
    employees, dates, shifts = instance.employees, instance.dates, instance.shifts
    assignment = {
        (row["employee"], row["date"]): row["shift"]
        for row in result["assignments"]
    }
    rows: list[list[Any]] = [["制約", "対象", "実績", "条件", "判定"]]

    def add(name: str, target: str, actual: str, condition: str, passed: bool) -> None:
        rows.append([name, target, actual, condition, "OK" if passed else "NG"])

    for employee in employees:
        for date in dates:
            value = assignment.get((employee, date))
            add(
                "日ごとに1つ割当（シフトまたは休日）",
                f"{employee} / {_display_date(date)}",
                "休日" if value == "休日" else str(value),
                "シフト1つ、または休日",
                value == "休日" or value in shifts,
            )

        worked = [assignment[employee, date] != "休日" for date in dates]
        max_work_streak = _longest_streak(worked)
        add(
            "最大連勤",
            employee,
            f"最大{max_work_streak}日",
            f"{instance.max_consecutive_work_days}日以下",
            max_work_streak <= instance.max_consecutive_work_days,
        )

        days_off = sum(not value for value in worked)
        add(
            "最低休日数",
            employee,
            f"{days_off}日",
            f"{instance.minimum_days_off}日以上",
            days_off >= instance.minimum_days_off,
        )
        max_off_streak = _longest_streak([not value for value in worked])
        add(
            "休日の連続上限",
            employee,
            f"最大{max_off_streak}日",
            f"{instance.max_consecutive_off_days}日以下",
            max_off_streak <= instance.max_consecutive_off_days,
        )
        if {"day", "night"}.issubset(shifts):
            for day in range(len(dates) - 1):
                first, following = dates[day], dates[day + 1]
                night_to_day = (
                    assignment[employee, first] == "night"
                    and assignment[employee, following] == "day"
                )
                add(
                    "シフト遷移（night→day）",
                    f"{employee} / {_display_date(first)}→{_display_date(following)}",
                    "該当" if night_to_day else "なし",
                    "連続しない",
                    not night_to_day,
                )

        for shift in shifts:
            count = sum(assignment[employee, date] == shift for date in dates)
            limit = instance.max_assignments[employee][shift]
            add(
                "シフト割当回数上限",
                f"{employee} / {shift}",
                f"{count}回",
                f"{limit}回以下",
                count <= limit,
            )
        for shift in instance.prohibited_shifts:
            streak = _longest_streak(
                [assignment[employee, date] == shift for date in dates]
            )
            limit = instance.max_consecutive_prohibited_shift_days
            add(
                "禁止シフトの連続上限",
                f"{employee} / {shift}",
                f"最大{streak}日",
                f"{limit}日以下",
                streak <= limit,
            )

    # 人数の上下限はモデル上のソフト制約。実績と不足・超過を明示する。
    for item in result["staffing"]:
        date, shift = item["date"], item["shift"]
        within_range = item["minimum"] <= item["assigned"] <= item["maximum"]
        rows.append(
            [
                "必要人数（ソフト制約）",
                f"{_display_date(date)} / {shift}",
                f"{item['assigned']}人（不足{item['shortage']:.0f}、超過{item['excess']:.0f}）",
                f"{item['minimum']}〜{item['maximum']}人",
                "範囲内" if within_range else "不足/超過あり（目的関数で最小化）",
            ]
        )
    return rows


def write_excel_report(
    instance: SchedulingInstance, result: dict[str, Any], output_path: str | Path
) -> Path:
    """割当、人数状況、制約検証をExcelブックに保存する。"""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()

    schedule = workbook.active
    schedule.title = "割当表"
    # 日付は入力ではISO形式で保持し、表では月日のみ表示する。
    display_dates = [_display_date(value) for value in instance.dates]
    schedule.append(["従業員", *display_dates])
    assignment = {
        (row["employee"], row["date"]): row["shift"]
        for row in result["assignments"]
    }
    for employee in instance.employees:
        schedule.append(
            [employee]
            + [assignment[employee, date] for date in instance.dates]
        )

    staffing = workbook.create_sheet("必要人数")
    staffing.append(["日付", "シフト", "割当人数", "最小", "最大", "不足", "超過", "範囲内"])
    for item in result["staffing"]:
        inside = item["minimum"] <= item["assigned"] <= item["maximum"]
        staffing.append(
            [
                _display_date(item["date"]), item["shift"], item["assigned"], item["minimum"],
                item["maximum"], item["shortage"], item["excess"],
                "はい" if inside else "いいえ（ソフト制約）",
            ]
        )

    validation = workbook.create_sheet("制約チェック")
    for row in build_validation_rows(instance, result):
        validation.append(row)

    summary = workbook.create_sheet("概要")
    summary.append(["項目", "値"])
    summary.append(["求解ステータス", result["status"]])
    summary.append(["目的関数（不足＋超過＋割当コスト）", result["objective"]])
    if "staffing_penalty" in result:
        summary.append(["不足・超過ペナルティ", result["staffing_penalty"]])
    if "assignment_cost" in result:
        summary.append(["従業員割当コスト", result["assignment_cost"]])
    summary.append(["最適化時間（秒）", result["solve_time_seconds"]])
    summary.append(["ハード制約", "制約チェックシートで全行OKを確認"])
    summary.append(["必要人数", "ソフト制約。不足・超過は目的関数で最小化"])

    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)
    for sheet in workbook.worksheets:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")
        for column_cells in sheet.columns:
            max_length = max(len(str(cell.value or "")) for cell in column_cells)
            sheet.column_dimensions[get_column_letter(column_cells[0].column)].width = min(
                max(max_length + 2, 12), 48
            )
    workbook.save(path)
    return path


def main() -> None:
    """サンプルJSONを読み込み、解を表示する。"""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", type=Path, help="入力インスタンスのJSONファイル")
    parser.add_argument(
        "--output", type=Path, default=Path("data/output/schedule.xlsx"),
        help="Excel出力先（既定: data/output/schedule.xlsx）",
    )
    parser.add_argument("--time-limit", type=float, default=None, help="制限時間（秒）")
    args = parser.parse_args()

    instance = SchedulingInstance.from_json(args.instance)
    result = ShiftSchedulingModel(instance).solve(args.time_limit)
    if result is None:
        print("実行可能解が見つかりませんでした。")
        return
    output_path = write_excel_report(instance, result, args.output)
    print(f"求解ステータス: {result['status']}")
    print(f"目的関数（不足＋超過＋割当コスト）: {result['objective']:.6f}")
    if "staffing_penalty" in result:
        print(f"不足・超過ペナルティ: {result['staffing_penalty']:.2f}")
        print(f"従業員割当コスト: {result['assignment_cost']:.6f}")
    print(f"最適化時間: {result['solve_time_seconds']:.3f}秒")
    print(f"Excel出力: {output_path}")


if __name__ == "__main__":
    main()
