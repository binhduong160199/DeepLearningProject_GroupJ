"""Summarize measured fixture benchmark CSV files."""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

DEFAULT_INPUT = Path(__file__).resolve().parent / "results_fixture.csv"


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(percentile * len(ordered)) - 1)
    return ordered[index]


def score(path: Path = DEFAULT_INPUT) -> dict[str, dict[str, object]]:
    with path.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    summary: dict[str, dict[str, object]] = {}
    for variant in sorted({row["variant"] for row in rows}):
        selected = [row for row in rows if row["variant"] == variant]
        latencies = [float(row["latency_ms"]) for row in selected]
        input_tokens = [int(row["model_input_tokens"]) for row in selected if row["model_input_tokens"]]
        output_tokens = [
            int(row["model_output_tokens"]) for row in selected if row["model_output_tokens"]
        ]
        usage_rows = [
            row for row in selected
            if row["model_input_tokens"] and row["model_output_tokens"]
        ]
        summary[variant] = {
            "sample_count": len(selected),
            "task_success_count": sum(int(row["success"]) for row in selected),
            "task_success_rate": (
                sum(int(row["success"]) for row in selected) / len(selected) if selected else None
            ),
            "hard_constraint_violations": sum(
                int(row["hard_constraint_violation"]) for row in selected
            ),
            "unknown_cases": sum(int(row["unknown_present"]) for row in selected),
            "unknown_handling_correct": sum(
                int(row["unknown_handling_correct"]) for row in selected
            ),
            "unknown_handling_rate": (
                sum(int(row["unknown_handling_correct"]) for row in selected)
                / sum(int(row["unknown_present"]) for row in selected)
                if sum(int(row["unknown_present"]) for row in selected)
                else None
            ),
            "latency_median_ms": statistics.median(latencies) if latencies else None,
            "latency_p95_ms": _percentile(latencies, 0.95),
            "model_input_tokens_total": sum(input_tokens) if input_tokens else None,
            "model_input_tokens_median": statistics.median(input_tokens) if input_tokens else None,
            "model_output_tokens_total": sum(output_tokens) if output_tokens else None,
            "model_output_tokens_median": (
                statistics.median(output_tokens) if output_tokens else None
            ),
            "model_usage_missing_count": len(selected) - len(usage_rows),
        }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    args = parser.parse_args()
    print(json.dumps(score(args.input), indent=2))


if __name__ == "__main__":
    main()
