"""従業員ごとのシフトパターンを用いる列生成法。"""

from __future__ import annotations

import argparse
from time import perf_counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pyscipopt import LP, Model, quicksum

from shift_scheduling import SchedulingInstance, write_excel_report


class NoFeasibleColumnError(RuntimeError):
    """分枝固定の下で従業員に実行可能なパターンがない。"""


@dataclass(frozen=True)
class Pattern:
    """従業員1人分の実行可能なシフト列。"""

    shifts_by_day: tuple[str | None, ...]

    def works(self, day: int, shift: str) -> int:
        return int(self.shifts_by_day[day] == shift)


def _construct_initial_pattern(
    instance: SchedulingInstance,
    employee: str,
    fixed_values: dict[tuple[int, str], int],
) -> Pattern | None:
    """単一シフトの周期勤務から従業員別の初期列を高速に作る。"""
    digits = "".join(character for character in employee if character.isdigit())
    employee_number = int(digits) if digits else sum(map(ord, employee))
    num_days = len(instance.dates)
    num_off = instance.minimum_days_off

    # 上限に余裕のあるシフトを優先して、シフト切替のないパターンを試す。
    candidate_shifts = sorted(
        instance.shifts,
        key=lambda shift: instance.max_assignments[employee][shift],
        reverse=True,
    )

    def longest_run(values: list[bool]) -> int:
        longest = current = 0
        for value in values:
            current = current + 1 if value else 0
            longest = max(longest, current)
        return longest

    for shift in candidate_shifts:
        cycle_work = 2 if shift in instance.prohibited_shifts else 4
        cycle_rest = 1 if shift in instance.prohibited_shifts else 2
        cycle = cycle_work + cycle_rest
        phase = (employee_number - 1) % cycle
        workdays = [((day + phase) % cycle) < cycle_work for day in range(num_days)]

        # A fixed shift on another shift makes this single-shift construction unusable.
        if any(value == 1 and fixed_shift != shift for (_, fixed_shift), value in fixed_values.items()):
            continue
        if any(value == 1 and not workdays[day] for (day, fixed_shift), value in fixed_values.items() if fixed_shift == shift):
            continue

        while (
            workdays.count(False) < num_off
            or sum(workdays) > instance.max_assignments[employee][shift]
            or any(
                fixed_shift == shift and value == 0 and workdays[day]
                for (day, fixed_shift), value in fixed_values.items()
            )
        ):
            candidates = []
            for day, is_working in enumerate(workdays):
                if not is_working:
                    continue
                if fixed_values.get((day, shift)) == 1:
                    continue
                trial = workdays.copy()
                trial[day] = False
                if longest_run([not value for value in trial]) <= instance.max_consecutive_off_days:
                    candidates.append(day)
            if not candidates:
                break
            # 過密な日に休日を置き、余計な偏りを作らない。
            chosen_day = candidates[(employee_number + sum(workdays)) % len(candidates)]
            workdays[chosen_day] = False

        if workdays.count(False) < num_off:
            continue
        if sum(workdays) > instance.max_assignments[employee][shift]:
            continue
        if longest_run(workdays) > instance.max_consecutive_work_days:
            continue
        if longest_run([not value for value in workdays]) > instance.max_consecutive_off_days:
            continue
        if shift in instance.prohibited_shifts and longest_run(workdays) > instance.max_consecutive_prohibited_shift_days:
            continue
        if any(
            (int(workdays[day]) if fixed_shift == shift else 0) != value
            for (day, fixed_shift), value in fixed_values.items()
        ):
            continue

        shifts_by_day = tuple(shift if working else None for working in workdays)
        # A single constant shift cannot contain a night-to-day transition.
        return Pattern(shifts_by_day)
    return None


class EmployeePatternModel:
    """初期列生成と価格付けに使う従業員別サブ問題。"""

    def __init__(
        self,
        instance: SchedulingInstance,
        employee: str,
        reduced_costs: dict[tuple[int, str], float] | None = None,
        constant: float = 0.0,
        fixed_values: dict[tuple[int, str], int] | None = None,
    ):
        self.instance = instance
        self.employee = employee
        self.model = Model(f"pricing_{employee}")
        self.model.setParam("display/verblevel", 0)
        self.work: dict[tuple[int, str], Any] = {}
        self.off: dict[int, Any] = {}
        self.fixed_values = fixed_values or {}
        self._build(reduced_costs or {}, constant)

    def _build(
        self, reduced_costs: dict[tuple[int, str], float], constant: float
    ) -> None:
        inst = self.instance
        num_days = len(inst.dates)
        for day in range(num_days):
            self.off[day] = self.model.addVar(name=f"off_{day}", vtype="B")
            for shift in inst.shifts:
                self.work[day, shift] = self.model.addVar(
                    name=f"work_{day}_{shift}", vtype="B"
                )
            self.model.addCons(
                quicksum(self.work[day, shift] for shift in inst.shifts)
                + self.off[day]
                == 1,
                name=f"one_assignment_{day}",
            )

        for start in range(max(0, num_days - 5)):
            self.model.addCons(
                quicksum(
                    self.work[day, shift]
                    for day in range(start, start + 6)
                    for shift in inst.shifts
                ) <= inst.max_consecutive_work_days
            )
        for shift in inst.prohibited_shifts:
            for start in range(max(0, num_days - 2)):
                self.model.addCons(
                    quicksum(
                        self.work[day, shift] for day in range(start, start + 3)
                    ) <= inst.max_consecutive_prohibited_shift_days
                )
        for start in range(max(0, num_days - 2)):
            self.model.addCons(
                quicksum(self.off[day] for day in range(start, start + 3))
                <= inst.max_consecutive_off_days
            )
        self.model.addCons(
            quicksum(self.off.values()) >= inst.minimum_days_off,
            name="minimum_days_off",
        )
        if {"day", "night"}.issubset(inst.shifts):
            for day in range(num_days - 1):
                self.model.addCons(
                    self.work[day, "night"] + self.work[day + 1, "day"] <= 1
                )
        for shift in inst.shifts:
            self.model.addCons(
                quicksum(self.work[day, shift] for day in range(num_days))
                <= inst.max_assignments[self.employee][shift]
            )
        for (day, shift), value in self.fixed_values.items():
            self.model.addCons(
                self.work[day, shift] == value,
                name=f"branch_fix_{day}_{shift}_{value}",
            )

        objective = constant + quicksum(
            reduced_costs.get((day, shift), 0.0) * self.work[day, shift]
            for day in range(num_days)
            for shift in inst.shifts
        )
        self.model.setObjective(objective, "minimize")

    def solve(self) -> tuple[Pattern, float] | None:
        self.model.optimize()
        if self.model.getNSols() == 0:
            return None
        shifts_by_day = []
        for day in range(len(self.instance.dates)):
            shift = next(
                (
                    shift
                    for shift in self.instance.shifts
                    if self.model.getVal(self.work[day, shift]) > 0.5
                ),
                None,
            )
            shifts_by_day.append(shift)
        return Pattern(tuple(shifts_by_day)), self.model.getObjVal()


class ColumnGenerationSolver:
    """連続RMPと従業員別SPを反復して列を生成する。"""

    def __init__(
        self,
        instance: SchedulingInstance,
        reduced_cost_tolerance: float = 1e-6,
        max_iterations: int = 200,
        fixed_values: dict[tuple[str, int, str], int] | None = None,
        initial_patterns: dict[str, list[Pattern]] | None = None,
        verbose: bool = True,
        initial_progress: bool = False,
    ):
        self.instance = instance
        self.tolerance = reduced_cost_tolerance
        self.max_iterations = max_iterations
        self.patterns: dict[str, list[Pattern]] = {}
        self.fixed_values = fixed_values or {}
        self.initial_patterns = initial_patterns or {}
        self.verbose = verbose
        self.initial_progress = initial_progress
        self.column_map: list[tuple[str, Pattern]] = []
        self.last_lambda_values: dict[str, list[tuple[Pattern, float]]] = {}
        self.last_lp_objective = float("inf")
        self.rmp_solve_time = 0.0
        self.pricing_solve_time = 0.0
        self.initial_column_time = 0.0
        self.integer_rmp_solve_time = 0.0
        self.generation_total_time = 0.0

    def _make_initial_columns(self) -> None:
        """各従業員の個別制約を守る初期列を1本ずつ生成する。"""
        for index, employee in enumerate(self.instance.employees, start=1):
            employee_fixes = {
                (day, shift): value
                for (fixed_employee, day, shift), value in self.fixed_values.items()
                if fixed_employee == employee
            }
            compatible = [
                pattern
                for pattern in self.initial_patterns.get(employee, [])
                if all(pattern.works(day, shift) == value for (day, shift), value in employee_fixes.items())
            ]
            self.patterns[employee] = list(dict.fromkeys(compatible))
            if not self.patterns[employee]:
                pattern = _construct_initial_pattern(
                    self.instance, employee, employee_fixes
                )
                if pattern is None:
                    solved = EmployeePatternModel(
                        self.instance, employee, fixed_values=employee_fixes
                    ).solve()
                    if solved is None:
                        raise NoFeasibleColumnError(
                            f"{employee} に分枝条件を満たす実行可能列がありません。"
                        )
                    pattern, _ = solved
                self.patterns[employee].append(pattern)
            if self.initial_progress and (
                index % 10 == 0 or index == len(self.instance.employees)
            ):
                print(f"  初期列: {index}/{len(self.instance.employees)}人", flush=True)

    def _build_rmp(self) -> tuple[LP, dict[str, int], dict, dict]:
        """PySCIPOptのLPインターフェースでRMPを組み立てる。"""
        inst = self.instance
        lp = LP("restricted_master_lp", sense="minimize")
        employee_rows: dict[str, int] = {}
        lower_rows: dict[tuple[int, str], int] = {}
        upper_rows: dict[tuple[int, str], int] = {}
        infinity = lp.infinity()

        for employee in inst.employees:
            employee_rows[employee] = lp.nrows()
            lp.addRow([], lhs=1.0, rhs=1.0)
        for day, date in enumerate(inst.dates):
            for shift in inst.shifts:
                lower_rows[day, shift] = lp.nrows()
                lp.addRow([], lhs=inst.min_staff[date][shift], rhs=infinity)
                upper_rows[day, shift] = lp.nrows()
                lp.addRow([], lhs=-infinity, rhs=inst.max_staff[date][shift])

        for employee in inst.employees:
            for pattern in self.patterns[employee]:
                entries = [(employee_rows[employee], 1.0)]
                for day in range(len(inst.dates)):
                    for shift in inst.shifts:
                        if pattern.works(day, shift):
                            entries.append((lower_rows[day, shift], 1.0))
                            entries.append((upper_rows[day, shift], 1.0))
                # 凸性制約 sum(lambda)=1 から上限1は含意される。
                # 明示上限を置くと、列の上限制約に対応するreduced costが混ざる。
                self.column_map.append((lp.ncols(), employee, pattern))
                lp.addCol(
                    entries,
                    obj=self._pattern_assignment_cost(employee, pattern),
                    lb=0.0,
                )

        for day in range(len(inst.dates)):
            for shift in inst.shifts:
                lp.addCol([(lower_rows[day, shift], 1.0)], obj=1.0, lb=0.0)
                lp.addCol([(upper_rows[day, shift], -1.0)], obj=1.0, lb=0.0)
        return lp, employee_rows, (lower_rows, upper_rows), {}

    def _pattern_assignment_cost(self, employee: str, pattern: Pattern) -> float:
        return sum(
            self.instance.assignment_cost(employee, day, shift)
            for day, shift in enumerate(pattern.shifts_by_day)
            if shift is not None
        )

    def generate(self) -> tuple[LP, dict, int]:
        """負の被約費用列がなくなるまでRMPとSPを解く。"""
        generation_started = perf_counter()
        initial_started = perf_counter()
        self._make_initial_columns()
        self.initial_column_time = perf_counter() - initial_started
        self.pricing_solve_time += self.initial_column_time
        if self.verbose or self.initial_progress:
            print(f"初期列生成時間: {self.initial_column_time:.3f}秒", flush=True)
        lp, employee_rows, coverage_rows, _ = self._build_rmp()
        lower_rows, upper_rows = coverage_rows
        for iteration in range(1, self.max_iterations + 1):
            rmp_started = perf_counter()
            lp.solve(dual=True)
            rmp_elapsed = perf_counter() - rmp_started
            self.rmp_solve_time += rmp_elapsed
            if not lp.isOptimal():
                raise RuntimeError("RMPのLPが最適解に到達しませんでした。")
            duals = lp.getDual()
            pattern_costs = {
                (day, shift): -duals[lower_rows[day, shift]]
                - duals[upper_rows[day, shift]]
                for day, date in enumerate(self.instance.dates)
                for shift in self.instance.shifts
            }
            # 個人制約が同じ従業員は同じSPを共有できる。
            employee_groups: dict[tuple[Any, ...], list[str]] = {}
            for employee in self.instance.employees:
                limits = tuple(
                    self.instance.max_assignments[employee][shift]
                    for shift in self.instance.shifts
                )
                employee_fixes = tuple(
                    sorted(
                        (day, shift, value)
                        for (fixed_employee, day, shift), value in self.fixed_values.items()
                        if fixed_employee == employee
                    )
                )
                assignment_cost_profile = tuple(
                    self.instance.assignment_cost(employee, day, shift)
                    for day in range(len(self.instance.dates))
                    for shift in self.instance.shifts
                )
                group_key = (limits, employee_fixes, assignment_cost_profile)
                employee_groups.setdefault(group_key, []).append(employee)

            new_columns = []
            best_reduced_cost = float("inf")
            pricing_started = perf_counter()
            for (_, employee_fixes, assignment_cost_profile), employees in employee_groups.items():
                representative = employees[0]
                employee_pattern_costs = {
                    (day, shift): pattern_costs[day, shift]
                    + self.instance.assignment_cost(representative, day, shift)
                    for day in range(len(self.instance.dates))
                    for shift in self.instance.shifts
                }
                solved = EmployeePatternModel(
                    self.instance,
                    representative,
                    employee_pattern_costs,
                    fixed_values={
                        (day, shift): value
                        for day, shift, value in employee_fixes
                    },
                ).solve()
                if solved is None:
                    continue
                pattern, pattern_cost = solved
                for employee in employees:
                    employee_dual = duals[employee_rows[employee]]
                    reduced_cost = pattern_cost - employee_dual
                    best_reduced_cost = min(best_reduced_cost, reduced_cost)
                    if (
                        reduced_cost < -self.tolerance
                        and pattern not in self.patterns[employee]
                    ):
                        new_columns.append((employee, pattern))
            pricing_elapsed = perf_counter() - pricing_started
            self.pricing_solve_time += pricing_elapsed
            total_columns = sum(len(patterns) for patterns in self.patterns.values())
            if self.verbose:
                print(
                    f"反復 {iteration:>3}: "
                    f"RMP LP目的値={lp.getObjVal():.6g}, "
                    f"新規列={len(new_columns)}, 累積列={total_columns + len(new_columns)}, "
                    f"最小被約費用={best_reduced_cost:.3e}, "
                    f"RMP時間={rmp_elapsed:.3f}秒, SP時間={pricing_elapsed:.3f}秒",
                    flush=True,
                )
            if best_reduced_cost >= -self.tolerance:
                primal = lp.getPrimal()
                self.last_lambda_values = {employee: [] for employee in self.instance.employees}
                for column, employee, pattern in self.column_map:
                    self.last_lambda_values[employee].append((pattern, primal[column]))
                self.last_lp_objective = lp.getObjVal()
                self.generation_total_time = perf_counter() - generation_started
                if self.verbose:
                    print(
                        "停止: 最小被約費用が許容誤差以内です "
                        f"(tolerance={self.tolerance:.1e})",
                        flush=True,
                    )
                return lp, {}, iteration
            if not new_columns:
                raise RuntimeError(
                    "負の被約費用が検出されましたが、追加可能な新規列がありません。"
                )
            for employee, pattern in new_columns:
                entries = [(employee_rows[employee], 1.0)]
                for day in range(len(self.instance.dates)):
                    for shift in self.instance.shifts:
                        if pattern.works(day, shift):
                            entries.append((lower_rows[day, shift], 1.0))
                            entries.append((upper_rows[day, shift], 1.0))
                self.column_map.append((lp.ncols(), employee, pattern))
                lp.addCol(
                    entries,
                    obj=self._pattern_assignment_cost(employee, pattern),
                    lb=0.0,
                )
                self.patterns[employee].append(pattern)
        self.generation_total_time = perf_counter() - generation_started
        raise RuntimeError("列生成が最大反復回数に達しました。")

    def solve_integer_restricted_master(self, time_limit: float| None = None) -> dict[str, Any] | None:
        """生成済み列だけで整数RMPを解き、既存のExcel出力形式に変換する。"""
        inst = self.instance
        model = Model("restricted_master_integer")
        # Keep SCIP's MIP progress table visible while the integer RMP is solved.
        model.setParam("display/verblevel", 4)
        model.setParam("display/freq", 1)
        if time_limit is not None:
            model.setParam("limits/time", time_limit)
        chosen = {}
        shortage = {}
        excess = {}
        for employee in inst.employees:
            for index, _ in enumerate(self.patterns[employee]):
                chosen[employee, index] = model.addVar(
                    name=f"lambda_{employee}_{index}", vtype="B"
                )
            model.addCons(
                quicksum(chosen[employee, index] for index in range(len(self.patterns[employee])))
                == 1
            )
        for day, date in enumerate(inst.dates):
            for shift in inst.shifts:
                shortage[day, shift] = model.addVar(name=f"short_{day}_{shift}", lb=0.0)
                excess[day, shift] = model.addVar(name=f"excess_{day}_{shift}", lb=0.0)
                assigned = quicksum(
                    pattern.works(day, shift) * chosen[employee, index]
                    for employee in inst.employees
                    for index, pattern in enumerate(self.patterns[employee])
                )
                model.addCons(assigned + shortage[day, shift] >= inst.min_staff[date][shift])
                model.addCons(assigned - excess[day, shift] <= inst.max_staff[date][shift])
        assignment_cost = quicksum(
            self._pattern_assignment_cost(employee, pattern)
            * chosen[employee, index]
            for employee in inst.employees
            for index, pattern in enumerate(self.patterns[employee])
        )
        model.setObjective(
            quicksum(shortage.values())
            + quicksum(excess.values())
            + assignment_cost,
            "minimize",
        )
        integer_started = perf_counter()
        model.optimize()
        self.integer_rmp_solve_time = perf_counter() - integer_started
        if model.getNSols() == 0:
            return None

        assignments = []
        selected = {}
        for employee in inst.employees:
            selected_index = next(
                index
                for index in range(len(self.patterns[employee]))
                if model.getVal(chosen[employee, index]) > 0.5
            )
            selected[employee] = self.patterns[employee][selected_index]
            for day, date in enumerate(inst.dates):
                assignments.append(
                    {
                        "date": date,
                        "employee": employee,
                        "shift": selected[employee].shifts_by_day[day] or "休日",
                    }
                )
        staffing = []
        for day, date in enumerate(inst.dates):
            for shift in inst.shifts:
                assigned_count = sum(
                    selected[employee].works(day, shift) for employee in inst.employees
                )
                staffing.append(
                    {
                        "date": date,
                        "shift": shift,
                        "assigned": assigned_count,
                        "minimum": inst.min_staff[date][shift],
                        "maximum": inst.max_staff[date][shift],
                        "shortage": model.getVal(shortage[day, shift]),
                        "excess": model.getVal(excess[day, shift]),
                    }
                )
        staffing_penalty = sum(
            row["shortage"] + row["excess"] for row in staffing
        )
        assignment_cost_value = sum(
            self._pattern_assignment_cost(employee, selected[employee])
            for employee in inst.employees
        )
        return {
            "status": str(model.getStatus()),
            "objective": model.getObjVal(),
            "staffing_penalty": staffing_penalty,
            "assignment_cost": assignment_cost_value,
            "solve_time_seconds": self.integer_rmp_solve_time,
            "assignments": assignments,
            "staffing": staffing,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", type=Path)
    parser.add_argument("--output", type=Path, default=Path("data/output/column_generation.xlsx"))
    parser.add_argument("--time-limit", type=float, default=None)
    parser.add_argument("--max-iterations", type=int, default=200)
    args = parser.parse_args()

    instance = SchedulingInstance.from_json(args.instance)
    solver = ColumnGenerationSolver(
        instance,
        max_iterations=args.max_iterations,
    )
    _, _, iterations = solver.generate()
    print(
        "列生成は収束しました。生成済み列の整数RMPを解いています...",
        flush=True,
    )
    result = solver.solve_integer_restricted_master(args.time_limit)
    if result is None:
        print("生成済み列による整数RMPに実行可能解がありません。")
        return
    path = write_excel_report(instance, result, args.output)
    print(f"列生成反復回数: {iterations}")
    print(f"生成列数: {sum(len(patterns) for patterns in solver.patterns.values())}")
    print(f"整数RMP目的関数（不足＋超過＋割当コスト）: {result['objective']:.6f}")
    print(f"不足・超過ペナルティ: {result['staffing_penalty']:.2f}")
    print(f"従業員割当コスト: {result['assignment_cost']:.6f}")
    print(
        "求解時間合計: "
        f"RMP LP={solver.rmp_solve_time:.3f}秒, "
        f"SP合計={solver.pricing_solve_time:.3f}秒 "
        f"(初期列生成含む), "
        f"整数RMP={solver.integer_rmp_solve_time:.3f}秒, "
        f"列生成全体={solver.generation_total_time:.3f}秒"
    )
    print(f"Excel出力: {path}")


if __name__ == "__main__":
    main()
