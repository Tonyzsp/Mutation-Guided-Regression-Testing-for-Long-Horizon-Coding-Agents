from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127/mg_50"
PACKAGE_ROOT = ROOT / "data/checkpoints/checkpoint_packages_rq1_full_36x1"
BASE_AUDIT = ROOT / "artifacts/results/rq1_full_36x1/c1_base_audit_current_sanitized_20261116/c1_base_suite_audit.json"
COMPOSITE_ROOT = ROOT / "artifacts/results/rq1_recovery_v2"
TMP = ROOT / "tmp/equal_test_count_50_mg_target_audit"
TIMEOUT_SECONDS = 900
REPEAT_RUNS = 3
IMAGE_ID = "sha256:6e2014630e988cd28a345fb6f42beccac812b2e6ab5c92089e2804a4c9800270"

sys.path.insert(0, str(ROOT / "scripts"))
import validate_and_freeze_tests as validator  # noqa: E402
from run_rq1_later_checkpoint_evaluation import read_json  # noqa: E402


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(validator.filesystem_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(validator.filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with open(validator.filesystem_path(path), "r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def load_mutant_records(path: Path, expected_sha: str, ids: list[str]) -> dict[str, dict[str, Any]]:
    if sha256_file(path) != expected_sha:
        raise ValueError(f"frozen same-checkpoint mutant record-set hash mismatch: {path}")
    wanted = set(ids)
    records = {row["mutant_id"]: row for row in read_jsonl(path) if row.get("mutant_id") in wanted}
    missing = sorted(wanted - set(records))
    if missing:
        raise ValueError(f"target mutant IDs missing from their frozen record set: {missing}")
    invalid = [mid for mid, row in records.items() if row.get("normalized_status") != "survived"]
    if invalid:
        raise ValueError(f"target mutant is not classified as a survivor in its frozen C1 record set: {invalid}")
    return records


def runtime_for(task: str, package: dict[str, Any]) -> tuple[Path, dict[str, Any], Path]:
    frozen_path = COMPOSITE_ROOT / task / "C1/mutation_guided_composite_v2/frozen_test_suite.json"
    frozen = read_json(frozen_path)
    manifest_path = Path(frozen["metadata"]["runtime_manifest_path"])
    if not manifest_path.is_absolute():
        manifest_path = ROOT / manifest_path
    manifest_path = manifest_path.resolve(strict=True)
    runtime = read_json(manifest_path)
    if (
        runtime.get("task_id") != task
        or runtime.get("checkpoint_id") != "C1"
        or runtime.get("docker_image") != "rq1-b-tools:python312"
        or runtime.get("workspace_revision") != package.get("workspace_revision")
        or runtime.get("base_tests_sha256") != package.get("base_tests_sha256")
    ):
        raise ValueError(f"{task}: composite runtime does not match the locked C1 package")
    if not all(Path(mount["source"]).exists() for mount in runtime.get("asset_mounts_read_only", [])):
        raise FileNotFoundError(f"{task}: required C1 asset mount is missing")
    return manifest_path.parent.resolve(strict=True), runtime, manifest_path


def compose_candidate_stage(runtime_dir: Path, suite_dir: Path, temp_root: Path) -> Path:
    stage = temp_root / "workspace"
    validator.copy_runtime_stage(runtime_dir, stage)
    base_tests = stage / "base_tests"
    if not base_tests.is_dir():
        raise FileNotFoundError(f"runtime workspace is missing its official base_tests: {base_tests}")
    for candidate in sorted((suite_dir / "generated_tests").glob("*.py")):
        target = base_tests / candidate.name
        if target.exists():
            raise ValueError(f"candidate test would overwrite an official C1 test: {candidate.name}")
        shutil.copy2(validator.filesystem_path(candidate), validator.filesystem_path(target))
    return stage


def audit_task(task: str) -> dict[str, Any]:
    suite_dir = OUT / task / "C1"
    manifest_path = suite_dir / "suite_manifest.json"
    manifest = read_json(manifest_path)
    package_root = (PACKAGE_ROOT / task / "C1").resolve(strict=True)
    package = read_json(package_root / "package.json")
    if manifest.get("source_base_tests_sha256") != package.get("base_tests_sha256"):
        raise ValueError(f"{task}: official base-test source differs from C1 package")
    runtime_dir, runtime, runtime_manifest_path = runtime_for(task, package)
    baseline = read_json(BASE_AUDIT)
    baseline_record = next(row for row in baseline["records"] if row["task_id"] == task)
    if baseline_record.get("base_tests_sha256") != package.get("base_tests_sha256") or baseline.get("docker_image_id") != IMAGE_ID:
        raise ValueError(f"{task}: baseline lock does not match source package or Docker image")

    test_results = []
    task_dir = OUT / "target_mutant_audit" / task
    for test in manifest.get("selected_tests", []):
        test_path = suite_dir / test["frozen_path"]
        if sha256_file(test_path) != test["sha256"]:
            raise ValueError(f"{task}/{test['frozen_path']}: MG seed test hash mismatch")
        targets = test.get("target_mutant_ids", [])
        if len(targets) != 1:
            raise ValueError(f"{task}/{test['frozen_path']}: expected one primary survivor target")
        mutant_records = load_mutant_records(Path(test["mutant_records_path"]).resolve(strict=True), test["mutant_records_sha256"], targets)
        candidate_name = PurePosixPath(test["frozen_path"]).name
        candidate_log_dir = task_dir / Path(candidate_name).stem
        candidate_log_dir.mkdir(parents=True, exist_ok=True)
        TMP.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=f"mg50-{task}-{Path(candidate_name).stem}-",
            dir=TMP,
            ignore_cleanup_errors=True,
        ) as temp:
            stage = compose_candidate_stage(runtime_dir, suite_dir, Path(temp))
            checks, elapsed, error = validator.verify_paired_targets_from_diffs(
                stage,
                targets,
                mutant_records,
                candidate_log_dir,
                candidate_test_ids=test["target_test_nodeids"],
                runtime_manifest=runtime,
                timeout=TIMEOUT_SECONDS,
                repeat_runs=REPEAT_RUNS,
            )
        check = checks[0] if checks else {"mutant_id": targets[0], "status": "error", "killed": False}
        repetitions = check.get("repetition_results", [])
        all_three_killed = (
            check.get("status") == "killed"
            and check.get("repeat_runs") == REPEAT_RUNS
            and len(repetitions) == REPEAT_RUNS
            and all(row.get("status") == "killed" and row.get("killed") is True and row.get("source_changed") is True and row.get("candidate_failed") is True for row in repetitions)
        )
        result = {
            "format": "rq1-equal-test-count-mg-target-audit/v1",
            "task_id": task,
            "candidate_test_path": test["frozen_path"],
            "candidate_sha256": test["sha256"],
            "target_mutant_ids": targets,
            "target_test_nodeids": test["target_test_nodeids"],
            "status": "triple_killed" if all_three_killed else "failed_or_inconclusive",
            "verification_mode": "apply the exact frozen mutmut diff to a fresh C1 source copy and execute only the named candidate pytest node",
            "repeats": REPEAT_RUNS,
            "timeout_seconds": TIMEOUT_SECONDS,
            "source_workspace_revision": package["workspace_revision"],
            "source_base_tests_sha256": package["base_tests_sha256"],
            "base_audit_sha256": sha256_file(BASE_AUDIT),
            "runtime_manifest_path": str(runtime_manifest_path.relative_to(ROOT).as_posix()),
            "runtime_manifest_sha256": sha256_file(runtime_manifest_path),
            "docker_image": runtime["docker_image"],
            "docker_image_id": IMAGE_ID,
            "mutant_records_path": test["mutant_records_path"],
            "mutant_records_sha256": test["mutant_records_sha256"],
            "mutant_check": check,
            "error": error,
            "elapsed_seconds": elapsed,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        audit_path = candidate_log_dir / "target_kill_audit.json"
        write_json(audit_path, result)
        test["target_audit_status"] = result["status"]
        test["target_audit_record"] = audit_path.relative_to(OUT).as_posix()
        test["target_audit_record_sha256"] = sha256_file(audit_path)
        test_results.append(result)
        print(json.dumps({"task_id": task, "test": candidate_name, "target": targets[0], "status": result["status"], "error": error}, ensure_ascii=True), flush=True)
    task_status = "complete" if test_results and all(row["status"] == "triple_killed" for row in test_results) else "incomplete"
    manifest["status"] = "seed_target_audit_complete" if task_status == "complete" else "seed_target_audit_incomplete"
    manifest["validation_status"] = task_status
    write_json(manifest_path, manifest)
    return {"task_id": task, "test_count": len(test_results), "status": task_status, "records": test_results}


def main() -> int:
    tasks = sorted(path.name for path in OUT.iterdir() if path.is_dir() and (path / "C1/suite_manifest.json").is_file())
    if len(tasks) != 36:
        raise SystemExit(f"expected 36 MG task packages, found {len(tasks)}")
    results = []
    for index, task in enumerate(tasks, 1):
        print(f"[{index}/36] {task}", flush=True)
        try:
            results.append(audit_task(task))
        except Exception as error:
            results.append({"task_id": task, "status": "coordinator_error", "error": f"{type(error).__name__}: {error}", "records": []})
    records = [row for task in results for row in task.get("records", [])]
    counts = {}
    for row in records:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    summary = {
        "format": "rq1-equal-test-count-mg-seed-target-audit-summary/v1",
        "task_count": len(tasks),
        "test_count": len(records),
        "status_counts": counts,
        "task_status_counts": {status: sum(row["status"] == status for row in results) for status in sorted({row["status"] for row in results})},
        "repeat_count": REPEAT_RUNS,
        "records": records,
        "coordinator_errors": [row for row in results if row["status"] == "coordinator_error"],
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(OUT / "seed_target_audit_summary.json", summary)
    seed_audit = read_json(OUT / "seed_audit.json")
    seed_audit["status"] = "complete" if len(records) == 25 and counts.get("triple_killed") == 25 else "incomplete"
    seed_audit["target_audit_summary_sha256"] = sha256_file(OUT / "seed_target_audit_summary.json")
    seed_audit["target_status_counts"] = counts
    write_json(OUT / "seed_audit.json", seed_audit)
    cohort = read_json(OUT / "cohort_manifest.json")
    cohort["status"] = "seed_25_validated_target_audit_complete" if seed_audit["status"] == "complete" else "seed_target_audit_incomplete"
    write_json(OUT / "cohort_manifest.json", cohort)
    print(json.dumps({"status_counts": counts, "task_status_counts": summary["task_status_counts"], "test_count": len(records)}, indent=2))
    return 0 if seed_audit["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
