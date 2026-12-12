from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127"
PACKAGE_ROOT = ROOT / "data/checkpoints/checkpoint_packages_rq1_full_36x1"
BASE_AUDIT_PATH = ROOT / "artifacts/results/rq1_full_36x1/c1_base_audit_current_sanitized_20261116/c1_base_suite_audit.json"
RUNTIME_ROOT = ROOT / "tmp/checkpoint-runtime"
RUN_ROOT = ROOT / "tmp/equal_test_count_50_c1_runs"
REPEATS = 3
TIMEOUT_SECONDS = 900
EXPECTED_IMAGE_ID = "sha256:6e2014630e988cd28a345fb6f42beccac812b2e6ab5c92089e2804a4c9800270"

sys.path.insert(0, str(ROOT / "scripts"))
import run_rq1_later_checkpoint_evaluation as evaluation  # noqa: E402
from validate_and_freeze_tests import filesystem_path  # noqa: E402
from validate_checkpoint_package import sha256_tree as package_tree_hash  # noqa: E402


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(filesystem_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(value)


def component_hash(task_dir: Path) -> str:
    rows: list[dict[str, str]] = []
    for top in ("base_tests", "generated_tests"):
        parent = task_dir / top
        for current, directories, files in os.walk(filesystem_path(parent)):
            directories.sort()
            for name in sorted(files):
                absolute = os.path.join(current, name)
                rel = os.path.relpath(absolute, filesystem_path(parent)).replace(os.sep, "/")
                rows.append({"path": f"{top}/{rel}", "sha256": sha256_file(Path(absolute))})
    rows.sort(key=lambda row: row["path"])
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def test_function_count(path: Path) -> int:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return sum(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
        for node in tree.body
    )


def expected_baseline(record: dict[str, Any]) -> dict[str, str]:
    repetitions = record.get("repetitions", [])
    if len(repetitions) != REPEATS:
        raise ValueError(f"{record.get('task_id')}: locked C1 baseline does not have {REPEATS} runs")
    maps = [
        {str(item["nodeid"]): str(item["outcome"]) for item in run.get("tests", [])}
        for run in repetitions
    ]
    common = set.intersection(*(set(items) for items in maps)) if maps else set()
    stable = {
        nodeid: next(iter(values))
        for nodeid in common
        if len(values := {run[nodeid] for run in maps}) == 1
    }
    if not stable:
        raise ValueError(f"{record.get('task_id')}: locked C1 baseline has no stable tests")
    if any(len(set(run)) != len(stable) for run in maps):
        raise ValueError(f"{record.get('task_id')}: C1 baseline contains missing or unstable test IDs")
    return stable


def find_runtime(task: str, package: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    # Reuse the exact runtime linked to the already validated MG C1 composite.
    # Other cached runtimes can have subtly different entrypoint metadata even
    # when they name the same C1 revision, so selecting an arbitrary cache entry
    # can invalidate the locked baseline comparison.
    reference = ROOT / "artifacts/results/rq1_recovery_v2" / task / "C1" / "mutation_guided_composite_v2" / "frozen_test_suite.json"
    frozen = json.loads(reference.read_text(encoding="utf-8"))
    manifest_path = Path(frozen["metadata"]["runtime_manifest_path"])
    if not manifest_path.is_absolute():
        manifest_path = ROOT / manifest_path
    manifest_path = manifest_path.resolve(strict=True)
    runtime = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (
        runtime.get("task_id") != task
        or runtime.get("checkpoint_id") != "C1"
        or runtime.get("docker_image") != "rq1-b-tools:python312"
        or runtime.get("workspace_revision") != package.get("workspace_revision")
        or runtime.get("base_tests_sha256") != package.get("base_tests_sha256")
    ):
        raise ValueError(f"{task}: MG-linked runtime does not match the locked C1 package")
    if not all(Path(mount["source"]).exists() for mount in runtime.get("asset_mounts_read_only", [])):
        raise FileNotFoundError(f"{task}: a required C1 runtime asset mount is missing")
    return manifest_path.parent.resolve(strict=True), runtime


def prepare_suite(task_dir: Path, package_root: Path, temp_dir: Path) -> tuple[Path, list[str]]:
    package = json.loads((package_root / "package.json").read_text(encoding="utf-8"))
    if package_tree_hash(package_root / package["base_tests_path"]) != package["base_tests_sha256"]:
        raise ValueError(f"{package['task_id']}: packaged official base tests fail their frozen hash")
    if package_tree_hash(task_dir / "base_tests") != package["base_tests_sha256"]:
        raise ValueError(f"{package['task_id']}: output suite changed the official C1 base tests")
    combined = temp_dir / "base_tests"
    shutil.copytree(filesystem_path(task_dir / "base_tests"), filesystem_path(combined))
    generated = sorted((task_dir / "generated_tests").glob("*.py"))
    names: set[str] = set()
    for source in generated:
        if source.name in names or (combined / source.name).exists():
            raise ValueError(f"{package['task_id']}: generated test collides with another test: {source.name}")
        names.add(source.name)
        shutil.copy2(filesystem_path(source), filesystem_path(combined / source.name))
    return combined, [f"base_tests/{path.name}" for path in generated]


def validate_task(
    method: str,
    task: str,
    baseline: dict[str, Any],
    image_id: str,
    suite_root_override: Path | None = None,
) -> dict[str, Any]:
    method_root = suite_root_override if suite_root_override is not None else OUT / method
    suite_root = method_root / task / "C1"
    manifest_path = suite_root / "suite_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    package_root = (PACKAGE_ROOT / task / "C1").resolve(strict=True)
    package = json.loads((package_root / "package.json").read_text(encoding="utf-8"))
    if manifest.get("task_id") != task or manifest.get("source_checkpoint") != "C1":
        raise ValueError(f"{task}: suite identity does not match C1")
    if manifest.get("source_base_tests_sha256") != package.get("base_tests_sha256"):
        raise ValueError(f"{task}: suite base-test provenance differs from the C1 package")
    if manifest.get("source_workspace_revision", package.get("workspace_revision")) != package.get("workspace_revision"):
        raise ValueError(f"{task}: suite source revision differs from the C1 package")
    selected = manifest.get("selected_tests", manifest.get("added_tests", []))
    generated_files = sorted((suite_root / "generated_tests").glob("*.py"))
    if len(generated_files) != int(manifest.get("selected_generated_test_count", manifest.get("added_test_count", -1))):
        raise ValueError(f"{task}: generated file count differs from suite manifest")
    function_count = sum(test_function_count(path) for path in generated_files)
    declared_count = int(manifest.get("selected_generated_test_count", manifest.get("added_test_count", -1)))
    if function_count != declared_count:
        raise ValueError(f"{task}: the suite does not contain exactly one pytest test per declared added test")
    if component_hash(suite_root) != manifest.get("suite_sha256"):
        raise ValueError(f"{task}: frozen test contents do not match the suite SHA-256")
    expected = expected_baseline(baseline)
    if image_id != EXPECTED_IMAGE_ID:
        raise ValueError(f"{task}: runtime image differs from the pinned C1 Docker image")
    task_out = method_root / "c1_validation" / task
    task_out.mkdir(parents=True, exist_ok=True)
    if not generated_files:
        final = {
            "format": "rq1-equal-test-count-c1-validation/v1",
            "method": method,
            "task_id": task,
            "status": "stable_baseline_reused",
            "repeat_count": REPEATS,
            "added_test_file_count": 0,
            "added_test_function_count": 0,
            "source_workspace_revision": package.get("workspace_revision"),
            "source_base_tests_sha256": package.get("base_tests_sha256"),
            "suite_sha256": manifest.get("suite_sha256"),
            "docker_image": "rq1-b-tools:python312",
            "docker_image_id": image_id,
            "baseline_audit_sha256": sha256_file(BASE_AUDIT_PATH),
            "baseline_reuse_justification": "The complete composite suite is byte-identical to the official C1 base suite; its three source-checkpoint runs are reused from the locked 36-task baseline audit.",
            "runs": [
                {"repetition": index, "status": "reused_exact_base_suite_baseline", "baseline_source": "c1_base_suite_audit.json", "baseline_run": baseline["repetitions"][index - 1]}
                for index in range(1, REPEATS + 1)
            ],
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        write_json(task_out / "validation.json", final)
        manifest["status"] = "frozen"
        manifest["validation_status"] = final["status"]
        manifest["validation_record"] = f"c1_validation/{task}/validation.json"
        write_json(manifest_path, manifest)
        return final
    runtime_dir, runtime = find_runtime(task, package)
    runtime_manifest_path = runtime_dir / "runtime_manifest.json"
    if runtime.get("docker_image") != "rq1-b-tools:python312":
        raise ValueError(f"{task}: runtime image differs from the pinned C1 Docker image")
    run_records: list[dict[str, Any]] = []
    stable = True
    for repetition in range(1, REPEATS + 1):
        temp = tempfile.TemporaryDirectory(
            prefix=f"eq50-{method}-{task}-r{repetition}-",
            dir=RUN_ROOT,
            ignore_cleanup_errors=True,
        )
        try:
            suite, generated_prefixes = prepare_suite(suite_root, package_root, Path(temp.name))
            result = evaluation.run_suite(runtime_dir, runtime, suite, TIMEOUT_SECONDS)
            report = runtime_dir / "rq1-evaluation-report.json"
            if report.is_file():
                shutil.copy2(filesystem_path(report), filesystem_path(task_out / f"run_{repetition:02d}.json"))
            write_text(task_out / f"run_{repetition:02d}.stdout.log", result.get("stdout", ""))
            write_text(task_out / f"run_{repetition:02d}.stderr.log", result.get("stderr", ""))
            observed = {str(item["nodeid"]): str(item["outcome"]) for item in result.get("tests", [])}
            missing_base = sorted(set(expected) - set(observed))
            changed_base = {
                nodeid: {"expected": outcome, "observed": observed.get(nodeid)}
                for nodeid, outcome in expected.items()
                if nodeid in observed and observed[nodeid] != outcome
            }
            generated_ids = sorted(
                nodeid for nodeid in observed
                if any(nodeid.startswith(prefix + "::") for prefix in generated_prefixes)
            )
            missing_generated_files = sorted(
                prefix for prefix in generated_prefixes
                if not any(nodeid.startswith(prefix + "::") for nodeid in observed)
            )
            generated_not_passed = {nodeid: observed[nodeid] for nodeid in generated_ids if observed[nodeid] != "passed"}
            expected_ids = set(expected) | set(generated_ids)
            unexpected = sorted(set(observed) - expected_ids)
            run_status = "passed" if (
                result.get("status") == "complete"
                and not missing_base
                and not changed_base
                and not missing_generated_files
                and not generated_not_passed
                and not unexpected
            ) else "failed"
            stable &= run_status == "passed"
            run_records.append({
                "repetition": repetition,
                "status": run_status,
                "pytest_status": result.get("status"),
                "exit_code": result.get("exit_code"),
                "observed_test_count": len(observed),
                "stable_base_test_count": len(expected),
                "generated_test_id_count": len(generated_ids),
                "missing_base_test_ids": missing_base,
                "changed_base_outcomes": changed_base,
                "missing_generated_test_files": missing_generated_files,
                "generated_tests_not_passing": generated_not_passed,
                "unexpected_test_ids": unexpected,
                "report_error": result.get("report_error"),
                "stdout_log": f"run_{repetition:02d}.stdout.log",
                "stderr_log": f"run_{repetition:02d}.stderr.log",
                "pytest_report": f"run_{repetition:02d}.json" if report.is_file() else None,
            })
        finally:
            temp.cleanup()
    final = {
        "format": "rq1-equal-test-count-c1-validation/v1",
        "method": method,
        "task_id": task,
        "status": "stable_pass" if stable else "failed",
        "repeat_count": REPEATS,
        "added_test_file_count": len(generated_files),
        "added_test_function_count": function_count,
        "source_workspace_revision": package.get("workspace_revision"),
        "source_base_tests_sha256": package.get("base_tests_sha256"),
        "suite_sha256": manifest.get("suite_sha256"),
        "runtime_manifest_path": str(runtime_manifest_path.relative_to(ROOT).as_posix()),
        "runtime_manifest_sha256": sha256_file(runtime_manifest_path),
        "docker_image": runtime.get("docker_image"),
        "docker_image_id": image_id,
        "timeout_seconds": TIMEOUT_SECONDS,
        "baseline_audit_sha256": sha256_file(BASE_AUDIT_PATH),
        "baseline_stable_outcome_counts": dict(Counter(expected.values())),
        "runs": run_records,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(task_out / "validation.json", final)
    manifest["status"] = "frozen" if stable else "validation_failed"
    manifest["validation_status"] = final["status"]
    manifest["validation_record"] = f"c1_validation/{task}/validation.json"
    write_json(manifest_path, manifest)
    return final


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--method", choices=("vanilla_50", "mg_50", "both"), required=True)
    parser.add_argument("--suite-root", type=Path, help="Use a separate frozen suite tree without overwriting the in-progress method tree")
    args = parser.parse_args()
    audit = json.loads(BASE_AUDIT_PATH.read_text(encoding="utf-8"))
    if audit.get("status") != "complete" or audit.get("task_count") != 36:
        raise SystemExit("locked 36-task C1 baseline audit is incomplete")
    if audit.get("docker_image_id") != EXPECTED_IMAGE_ID:
        raise SystemExit("locked baseline uses an unexpected Docker image ID")
    inspect = subprocess.run(
        ["docker", "image", "inspect", "rq1-b-tools:python312", "--format", "{{.Id}}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if inspect.returncode != 0 or inspect.stdout.strip() != EXPECTED_IMAGE_ID:
        raise SystemExit(f"current Docker image does not match the lock: {inspect.stdout.strip()} {inspect.stderr.strip()}")
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    baseline_by_task = {row["task_id"]: row for row in audit["records"]}
    if args.suite_root is not None and args.method == "both":
        raise SystemExit("--suite-root can validate exactly one method at a time")
    methods = ("vanilla_50", "mg_50") if args.method == "both" else (args.method,)
    records: list[dict[str, Any]] = []
    for method in methods:
        suite_root = args.suite_root.resolve() if args.suite_root is not None else OUT / method
        tasks = sorted(path.name for path in suite_root.iterdir() if path.is_dir() and (path / "C1/suite_manifest.json").is_file())
        if len(tasks) != 36:
            raise SystemExit(f"{method} has {len(tasks)} task suites; expected 36")
        for index, task in enumerate(tasks, 1):
            print(f"[{method} {index}/36] {task}", flush=True)
            try:
                record = validate_task(method, task, baseline_by_task[task], inspect.stdout.strip(), args.suite_root.resolve() if args.suite_root is not None else None)
            except Exception as error:
                record = {"method": method, "task_id": task, "status": "coordinator_error", "error": f"{type(error).__name__}: {error}"}
                method_root = args.suite_root.resolve() if args.suite_root is not None else OUT / method
                write_json(method_root / "c1_validation" / task / "validation.json", record)
            records.append(record)
            print(json.dumps({"method": method, "task_id": task, "status": record.get("status"), "tests": record.get("added_test_function_count"), "error": record.get("error")}, ensure_ascii=True), flush=True)
        per_method = [row for row in records if row.get("method") == method]
        counts = Counter(row.get("status") for row in per_method)
        summary = {
            "format": "rq1-equal-test-count-c1-validation-summary/v1",
            "method": method,
            "task_count": len(per_method),
            "repeat_count": REPEATS,
            "status_counts": dict(counts),
            "added_test_count": sum(row.get("added_test_function_count", 0) for row in per_method),
            "records": per_method,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        write_json(suite_root / "c1_validation_summary.json", summary)
    if args.method == "both":
        write_json(OUT / "c1_validation_summary.json", {
            "format": "rq1-equal-test-count-c1-validation-summary/v1",
            "records": records,
            "status_counts": dict(Counter(row.get("status") for row in records)),
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        })
    return 0 if records and all(row.get("status") == "stable_pass" for row in records) else 1


if __name__ == "__main__":
    raise SystemExit(main())
