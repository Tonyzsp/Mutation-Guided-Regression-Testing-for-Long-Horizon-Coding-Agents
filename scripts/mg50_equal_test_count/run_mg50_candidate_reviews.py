"""Run resumable, method-blind C1 correctness reviews for the MG-50 expansion."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127/mg_50"
GEN_ROOT = OUT / "generation_calls_v2"
PACKAGE_ROOT = ROOT / "data/checkpoints/checkpoint_packages_rq1_full_36x1"
STUDY_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_expansion_study_budget.json"
WAVE2_STUDY_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave2_study_budget.json"
REVIEW_SCRIPT = ROOT / "scripts/review_generated_candidates.py"


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def status_for(task: str, generation_dir: Path, selected: set[str] | None) -> dict[str, Any]:
    response_path = generation_dir / "candidate_response.json"
    review_path = generation_dir / "correctness_review.json"
    run_path = generation_dir / "correctness_review_run.json"
    attempt_names = (
        "correctness_review_prompt.md",
        "correctness_review_events.jsonl",
        "correctness_review_stderr.log",
    )
    existing_run = read_json(run_path) if run_path.is_file() else None
    if existing_run:
        return {
            "task_id": task,
            "status": existing_run.get("status", "unknown"),
            "candidate_count": existing_run.get("candidate_count", 0),
            "call_count": existing_run.get("call_count", 0),
            "token_usage": existing_run.get("token_usage"),
            "review_path": str(review_path.relative_to(ROOT).as_posix()) if review_path.is_file() else None,
            "review_run_path": str(run_path.relative_to(ROOT).as_posix()),
        }
    if any((generation_dir / name).exists() for name in attempt_names):
        return {
            "task_id": task,
            "status": "incomplete_attempt_no_retry",
            "candidate_count": None,
            "call_count": None,
            "detail": "Review attempt artifacts exist without a completed run record; no automatic retry.",
        }
    if not response_path.is_file():
        return {
            "task_id": task,
            "status": "generation_response_unavailable",
            "candidate_count": None,
            "call_count": 0,
        }
    candidate_count = len(read_json(response_path).get("tests", []))
    if selected is not None and task not in selected:
        return {
            "task_id": task,
            "status": "not_selected",
            "candidate_count": candidate_count,
            "call_count": 0,
        }
    command = [
        sys.executable,
        str(REVIEW_SCRIPT),
        "--package", str(PACKAGE_ROOT / task / "C1"),
        "--generation-dir", str(generation_dir),
        "--model", "gpt-6-luna",
        "--reasoning-effort", "medium",
        "--study-budget-config", str(STUDY_BUDGET),
        "--timeout-seconds", "900",
    ]
    result = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    run = read_json(run_path) if run_path.is_file() else None
    record = {
        "task_id": task,
        "status": (run or {}).get("status", "failed_before_review_run_record"),
        "candidate_count": candidate_count,
        "call_count": (run or {}).get("call_count", 0),
        "token_usage": (run or {}).get("token_usage"),
        "exit_code": result.returncode,
        "review_path": str(review_path.relative_to(ROOT).as_posix()) if review_path.is_file() else None,
        "review_run_path": str(run_path.relative_to(ROOT).as_posix()) if run_path.is_file() else None,
        "stdout_tail": result.stdout[-1000:],
        "stderr_tail": result.stderr[-1000:],
    }
    return record


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--task", action="append", help="Limit to selected task IDs; may be repeated")
    parser.add_argument("--wave2", action="store_true", help="Review supplemental wave-2 candidates with the wave-2 locked budget.")
    args = parser.parse_args()
    selected = set(args.task) if args.task else None
    gen_root = OUT / ("generation_calls_v3" if args.wave2 else "generation_calls_v2")
    study_budget = WAVE2_STUDY_BUDGET if args.wave2 else STUDY_BUDGET
    tasks = sorted(path.name for path in gen_root.iterdir() if path.is_dir())
    unknown = sorted((selected or set()) - set(tasks))
    if unknown:
        raise SystemExit(f"unknown MG-50 generation tasks: {unknown}")
    log_path = OUT / ("candidate_review_batch_wave2.jsonl" if args.wave2 else "candidate_review_batch.jsonl")
    summary_path = OUT / ("candidate_review_summary_wave2.json" if args.wave2 else "candidate_review_summary.json")
    records: list[dict[str, Any]] = []
    for index, task in enumerate(tasks, 1):
        generation_dir = gen_root / task / ("02" if args.wave2 else "01")
        if not generation_dir.is_dir():
            continue
        previous_budget = STUDY_BUDGET
        try:
            globals()["STUDY_BUDGET"] = study_budget
            record = status_for(task, generation_dir, selected)
        finally:
            globals()["STUDY_BUDGET"] = previous_budget
        records.append(record)
        with log_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        summary = {
            "format": "rq1-equal-test-count-mg50-candidate-review-summary/v1",
            "scope": "C1-only, method-blind specification review; no mutant IDs or diffs in reviewer prompt.",
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            "records": records,
            "candidate_count": sum(int(row.get("candidate_count") or 0) for row in records),
            "completed_review_calls": sum(int(row.get("call_count") or 0) for row in records),
            "task_count": len(records),
        }
        write_json(summary_path, summary)
        print(json.dumps({"index": index, **record}, ensure_ascii=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
