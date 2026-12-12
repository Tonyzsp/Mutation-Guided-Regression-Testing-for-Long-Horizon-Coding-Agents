from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127/mg_50"
GEN_ROOT = OUT / "generation_calls_v4"
REVALIDATION_ROOT = ROOT / "artifacts/results/mg50w3v"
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


def decode_validation(generation_dir: Path) -> tuple[int, int, list[dict[str, Any]]]:
    path = generation_dir / "validation.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.is_file() else []
    return sum(row.get("status") == "retained" for row in rows), sum(row.get("status") == "rejected" for row in rows), rows


def validate_task(task: str) -> dict[str, Any]:
    source_dir = GEN_ROOT / task / "03"
    generation_dir = REVALIDATION_ROOT / task / "03"
    response_path = source_dir / "candidate_response.json"
    response = read_json(response_path)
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
        raise FileNotFoundError(f"{task}: completed method-blind correctness review is required")
    review_run = read_json(review_run_path)
    if review_run.get("status") != "complete":
        raise ValueError(f"{task}: candidate correctness review did not complete")
    frozen_path = generation_dir / "frozen_test_suite.json"
    validation_path = generation_dir / "validation.jsonl"
    if frozen_path.is_file():
        retained, rejected, rows = decode_validation(generation_dir)
        return {"task_id": task, "status": "already_frozen", "candidate_count": candidate_count, "retained_count": retained, "rejected_count": rejected, "validation_path": str(validation_path.relative_to(ROOT).as_posix()), "frozen_manifest_path": str(frozen_path.relative_to(ROOT).as_posix()), "rejections": [{"candidate_path": row.get("candidate_path"), "reason": row.get("rejection_reason")} for row in rows if row.get("status") == "rejected"]}
    if any((generation_dir / name).exists() for name in ("validation.jsonl", "base-suite.stdout.log", "frozen_test_suite.json")):
        return {"task_id": task, "status": "incomplete_validation_no_retry", "candidate_count": candidate_count, "detail": "Validation artifacts exist without a frozen suite; do not rerun automatically."}

    reference_path = RECOVERY_ROOT / task / "C1/mutation_guided_composite_v2/frozen_test_suite.json"
    reference = read_json(reference_path)
    metadata = reference.get("metadata", {})
    package_root = (PACKAGE_ROOT / task / "C1").resolve(strict=True)
    package = read_json(package_root / "package.json")
    runtime_manifest_path = Path(metadata["runtime_manifest_path"]).resolve(strict=True)
    runtime_dir = runtime_manifest_path.parent
    runtime = read_json(runtime_manifest_path)
    if runtime.get("task_id") != task or runtime.get("checkpoint_id") != "C1" or runtime.get("docker_image") != PINNED_IMAGE:
        raise ValueError(f"{task}: C1 runtime does not use the pinned Docker image")
    if runtime.get("workspace_revision") != package.get("workspace_revision") or runtime.get("base_tests_sha256") != package.get("base_tests_sha256"):
        raise ValueError(f"{task}: runtime source or legal base tests differ from the C1 package")
    baseline_audit = ROOT / metadata.get("baseline_audit_path", "")
    if not baseline_audit.is_file():
        baseline_audit = BASE_AUDIT_FALLBACK
    if hashlib_sha256(baseline_audit) != metadata.get("baseline_audit_sha256"):
        raise ValueError(f"{task}: C1 baseline audit hash differs from the frozen runtime metadata")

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
        "target_mutant_rejected_or_failed": sum(row.get("status") == "rejected" and row.get("correctness_review", {}).get("verdict") == "correct" for row in rows),
        "rejections": [{"candidate_path": row.get("candidate_path"), "reason": row.get("rejection_reason")} for row in rows if row.get("status") == "rejected"],
        "validation_path": str(validation_path.relative_to(ROOT).as_posix()) if validation_path.is_file() else None,
        "frozen_manifest_path": str(frozen_path.relative_to(ROOT).as_posix()) if frozen_path.is_file() else None,
        "stdout_tail": result.stdout[-1000:],
        "stderr_tail": result.stderr[-1000:],
    }


def hashlib_sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> int:
    tasks = sorted(path.parents[1].name for path in GEN_ROOT.glob("*/03/candidate_response.json") if path.is_file() and read_json(path).get("tests"))
    records = []
    for index, task in enumerate(tasks, 1):
        print(f"[wave 3 validation {index}/{len(tasks)}] {task}", flush=True)
        generation_dir = REVALIDATION_ROOT / task / "03"
        try:
            record = validate_task(task)
        except Exception as error:
            record = {"task_id": task, "status": "coordinator_error", "error": f"{type(error).__name__}: {error}"}
        records.append(record)
        summary = {
            "format": "rq1-equal-test-count-mg50-validation-summary/v1",
            "wave": 3,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            "validation_protocol": "C1 candidate plus complete legal base three runs; each correctness-approved MG candidate gets three exact-diff target-mutant runs.",
            "task_count": len(records),
            "candidate_count": sum(int(row.get("candidate_count") or 0) for row in records),
            "retained_count": sum(int(row.get("retained_count") or 0) for row in records),
            "rejected_count": sum(int(row.get("rejected_count") or 0) for row in records),
            "status_counts": dict(Counter(row.get("status") for row in records)),
            "records": records,
        }
        write_json(OUT / "validation_summary_wave3_partial.json", summary)
        print(json.dumps({"task_id": task, "status": record.get("status"), "retained": record.get("retained_count"), "rejected": record.get("rejected_count"), "reasons": record.get("rejections", [])}, ensure_ascii=True), flush=True)
    if not records:
        records = []
    summary = {
        "format": "rq1-equal-test-count-mg50-validation-summary/v1",
        "wave": 3,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "validation_protocol": "C1 candidate plus complete legal base three runs; each correctness-approved MG candidate gets three exact-diff target-mutant runs.",
        "task_count": len(records),
        "candidate_count": sum(int(row.get("candidate_count") or 0) for row in records),
        "retained_count": sum(int(row.get("retained_count") or 0) for row in records),
        "rejected_count": sum(int(row.get("rejected_count") or 0) for row in records),
        "status_counts": dict(Counter(row.get("status") for row in records)),
        "records": records,
    }
    write_json(OUT / "validation_summary_wave3.json", summary)
    print(json.dumps({key: summary[key] for key in ("candidate_count", "retained_count", "rejected_count", "status_counts")}, ensure_ascii=True))
    return 0 if summary["status_counts"].get("coordinator_error", 0) == 0 and summary["status_counts"].get("failed_or_incomplete", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
