"""シフトスケジューリングの分枝価格法。"""

from __future__ import annotations

import argparse
import random
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Any

from column_generation import ColumnGenerationSolver, NoFeasibleColumnError, Pattern
from shift_scheduling import SchedulingInstance, write_excel_report


@dataclass
class SearchNode:
    """分枝固定、親から引き継ぐ列、ノードIDを保持する。"""

    node_id: int
    fixed_values: dict[tuple[str, int, str], int] = field(default_factory=dict)
    patterns: dict[str, list[Pattern]] = field(default_factory=dict)
    depth: int = 0


class BranchAndPriceSolver:
    """x変数の0/1分枝と各ノードでの列生成を行う。"""

    def __init__(
        self,
        instance: SchedulingInstance,
        reduced_cost_tolerance: float = 1e-6,
        integrality_tolerance: float = 1e-6,
        max_column_iterations: int = 500,
        max_nodes: int = 10000,
        random_seed: int = 0,
    ):
        self.instance = instance
        self.reduced_cost_tolerance = reduced_cost_tolerance
        self.integrality_tolerance = integrality_tolerance
        self.max_column_iterations = max_column_iterations
        self.max_nodes = max_nodes
        self.random = random.Random(random_seed)

    def _fractional_assignments(
        self, solver: ColumnGenerationSolver
    ) -> tuple[dict[tuple[str, int, str], float], list[tuple[str, int, str]]]:
        values: dict[tuple[str, int, str], float] = {}
        fractional = []
        for employee in self.instance.employees:
            for day in range(len(self.instance.dates)):
                for shift in self.instance.shifts:
                    value = sum(
                        weight * pattern.works(day, shift)
                        for pattern, weight in solver.last_lambda_values[employee]
                    )
                    values[employee, day, shift] = value
                    if (
                        self.integrality_tolerance < value
                        < 1.0 - self.integrality_tolerance
                    ):
                        fractional.append((employee, day, shift))
        return values, fractional

    def _result_from_integer_x(
        self, x_values: dict[tuple[str, int, str], float], status: str
    ) -> dict[str, Any]:
        inst = self.instance
        assignments = []
        for day, date in enumerate(inst.dates):
            for employee in inst.employees:
                shift = next(
                    (
                        candidate
                        for candidate in inst.shifts
                        if x_values[employee, day, candidate] > 0.5
                    ),
                    "休日",
                )
                assignments.append(
                    {"date": date, "employee": employee, "shift": shift}
                )

        staffing = []
        assignment_cost = sum(
            inst.assignment_cost(employee, day, shift)
            * x_values[employee, day, shift]
            for employee in inst.employees
            for day in range(len(inst.dates))
            for shift in inst.shifts
        )
        staffing_penalty = 0.0
        objective = assignment_cost
        for day, date in enumerate(inst.dates):
            for shift in inst.shifts:
                assigned = sum(
                    x_values[employee, day, shift] for employee in inst.employees
                )
                shortage = max(0.0, inst.min_staff[date][shift] - assigned)
                excess = max(0.0, assigned - inst.max_staff[date][shift])
                objective += shortage + excess
                staffing_penalty += shortage + excess
                staffing.append(
                    {
                        "date": date,
                        "shift": shift,
                        "assigned": round(assigned),
                        "minimum": inst.min_staff[date][shift],
                        "maximum": inst.max_staff[date][shift],
                        "shortage": shortage,
                        "excess": excess,
                    }
                )
        return {
            "status": status,
            "objective": objective,
            "staffing_penalty": staffing_penalty,
            "assignment_cost": assignment_cost,
            "solve_time_seconds": 0.0,
            "assignments": assignments,
            "staffing": staffing,
        }

    def _pattern_assignment_cost(self, employee: str, pattern: Pattern) -> float:
        return sum(
            self.instance.assignment_cost(employee, day, shift)
            for day, shift in enumerate(pattern.shifts_by_day)
            if shift is not None
        )

    def _greedy_incumbent(self, solver: ColumnGenerationSolver) -> dict[str, Any]:
        """生成済み列を選択し、局所改善で高速な実行可能上界を作る。"""
        started = perf_counter()
        inst = self.instance
        counts = {
            (day, shift): 0
            for day in range(len(inst.dates))
            for shift in inst.shifts
        }
        selected: dict[str, Pattern] = {}

        def penalty() -> float:
            total = 0.0
            for day, date in enumerate(inst.dates):
                for shift in inst.shifts:
                    assigned = counts[day, shift]
                    total += max(0, inst.min_staff[date][shift] - assigned)
                    total += max(0, assigned - inst.max_staff[date][shift])
            return total

        def change_counts(pattern: Pattern, amount: int) -> None:
            for day in range(len(inst.dates)):
                for shift in inst.shifts:
                    counts[day, shift] += amount * pattern.works(day, shift)

        # 列候補の少ない従業員から先に選び、人数不足を減らす列を選ぶ。
        employee_order = sorted(inst.employees, key=lambda employee: len(solver.patterns[employee]))
        for employee in employee_order:
            best_pattern = None
            best_penalty = float("inf")
            for pattern in solver.patterns[employee]:
                change_counts(pattern, 1)
                candidate_penalty = penalty()
                change_counts(pattern, -1)
                candidate_objective = (
                    candidate_penalty
                    + sum(
                        self._pattern_assignment_cost(worker, chosen_pattern)
                        for worker, chosen_pattern in selected.items()
                    )
                    + self._pattern_assignment_cost(employee, pattern)
                )
                if candidate_objective < best_penalty:
                    best_pattern = pattern
                    best_penalty = candidate_objective
            if best_pattern is None:
                raise RuntimeError(f"{employee} の候補列がありません。")
            selected[employee] = best_pattern
            change_counts(best_pattern, 1)

        # 1人ずつ列を入れ替え、人数不足・超過を減らす。
        for _ in range(4):
            improved = False
            for employee in inst.employees:
                current = selected[employee]
                change_counts(current, -1)
                best_pattern = current
                change_counts(current, 1)
                selected_cost_without_current = sum(
                    self._pattern_assignment_cost(worker, chosen_pattern)
                    for worker, chosen_pattern in selected.items()
                    if worker != employee
                )
                best_penalty = (
                    penalty()
                    + selected_cost_without_current
                    + self._pattern_assignment_cost(employee, current)
                )
                change_counts(current, -1)
                for pattern in solver.patterns[employee]:
                    change_counts(pattern, 1)
                    candidate_penalty = (
                        penalty()
                        + selected_cost_without_current
                        + self._pattern_assignment_cost(employee, pattern)
                    )
                    change_counts(pattern, -1)
                    if candidate_penalty < best_penalty - 1e-9:
                        best_pattern = pattern
                        best_penalty = candidate_penalty
                selected[employee] = best_pattern
                change_counts(best_pattern, 1)
                improved = improved or best_pattern != current
            if not improved:
                break

        assignments = []
        for day, date in enumerate(inst.dates):
            for employee in inst.employees:
                shift = selected[employee].shifts_by_day[day] or "休日"
                assignments.append({"date": date, "employee": employee, "shift": shift})
        staffing = []
        total_penalty = sum(
            self._pattern_assignment_cost(employee, pattern)
            for employee, pattern in selected.items()
        )
        for day, date in enumerate(inst.dates):
            for shift in inst.shifts:
                assigned = counts[day, shift]
                shortage = max(0, inst.min_staff[date][shift] - assigned)
                excess = max(0, assigned - inst.max_staff[date][shift])
                total_penalty += shortage + excess
                staffing.append(
                    {
                        "date": date,
                        "shift": shift,
                        "assigned": assigned,
                        "minimum": inst.min_staff[date][shift],
                        "maximum": inst.max_staff[date][shift],
                        "shortage": shortage,
                        "excess": excess,
                    }
                )
        return {
            "status": "incumbent",
            "objective": total_penalty,
            "staffing_penalty": total_penalty
            - sum(
                self._pattern_assignment_cost(employee, pattern)
                for employee, pattern in selected.items()
            ),
            "assignment_cost": sum(
                self._pattern_assignment_cost(employee, pattern)
                for employee, pattern in selected.items()
            ),
            "solve_time_seconds": perf_counter() - started,
            "assignments": assignments,
            "staffing": staffing,
        }

    def solve(self, time_limit: float | None = None) -> dict[str, Any]:
        """未探索ノードがなくなるまで分枝価格法を実行する。"""
        started = perf_counter()
        next_node_id = 1
        queue = [SearchNode(node_id=0)]
        incumbent: dict[str, Any] | None = None
        processed_nodes = 0
        pruned_nodes = 0
        status = "optimal"

        while queue:
            if time_limit is not None and perf_counter() - started >= time_limit:
                status = "time_limit"
                break
            if processed_nodes >= self.max_nodes:
                status = "node_limit"
                break

            node = queue.pop()
            processed_nodes += 1
            node_started = perf_counter()
            upper_bound_text = "なし" if incumbent is None else f"{incumbent['objective']:.6g}"
            print(
                f"ノード {node.node_id} (深さ {node.depth}) を処理中: "
                f"未探索={len(queue)}, 上界={upper_bound_text}",
                flush=True,
            )
            node_solver = ColumnGenerationSolver(
                self.instance,
                reduced_cost_tolerance=self.reduced_cost_tolerance,
                max_iterations=self.max_column_iterations,
                fixed_values=node.fixed_values,
                initial_patterns=node.patterns,
                verbose=True,
                initial_progress=node.node_id == 0,
            )
            try:
                node_solver.generate()
            except NoFeasibleColumnError:
                pruned_nodes += 1
                print(f"  ノード {node.node_id}: 分枝固定を満たす列がなく枝刈り", flush=True)
                continue

            # rootの生成列から、探索開始時の実行可能解（上界）を構成する。
            if node.node_id == 0 and incumbent is None:
                incumbent = self._greedy_incumbent(node_solver)
                print(
                    f"  初期上界を設定: {incumbent['objective']:.6g} "
                    f"(構成時間={incumbent['solve_time_seconds']:.3f}秒)",
                    flush=True,
                )

            lower_bound = node_solver.last_lp_objective
            if incumbent is not None and lower_bound >= incumbent["objective"] - self.reduced_cost_tolerance:
                pruned_nodes += 1
                print(
                    f"  ノード {node.node_id}: 下界={lower_bound:.6g} "
                    f">= 暫定値={incumbent['objective']:.6g} のため枝刈り",
                    flush=True,
                )
                continue

            x_values, fractional = self._fractional_assignments(node_solver)
            if not fractional:
                integer_result = self._result_from_integer_x(x_values, "feasible")
                if incumbent is None or integer_result["objective"] < incumbent["objective"]:
                    incumbent = integer_result
                    print(f"  暫定解を更新: objective={incumbent['objective']:.6g}", flush=True)
                continue

            closest_distance = min(
                abs(x_values[key] - 0.5) for key in fractional
            )
            closest_candidates = [
                key
                for key in fractional
                if abs(abs(x_values[key] - 0.5) - closest_distance) <= 1e-12
            ]
            employee, day, shift = self.random.choice(closest_candidates)
            upper_bound_text = "なし" if incumbent is None else f"{incumbent['objective']:.6g}"
            print(
                f"  下界={lower_bound:.6g}, 分枝: "
                f"上界={upper_bound_text}, "
                f"x[{employee},{self.instance.dates[day]},{shift}]="
                f"{x_values[employee, day, shift]:.6g} = 0 / 1",
                flush=True,
            )
            for value in (0, 1):
                child_fixes = dict(node.fixed_values)
                child_fixes[employee, day, shift] = value
                child_patterns = {
                    worker: list(patterns)
                    for worker, patterns in node_solver.patterns.items()
                }
                queue.append(
                    SearchNode(
                        node_id=next_node_id,
                        fixed_values=child_fixes,
                        patterns=child_patterns,
                        depth=node.depth + 1,
                    )
                )
                next_node_id += 1

            print(f"  ノード時間={perf_counter() - node_started:.3f}秒", flush=True)

        elapsed = perf_counter() - started
        if incumbent is None:
            return {
                "status": "infeasible" if not queue else status,
                "objective": None,
                "solve_time_seconds": elapsed,
                "processed_nodes": processed_nodes,
                "pruned_nodes": pruned_nodes,
                "remaining_nodes": len(queue),
                "result": None,
            }

        incumbent["status"] = status
        incumbent["solve_time_seconds"] = elapsed
        return {
            "status": status,
            "objective": incumbent["objective"],
            "solve_time_seconds": elapsed,
            "processed_nodes": processed_nodes,
            "pruned_nodes": pruned_nodes,
            "remaining_nodes": len(queue),
            "result": incumbent,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", type=Path)
    parser.add_argument(
        "--output", type=Path, default=Path("data/output/branch_and_price.xlsx")
    )
    parser.add_argument("--time-limit", type=float, default=None)
    parser.add_argument("--max-nodes", type=int, default=10000)
    parser.add_argument("--max-column-iterations", type=int, default=500)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    instance = SchedulingInstance.from_json(args.instance)
    outcome = BranchAndPriceSolver(
        instance,
        max_nodes=args.max_nodes,
        max_column_iterations=args.max_column_iterations,
        random_seed=args.seed,
    ).solve(args.time_limit)
    print(
        f"終了状態={outcome['status']}, ノード={outcome['processed_nodes']}, "
        f"枝刈り={outcome['pruned_nodes']}, 残り={outcome['remaining_nodes']}, "
        f"時間={outcome['solve_time_seconds']:.3f}秒"
    )
    if outcome["result"] is None:
        print("実行可能な整数スケジュールは見つかりませんでした。")
        return
    path = write_excel_report(instance, outcome["result"], args.output)
    print(f"目的関数（不足＋超過）={outcome['objective']:.2f}")
    print(f"Excel出力: {path}")


if __name__ == "__main__":
    main()
