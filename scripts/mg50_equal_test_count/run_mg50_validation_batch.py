"""Run strict C1 and three-repeat target-mutant validation for MG-50 candidates."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127/mg_50"
GEN_ROOT = OUT / "generation_calls_v2"
REVALIDATION_ROOT = OUT / "revalidation_exact_diff_v2"
WAVE2_REVALIDATION_ROOT = OUT / "revalidation_exact_diff_wave2"
GENERATION_SLOT = "01"
VALIDATION_SLOT = "01"
PACKAGE_ROOT = ROOT / "data/checkpoints/checkpoint_packages_rq1_full_36x1"
RECOVERY_ROOT = ROOT / "artifacts/results/rq1_recovery_v2"
BASE_AUDIT_FALLBACK = ROOT / "artifacts/results/rq1_full_36x1/c1_base_audit_current_sanitized_20261116/c1_base_suite_audit.json"
VALIDATOR = ROOT / "scripts/validate_and_freeze_tests.py"
PINNED_IMAGE = "rq1-b-tools:python312"
REPEATS = 3
TIMEOUT = 900


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def decode_validation(generation_dir: Path) -> tuple[int, int, list[dict[str, Any]]]:
    path = generation_dir / "validation.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.is_file() else []
    return (
        sum(row.get("status") == "retained" for row in rows),
        sum(row.get("status") == "rejected" for row in rows),
        rows,
    )


def validate_task(task: str) -> dict[str, Any]:
    source_dir = GEN_ROOT / task / GENERATION_SLOT
    generation_dir = REVALIDATION_ROOT / task / VALIDATION_SLOT
    response = read_json(source_dir / "candidate_response.json")
    candidates = response.get("tests", [])
    candidate_count = len(candidates)
    if candidate_count == 0:
        return {"task_id": task, "status": "no_candidates", "candidate_count": 0, "retained_count": 0, "rejected_count": 0}
    generation_dir.mkdir(parents=True, exist_ok=True)
    copy_names = (
        "candidate_response.json", "generation_run.json", "input_manifest.json",
        "eligible_mutants.json", "mutant_triage.json", "prompt_archive.md",
        "package_audit.txt", "generation_attempts.jsonl", "correctness_review.json",
        "correctness_review_run.json", "correctness_review_prompt.md",
        "correctness_review_events.jsonl", "correctness_review_stderr.log",
        "opportunity_brief.md",
    )
    for name in copy_names:
        src = source_dir / name
        if src.is_file() and not (generation_dir / name).exists():
            shutil.copy2(src, generation_dir / name)
    review_path = generation_dir / "correctness_review.json"
    review_run_path = generation_dir / "correctness_review_run.json"
    if not review_path.is_file() or not review_run_path.is_file():
        raise FileNotFoundError(f"{task}: completed correctness review is required before C1 validation")
    review_run = read_json(review_run_path)
    if candidate_count and review_run.get("status") != "complete":
        raise ValueError(f"{task}: candidate correctness review is not complete")
    frozen_path = generation_dir / "frozen_test_suite.json"
    validation_path = generation_dir / "validation.jsonl"
    if frozen_path.is_file():
        retained, rejected, rows = decode_validation(generation_dir)
        return {
            "task_id": task,
            "status": "already_frozen",
            "candidate_count": candidate_count,
            "retained_count": retained,
            "rejected_count": rejected,
            "validation_path": str(validation_path.relative_to(ROOT).as_posix()),
            "frozen_manifest_path": str(frozen_path.relative_to(ROOT).as_posix()),
            "rejections": [{"candidate_path": row.get("candidate_path"), "reason": row.get("rejection_reason")} for row in rows if row.get("status") == "rejected"],
        }
    if any((generation_dir / name).exists() for name in ("validation.jsonl", "base-suite.stdout.log", "frozen_test_suite.json")):
        return {
            "task_id": task,
            "status": "incomplete_validation_no_retry",
            "candidate_count": candidate_count,
            "detail": "Validation artifacts exist without a frozen suite; inspect logs before any rerun.",
        }

    reference = read_json(RECOVERY_ROOT / task / "C1/mutation_guided_composite_v2/frozen_test_suite.json")
    metadata = reference.get("metadata", {})
    package_root = (PACKAGE_ROOT / task / "C1").resolve(strict=True)
    package = read_json(package_root / "package.json")
    runtime_manifest_path = Path(metadata["runtime_manifest_path"]).resolve(strict=True)
    runtime_dir = runtime_manifest_path.parent
    runtime = read_json(runtime_manifest_path)
    if runtime.get("task_id") != task or runtime.get("checkpoint_id") != "C1" or runtime.get("docker_image") != PINNED_IMAGE:
        raise ValueError(f"{task}: frozen MG runtime is not the pinned C1 runtime")
    if runtime.get("workspace_revision") != package.get("workspace_revision") or runtime.get("base_tests_sha256") != package.get("base_tests_sha256"):
        raise ValueError(f"{task}: MG runtime source or base-test hash differs from C1 package")
    baseline_audit = ROOT / metadata.get("baseline_audit_path", "")
    if not baseline_audit.is_file():
        baseline_audit = BASE_AUDIT_FALLBACK
    if sha256(baseline_audit) != metadata.get("baseline_audit_sha256"):
        raise ValueError(f"{task}: locked C1 base audit hash mismatch")

    command = [
        sys.executable, str(VALIDATOR),
        "--generation-dir", str(generation_dir),
        "--runtime-dir", str(runtime_dir),
        "--correctness-review", str(review_path),
        "--baseline-audit", str(baseline_audit),
        "--repeats", str(REPEATS),
        "--target-repeat-runs", str(REPEATS),
        "--timeout-seconds", str(TIMEOUT),
        "--mutmut-timeout-seconds", str(TIMEOUT),
        "--guided-direct-diff-validation",
    ]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    (generation_dir / "mg50_validation.stdout.log").write_text(result.stdout, encoding="utf-8")
    (generation_dir / "mg50_validation.stderr.log").write_text(result.stderr, encoding="utf-8")
    retained, rejected, rows = decode_validation(generation_dir)
    frozen = read_json(frozen_path) if frozen_path.is_file() else None
    return {
        "task_id": task,
        "status": "complete" if frozen and result.returncode == 0 else "failed_or_incomplete",
        "exit_code": result.returncode,
        "candidate_count": candidate_count,
        "retained_count": retained,
        "rejected_count": rejected,
        "target_mutant_rejected_or_failed": sum(
            row.get("status") == "rejected" and row.get("correctness_review", {}).get("verdict") == "correct"
            for row in rows
        ),
        "rejections": [{"candidate_path": row.get("candidate_path"), "reason": row.get("rejection_reason")} for row in rows if row.get("status") == "rejected"],
        "validation_path": str((generation_dir / "validation.jsonl").relative_to(ROOT).as_posix()) if validation_path.is_file() else None,
        "frozen_manifest_path": str(frozen_path.relative_to(ROOT).as_posix()) if frozen_path.is_file() else None,
        "stdout_tail": result.stdout[-1000:],
        "stderr_tail": result.stderr[-1000:],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", action="append", help="Limit to tasks; may be repeated")
    parser.add_argument("--wave2", action="store_true", help="Validate supplemental wave-2 candidates in a fresh archival directory.")
    args = parser.parse_args()
    global GEN_ROOT, REVALIDATION_ROOT, GENERATION_SLOT, VALIDATION_SLOT
    if args.wave2:
        GEN_ROOT = OUT / "generation_calls_v3"
        REVALIDATION_ROOT = WAVE2_REVALIDATION_ROOT
        GENERATION_SLOT = "02"
        VALIDATION_SLOT = "02"
    tasks = sorted(path.name for path in GEN_ROOT.iterdir() if path.is_dir() and (path / GENERATION_SLOT / "candidate_response.json").is_file())
    if args.task:
        unknown = sorted(set(args.task) - set(tasks))
        if unknown:
            raise SystemExit(f"no candidate response for tasks: {unknown}")
        tasks = [task for task in tasks if task in set(args.task)]
    batch_path = OUT / ("validation_batch_wave2.jsonl" if args.wave2 else "validation_batch.jsonl")
    summary_path = OUT / ("validation_summary_wave2.json" if args.wave2 else "validation_summary.json")
    records: list[dict[str, Any]] = []
    for index, task in enumerate(tasks, 1):
        print(f"[{index}/{len(tasks)}] {task}", flush=True)
        record = validate_task(task)
        records.append(record)
        with batch_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        summary = {
            "format": "rq1-equal-test-count-mg50-validation-summary/v1",
            "validation_protocol": "C1 composite suite three runs with locked baseline-aware checks; each method-blind correct MG candidate gets three target-mutant fresh runs.",
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            "task_count": len(records),
            "candidate_count": sum(int(row.get("candidate_count") or 0) for row in records),
            "retained_count": sum(int(row.get("retained_count") or 0) for row in records),
            "rejected_count": sum(int(row.get("rejected_count") or 0) for row in records),
            "records": records,
        }
        write_json(summary_path, summary)
        print(json.dumps(record, ensure_ascii=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
