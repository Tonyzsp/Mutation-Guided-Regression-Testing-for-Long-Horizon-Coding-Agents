"""Measure C1 statement and branch coverage for final Original/Vanilla-50/MG-50 suites."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
COHORT_ROOT = ROOT / "artifacts" / "results" / "rq1_equal_test_count_50_20261127"
FINAL_MANIFEST = COHORT_ROOT / "final_three_suite_evaluation_manifest_v2.json"
PACKAGE_ROOT = ROOT / "data" / "checkpoints" / "checkpoint_packages_rq1_full_36x1"
MG_ROOT = ROOT / "artifacts" / "mg50_final"
VANILLA_ROOT = COHORT_ROOT / "vanilla_50"
MUTATION_AUDIT = ROOT / "artifacts" / "results" / "rq1_full_36x1" / "mutmut_cohort_audit_sanitized_linked_20261117.json"
RUNNER = ROOT / "scripts" / "run_checkpoint_coverage.py"
OUTPUT_ROOT = COHORT_ROOT / "coverage_final_three_v2"
RUNTIME_ROOT = ROOT / "tmp" / "final-three-suite-coverage-v2"

sys.path.insert(0, str(ROOT / "scripts"))
from validate_checkpoint_package import filesystem_path, sha256_tree as package_tree_hash  # noqa: E402


def read_json(path: Path) -> dict[str, Any]:
    with open(filesystem_path(path), "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(filesystem_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def walk_files(root: Path) -> list[tuple[str, Path]]:
    root_ext = filesystem_path(root)
    rows = []
    for current, directories, names in os.walk(root_ext):
        directories.sort()
        for name in sorted(names):
            absolute = os.path.join(current, name)
            rows.append((os.path.relpath(absolute, root_ext).replace(os.sep, "/"), Path(absolute)))
    return rows


def suite_root(method: str) -> Path | None:
    if method == "Original":
        return None
    return MG_ROOT if method == "MG-50" else VANILLA_ROOT


def runtime_template(task: str, task_record: dict[str, Any], mutation_rows: dict[str, Any], image_id: str) -> Path:
    expected_package = (PACKAGE_ROOT / task / "C1").resolve(strict=True)
    expected_source_hashes = mutation_rows[task]["source_sha256"]
    candidates = []
    for manifest_path in (ROOT / "tmp" / "checkpoint-runtime" / task).glob("C1-*/runtime_manifest.json"):
        try:
            manifest = read_json(manifest_path)
            package_path = Path(str(manifest.get("source_package", "")))
            if (
                manifest.get("task_id") != task
                or manifest.get("checkpoint_id") != "C1"
                or manifest.get("workspace_revision") != task_record["source_revision_sha256"]
                or manifest.get("base_tests_sha256") != task_record["official_base_tests_sha256"]
                or manifest.get("docker_image_id") != image_id
                or package_path.resolve() != expected_package
            ):
                continue
            if any(
                sha256_file(manifest_path.parent / Path(*relative.split("/"))) != expected
                for relative, expected in expected_source_hashes.items()
            ):
                continue
            test_dir = Path(str(manifest.get("task_runtime_profile", {}).get("test_directory", "")))
            if test_dir.is_absolute() or ".." in test_dir.parts:
                continue
            candidates.append(manifest_path)
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue
    if not candidates:
        raise FileNotFoundError(f"{task}: no C1 runtime matches final source/base/image hashes")
    return max(candidates, key=lambda path: path.stat().st_mtime_ns).parent


def materialize_runtime(
    method: str,
    task: str,
    task_record: dict[str, Any],
    mutation_rows: dict[str, Any],
    image_id: str,
) -> tuple[Path, int, str]:
    template = runtime_template(task, task_record, mutation_rows, image_id)
    unit = PACKAGE_ROOT / task / "C1"
    package = read_json(unit / "package.json")
    profile = read_json(template / "runtime_manifest.json")["task_runtime_profile"]
    test_dir_rel = Path(profile["test_directory"])
    if test_dir_rel.is_absolute() or ".." in test_dir_rel.parts:
        raise ValueError(f"{task}: unsafe test directory in runtime profile")
    base_src = unit / package["base_tests_path"] if method == "Original" else suite_root(method) / task / "C1" / "base_tests"
    generated_src = None if method == "Original" else suite_root(method) / task / "C1" / "generated_tests"
    expected_suite = task_record["methods"][method]
    if package_tree_hash(base_src) != task_record["official_base_tests_sha256"]:
        raise ValueError(f"{task}/{method}: source base suite hash mismatch")
    if generated_src is not None:
        generated_count = len(walk_files(generated_src))
        if generated_count != expected_suite["added_test_count"]:
            raise ValueError(f"{task}/{method}: generated test file count mismatch")
    else:
        generated_count = 0

    parent = RUNTIME_ROOT / method.casefold().replace("-", "_") / task
    parent.mkdir(parents=True, exist_ok=True)
    attempt = 1
    while True:
        runtime = parent / f"attempt-{attempt:02d}"
        if not runtime.exists():
            break
        attempt += 1
    excluded_test_root = test_dir_rel.parts[0]
    template_normalized = os.path.normcase(os.path.abspath(str(template)))

    def ignore_runtime_artifacts(source: str, names: list[str]) -> set[str]:
        ignored = {name for name in names if name in {"__pycache__", ".pytest_cache", ".coverage", "coverage.json", "coverage-report.txt", "coverage-run.log"} or name.startswith(".coverage")}
        source_normalized = source
        if source_normalized.startswith("\\\\?\\"):
            source_normalized = source_normalized[4:]
        source_normalized = os.path.normcase(os.path.abspath(source_normalized))
        if source_normalized == template_normalized and excluded_test_root in names:
            ignored.add(excluded_test_root)
        return ignored

    shutil.copytree(filesystem_path(template), filesystem_path(runtime), ignore=ignore_runtime_artifacts)
    test_dir = runtime / test_dir_rel
    if not test_dir.resolve().is_relative_to(runtime.resolve()):
        raise ValueError(f"{task}: test directory escaped staged runtime")
    if test_dir.exists():
        raise FileExistsError(f"{task}: coverage staging copied the original test directory unexpectedly")
    shutil.copytree(filesystem_path(base_src), filesystem_path(test_dir))
    if generated_src is not None:
        for relative, source in walk_files(generated_src):
            destination = test_dir / Path(relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                raise ValueError(f"{task}/{method}: generated suite file collides with C1 base tests: {relative}")
            shutil.copy2(filesystem_path(source), filesystem_path(destination))
    overlay = {
        "method": method,
        "task_id": task,
        "source_checkpoint": "C1",
        "suite_sha256": expected_suite["suite_sha256"],
        "official_base_tests_sha256": task_record["official_base_tests_sha256"],
        "added_test_count": generated_count,
        "source_runtime_template": str(template),
        "runtime_manifest_sha256": sha256_file(runtime / "runtime_manifest.json"),
    }
    write_json(runtime / "final_suite_overlay_manifest.json", overlay)
    return runtime, generated_count, expected_suite["suite_sha256"]


def run_one(method: str, task: str, task_record: dict[str, Any], mutation_rows: dict[str, Any], image_id: str, timeout: int) -> dict[str, Any]:
    runtime, added, suite_hash = materialize_runtime(method, task, task_record, mutation_rows, image_id)
    output = OUTPUT_ROOT / method.casefold().replace("-", "_") / task
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(f"coverage output already exists: {output}")
    command = [sys.executable, str(RUNNER), "--runtime-dir", str(runtime), "--output-dir", str(output), "--timeout-seconds", str(timeout)]
    run = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    row: dict[str, Any] = {
        "method": method,
        "task_id": task,
        "suite_sha256": suite_hash,
        "added_test_count": added,
        "runtime_overlay": str(runtime.relative_to(ROOT)),
        "runner_output": run.stdout[-4000:],
        "runner_stderr": run.stderr[-4000:],
        "runner_exit_code": run.returncode,
        "output_dir": str(output.relative_to(ROOT)),
    }
    manifest_path = output / "coverage_run_manifest.json"
    if manifest_path.is_file():
        measure = read_json(manifest_path)
        row.update(
            {
                "status": "measured" if (output / "coverage.json").is_file() else "missing_coverage_json",
                "line_coverage_percent": measure.get("total_line_coverage_percent"),
                "branch_coverage_percent": measure.get("total_branch_coverage_percent"),
                "source_sha256": measure.get("source_sha256"),
                "base_tests_sha256": measure.get("base_tests_sha256"),
                "docker_image": measure.get("docker_image"),
                "docker_image_id": image_id,
                "coverage_json": str((output / "coverage.json").relative_to(ROOT)) if (output / "coverage.json").is_file() else None,
            }
        )
    else:
        row["status"] = "runner_failed_without_manifest"
    return row


def reuse_original_for_identical_suite(
    method: str,
    task: str,
    task_record: dict[str, Any],
    original_row: dict[str, Any] | None,
    image_id: str,
) -> dict[str, Any] | None:
    """Reuse Original coverage only when this method adds no test files.

    Suite hashes for Original and generated suites use different historical
    conventions, so prove identity from the frozen C1 base-test trees instead.
    """
    if method == "Original" or task_record["methods"][method]["added_test_count"] != 0:
        return None
    if not original_row or original_row.get("status") != "measured":
        return None

    package = PACKAGE_ROOT / task / "C1"
    package_data = read_json(package / "package.json")
    original_base = package / package_data["base_tests_path"]
    method_base = suite_root(method) / task / "C1" / "base_tests"
    expected_base_hash = task_record["official_base_tests_sha256"]
    if package_tree_hash(original_base) != expected_base_hash or package_tree_hash(method_base) != expected_base_hash:
        raise ValueError(f"{task}/{method}: cannot reuse Original coverage; C1 base-test trees differ")
    if original_row.get("base_tests_sha256") != expected_base_hash:
        raise ValueError(f"{task}/{method}: Original coverage row has a different base-test hash")
    if original_row.get("source_sha256") is None:
        raise ValueError(f"{task}/{method}: Original coverage row lacks source hash evidence")
    recorded_image_id = original_row.get("docker_image_id")
    if recorded_image_id is None and original_row.get("runtime_overlay"):
        runtime_manifest = ROOT / original_row["runtime_overlay"] / "runtime_manifest.json"
        if runtime_manifest.is_file():
            recorded_image_id = read_json(runtime_manifest).get("docker_image_id")
    if recorded_image_id != image_id:
        raise ValueError(f"{task}/{method}: Original coverage image ID differs from the pinned image")

    return {
        "method": method,
        "task_id": task,
        "suite_sha256": task_record["methods"][method]["suite_sha256"],
        "added_test_count": 0,
        "status": "measured",
        "line_coverage_percent": original_row["line_coverage_percent"],
        "branch_coverage_percent": original_row["branch_coverage_percent"],
        "source_sha256": original_row["source_sha256"],
        "base_tests_sha256": expected_base_hash,
        "docker_image": original_row.get("docker_image"),
        "docker_image_id": image_id,
        "coverage_json": original_row.get("coverage_json"),
        "output_dir": original_row.get("output_dir"),
        "reused_from_method": "Original",
        "reuse_reason": "zero added tests and byte-identical official C1 base_tests tree; source, base hash, and pinned Docker image verified",
    }


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    report: dict[str, Any] = {"methods": {}, "paired_deltas_vs_original": {}}
    by_key = {(row["method"], row["task_id"]): row for row in rows}
    for method in ("Original", "Vanilla-50", "MG-50"):
        subset = [row for row in rows if row["method"] == method and row.get("status") == "measured"]
        line = [row["line_coverage_percent"] for row in subset if row.get("line_coverage_percent") is not None]
        branch = [row["branch_coverage_percent"] for row in subset if row.get("branch_coverage_percent") is not None]
        report["methods"][method] = {
            "measured_tasks": len(subset),
            "line_macro_mean_percent": mean(line) if line else None,
            "line_macro_median_percent": median(line) if line else None,
            "branch_macro_mean_percent": mean(branch) if branch else None,
            "branch_macro_median_percent": median(branch) if branch else None,
        }
    for method in ("Vanilla-50", "MG-50"):
        deltas = []
        for task in sorted({row["task_id"] for row in rows}):
            original = by_key.get(("Original", task))
            compared = by_key.get((method, task))
            if not original or not compared or original.get("status") != "measured" or compared.get("status") != "measured":
                continue
            deltas.append(
                {
                    "task_id": task,
                    "line_delta_pp": compared["line_coverage_percent"] - original["line_coverage_percent"],
                    "branch_delta_pp": compared["branch_coverage_percent"] - original["branch_coverage_percent"],
                }
            )
        report["paired_deltas_vs_original"][method] = {
            "paired_tasks": len(deltas),
            "line_macro_delta_pp": mean([row["line_delta_pp"] for row in deltas]) if deltas else None,
            "branch_macro_delta_pp": mean([row["branch_delta_pp"] for row in deltas]) if deltas else None,
            "per_task": deltas,
        }
    return report


def write_summary(rows: list[dict[str, Any]]) -> None:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    summary = {
        "format": "rq1-final-three-suite-c1-coverage/v1",
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "complete" if len(rows) == 108 and all(row.get("status") == "measured" for row in rows) else "in_progress_or_incomplete",
        "task_method_rows": len(rows),
        "expected_task_method_rows": 108,
        "rows": rows,
        "aggregate": aggregate(rows),
    }
    write_json(OUTPUT_ROOT / "coverage_summary.json", summary)
    columns = ["method", "task_id", "added_test_count", "status", "line_coverage_percent", "branch_coverage_percent", "suite_sha256", "output_dir"]
    with open(filesystem_path(OUTPUT_ROOT / "coverage_task_results.csv"), "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows({key: row.get(key) for key in columns} for row in rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", action="append", choices=("Original", "Vanilla-50", "MG-50"))
    parser.add_argument("--task", action="append")
    parser.add_argument("--timeout-seconds", type=int, default=1800)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    cohort = read_json(FINAL_MANIFEST)
    baseline = read_json(ROOT / "artifacts" / "results" / "rq1_full_36x1" / "c1_base_audit_current_sanitized_20261116" / "c1_base_suite_audit.json")
    mutation_audit = read_json(MUTATION_AUDIT)
    mutation_rows = {row["task_id"]: row for row in mutation_audit["records"]}
    base_rows = {row["task_id"]: row for row in baseline["records"]}
    if len(base_rows) != 36 or cohort["comparison"]["task_count"] != 36:
        raise ValueError("expected complete 36-task C1 baseline and final suite manifest")
    methods = args.method or ["Original", "Vanilla-50", "MG-50"]
    tasks = args.task or sorted(cohort["task_suites"])
    unknown = set(tasks) - set(cohort["task_suites"])
    if unknown:
        raise ValueError(f"unknown task(s): {sorted(unknown)}")
    existing = []
    summary_path = OUTPUT_ROOT / "coverage_summary.json"
    if args.resume and summary_path.is_file():
        existing = read_json(summary_path).get("rows", [])
    results = {(row["method"], row["task_id"]): row for row in existing}
    write_summary(list(results.values()))
    for method in methods:
        for task in tasks:
            key = (method, task)
            if key in results and results[key].get("status") == "measured":
                continue
            try:
                row = reuse_original_for_identical_suite(
                    method,
                    task,
                    cohort["task_suites"][task],
                    results.get(("Original", task)),
                    cohort["comparison"]["docker_image_id"],
                )
                if row is None:
                    row = run_one(method, task, cohort["task_suites"][task], mutation_rows, cohort["comparison"]["docker_image_id"], args.timeout_seconds)
            except Exception as error:
                row = {"method": method, "task_id": task, "status": "error", "error": f"{type(error).__name__}: {error}"}
            results[key] = row
            write_summary(list(results.values()))
            print(f"{method} {task}: {row.get('status')} line={row.get('line_coverage_percent')} branch={row.get('branch_coverage_percent')}", flush=True)
    write_summary(list(results.values()))
    return 0 if all(row.get("status") == "measured" for row in results.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
