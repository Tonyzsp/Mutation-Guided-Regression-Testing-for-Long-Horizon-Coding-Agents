from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127/mg_50"
GEN_ROOT = OUT / "generation_calls_v4"
PACKAGE_ROOT = ROOT / "data/checkpoints/checkpoint_packages_rq1_full_36x1"
STUDY_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave3_study_budget.json"
REVIEW_SCRIPT = ROOT / "scripts/review_generated_candidates.py"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    records = []
    for generation_dir in sorted(GEN_ROOT.glob("*/03")):
        task = generation_dir.parent.name
        response_path = generation_dir / "candidate_response.json"
        if not response_path.is_file():
            records.append({"task_id": task, "status": "generation_response_unavailable", "candidate_count": None, "call_count": 0})
            continue
        candidate_count = len(read_json(response_path).get("tests", []))
        review_path = generation_dir / "correctness_review.json"
        run_path = generation_dir / "correctness_review_run.json"
        if not candidate_count:
            record = {"task_id": task, "status": "no_candidates", "candidate_count": 0, "call_count": 0}
        elif run_path.is_file():
            run = read_json(run_path)
            record = {"task_id": task, "status": run.get("status", "unknown"), "candidate_count": candidate_count, "call_count": run.get("call_count", 0), "review_path": str(review_path.relative_to(ROOT).as_posix()) if review_path.is_file() else None, "review_run_path": str(run_path.relative_to(ROOT).as_posix())}
        elif any((generation_dir / name).exists() for name in ("correctness_review_prompt.md", "correctness_review_events.jsonl", "correctness_review_stderr.log")):
            record = {"task_id": task, "status": "incomplete_attempt_no_retry", "candidate_count": candidate_count, "call_count": 0}
        else:
            command = [
                sys.executable, str(REVIEW_SCRIPT),
                "--package", str(PACKAGE_ROOT / task / "C1"),
                "--generation-dir", str(generation_dir),
                "--model", "gpt-6-luna",
                "--reasoning-effort", "medium",
                "--study-budget-config", str(STUDY_BUDGET),
                "--timeout-seconds", "900",
            ]
            try:
                result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=960)
                stdout, stderr, exit_code = result.stdout, result.stderr, result.returncode
            except subprocess.TimeoutExpired as error:
                stdout = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
                stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
                exit_code = None
            run = read_json(run_path) if run_path.is_file() else {}
            record = {
                "task_id": task,
                "status": run.get("status", "failed_before_review_run_record"),
                "candidate_count": candidate_count,
                "call_count": run.get("call_count", 0),
                "token_usage": run.get("token_usage"),
                "exit_code": exit_code,
                "review_path": str(review_path.relative_to(ROOT).as_posix()) if review_path.is_file() else None,
                "review_run_path": str(run_path.relative_to(ROOT).as_posix()) if run_path.is_file() else None,
                "stdout_tail": stdout[-1000:],
                "stderr_tail": stderr[-1000:],
            }
        records.append(record)
        write_json(OUT / "candidate_review_summary_wave3_partial.json", {
            "format": "rq1-equal-test-count-mg50-candidate-review-summary/v1",
            "wave": 3,
            "scope": "C1-only, method-blind correctness review; no mutant IDs or diffs are exposed to the reviewer.",
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            "records": records,
            "candidate_count": sum(int(row.get("candidate_count") or 0) for row in records),
            "completed_review_calls": sum(int(row.get("call_count") or 0) for row in records),
            "task_count": len(records),
        })
        print(json.dumps(record, ensure_ascii=True), flush=True)
    summary_path = OUT / "candidate_review_summary_wave3.json"
    summary = read_json(OUT / "candidate_review_summary_wave3_partial.json")
    summary["updated_at_utc"] = datetime.now(timezone.utc).isoformat()
    write_json(summary_path, summary)
    print(json.dumps({key: summary[key] for key in ("candidate_count", "completed_review_calls", "task_count")}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
