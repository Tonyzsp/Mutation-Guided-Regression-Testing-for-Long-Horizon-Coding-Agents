"""Audit and lock the final Original / Vanilla-50 / MG-50 evaluation cohort.

This writes a new manifest and leaves historical suite and evaluation files
untouched. It verifies each frozen C1 package, suite hash, common base-test
hash, method test count, validation record, and the fixed 160 later-checkpoint
pairs before making the cohort available to metric runners.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "artifacts" / "results" / "rq1_equal_test_count_50_20261127"
BASE_AUDIT = (
    ROOT
    / "artifacts"
    / "results"
    / "rq1_full_36x1"
    / "c1_base_audit_current_sanitized_20261116"
    / "c1_base_suite_audit.json"
)
PACKAGE_ROOT = ROOT / "data" / "checkpoints" / "checkpoint_packages_rq1_full_36x1"
VANILLA_ROOT = RESULTS / "vanilla_50"
MG_ROOT = ROOT / "artifacts" / "mg50_final"
OLD_PAIR_MANIFEST = RESULTS / "longitudinal_evaluation_manifest.json"
DEFAULT_OUTPUT = RESULTS / "final_three_suite_evaluation_manifest_v2.json"

sys.path.insert(0, str(ROOT / "scripts"))
from validate_checkpoint_package import audit_package, filesystem_path, sha256_tree as package_tree_hash  # noqa: E402
from validate_and_freeze_tests import hash_tree as suite_tree_hash  # noqa: E402


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def composite_suite_hash(task_root: Path) -> str:
    entries = []
    for top in ("base_tests", "generated_tests"):
        directory = filesystem_path(task_root / top)
        for current, directories, files in os.walk(directory):
            directories.sort()
            for name in sorted(files):
                full_path = os.path.join(current, name)
                relative = os.path.relpath(full_path, directory).replace(os.sep, "/")
                entries.append(
                    {"path": f"{top}/{relative}", "sha256": sha256_file(Path(full_path))}
                )
    entries.sort(key=lambda row: row["path"])
    payload = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def task_suite_record(
    *,
    task: str,
    package: dict[str, str],
    base_record: dict[str, Any],
    method: str,
    suite_root: Path | None,
    cohort: dict[str, Any] | None,
) -> dict[str, Any]:
    base_hash = package["base_tests_sha256"]
    if base_hash != base_record["base_tests_sha256"]:
        raise ValueError(f"{task}: C1 package and locked baseline base-test hashes differ")

    if method == "Original":
        return {
            "added_test_count": 0,
            "suite_sha256": suite_tree_hash(
                PACKAGE_ROOT / task / "C1" / read_json(PACKAGE_ROOT / task / "C1" / "package.json")["base_tests_path"]
            ),
            "validation_status": base_record["status"],
        }

    assert suite_root is not None and cohort is not None
    unit = suite_root / task / "C1"
    manifest_path = unit / "suite_manifest.json"
    manifest = read_json(manifest_path)
    if manifest.get("status") != "frozen" or manifest.get("source_checkpoint") != "C1":
        raise ValueError(f"{task}/{method}: suite is not a frozen C1 suite")
    if manifest.get("source_base_tests_sha256") != base_hash:
        raise ValueError(f"{task}/{method}: suite references a different official base suite")
    if method == "MG-50" and manifest.get("source_workspace_revision") != package["workspace_revision"]:
        raise ValueError(f"{task}/MG-50: source revision differs from the sanitized C1 package")
    suite_hash = manifest.get("suite_sha256")
    if suite_hash != cohort.get("suite_sha256_by_task", {}).get(task):
        raise ValueError(f"{task}/{method}: suite hash differs from its frozen cohort manifest")
    if suite_hash != composite_suite_hash(unit):
        raise ValueError(f"{task}/{method}: current suite contents do not match the declared suite hash")
    package_dir = PACKAGE_ROOT / task / "C1"
    package = read_json(package_dir / "package.json")
    package_base_tests = package_dir / package["base_tests_path"]
    if package_tree_hash(unit / "base_tests") != package_tree_hash(package_base_tests):
        raise ValueError(f"{task}/{method}: copied base-test contents differ from C1 package")
    return {
        "added_test_count": int(manifest.get("selected_generated_test_count", 0)),
        "suite_sha256": suite_hash,
        "validation_status": manifest.get("validation_status"),
    }


def build(output: Path) -> dict[str, Any]:
    for required in (BASE_AUDIT, OLD_PAIR_MANIFEST, VANILLA_ROOT, MG_ROOT, PACKAGE_ROOT):
        if not required.exists():
            raise FileNotFoundError(required)
    if output.exists():
        raise FileExistsError(f"refusing to overwrite existing manifest: {output}")

    base_audit = read_json(BASE_AUDIT)
    base_records = {row["task_id"]: row for row in base_audit["records"]}
    if len(base_records) != 36:
        raise ValueError(f"expected 36 C1 base records, found {len(base_records)}")
    vanilla_cohort = read_json(VANILLA_ROOT / "cohort_manifest.json")
    mg_cohort = read_json(MG_ROOT / "cohort_manifest.json")
    if vanilla_cohort.get("status") != "frozen" or mg_cohort.get("status") != "frozen":
        raise ValueError("both generated-test cohorts must be frozen")
    if vanilla_cohort.get("frozen_added_test_count") != 50 or mg_cohort.get("frozen_added_test_count") != 50:
        raise ValueError("Vanilla-50 and MG-50 must each contain exactly 50 added tests")

    methods = {
        "Original": (None, None, 0),
        "Vanilla-50": (VANILLA_ROOT, vanilla_cohort, 50),
        "MG-50": (MG_ROOT, mg_cohort, 50),
    }
    per_task: dict[str, Any] = {}
    totals = {method: 0 for method in methods}
    tasks_with_additions = {method: 0 for method in methods}
    for task in sorted(base_records):
        package_dir = PACKAGE_ROOT / task / "C1"
        package_audit = audit_package(package_dir)
        row: dict[str, Any] = {
            "source_checkpoint": "C1",
            "source_revision_sha256": package_audit["workspace_revision"],
            "official_base_tests_sha256": package_audit["base_tests_sha256"],
            "methods": {},
        }
        for method, (suite_root, cohort, _expected_total) in methods.items():
            values = task_suite_record(
                task=task,
                package=package_audit,
                base_record=base_records[task],
                method=method,
                suite_root=suite_root,
                cohort=cohort,
            )
            row["methods"][method] = values
            totals[method] += values["added_test_count"]
            tasks_with_additions[method] += values["added_test_count"] > 0
        per_task[task] = row

    expected_totals = {"Original": 0, "Vanilla-50": 50, "MG-50": 50}
    if totals != expected_totals:
        raise ValueError(f"unexpected frozen suite counts: {totals}")

    old_pairs = read_json(OLD_PAIR_MANIFEST)
    pairs = old_pairs.get("pair_ids", [])
    if len(pairs) != 160:
        raise ValueError(f"expected the fixed 160 checkpoint pairs, found {len(pairs)}")
    if any(row.get("source_checkpoint") != "C1" for row in pairs):
        raise ValueError("the longitudinal pair set contains a non-C1 source")
    tasks_in_pairs = {row["task_id"] for row in pairs}
    if tasks_in_pairs != set(base_records):
        raise ValueError("the longitudinal pairs do not cover the same 36 tasks")

    baseline_sha = sha256_file(BASE_AUDIT)
    if vanilla_cohort.get("base_audit_sha256") != baseline_sha:
        raise ValueError("Vanilla-50 cohort does not reference the locked C1 base audit")
    if mg_cohort.get("validation_docker_image_id") != base_audit.get("docker_image_id"):
        raise ValueError("MG-50 validation image differs from the locked C1 baseline image")

    return {
        "format": "rq1-final-three-suite-evaluation-manifest/v1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "freeze_verified_metrics_not_yet_evaluated",
        "comparison": {
            "benchmark": "SlopCodeBench sanitized RQ1 cohort",
            "task_count": 36,
            "source_checkpoint": "C1",
            "equal_added_test_count": True,
            "generated_test_count": 50,
            "equal_generation_budget": False,
            "suite_hash_algorithm": "SHA-256 over sorted relative file paths and file SHA-256 entries, matching the frozen-suite/evaluation runner",
            "docker_image_id": base_audit.get("docker_image_id"),
            "base_audit": BASE_AUDIT.relative_to(ROOT).as_posix(),
            "base_audit_sha256": baseline_sha,
        },
        "methods": [
            {"method": method, "added_test_count": totals[method], "tasks_with_additions": tasks_with_additions[method]}
            for method in methods
        ],
        "task_suites": per_task,
        "longitudinal_pairs": {
            "count": len(pairs),
            "pairs": pairs,
            "pair_source_manifest": OLD_PAIR_MANIFEST.relative_to(ROOT).as_posix(),
            "pair_source_manifest_sha256": sha256_file(OLD_PAIR_MANIFEST),
            "reuse_policy": "reuse task/checkpoint identifiers only; never reuse historical method outcomes as final-suite results",
        },
        "metric_plan": {
            "mutation_score": {
                "methods": ["Original", "Vanilla-50", "MG-50"],
                "raw_mutants": 22337,
                "classified_denominator": 21290,
                "historical_original_inconclusive_to_report_separately": 1047,
                "rule": "verify provenance before reusing original outcomes; evaluate each final suite against the same frozen C1 inventory; keep unresolved outcomes inconclusive",
            },
            "coverage": {
                "methods": ["Original", "Vanilla-50", "MG-50"],
                "measure": ["statement", "branch"],
                "rule": "same C1 source, coverage configuration, image, and task-level paired reporting",
            },
            "longitudinal_regression_detection": {
                "methods": ["Original", "Vanilla-50", "MG-50"],
                "pairs": 160,
                "rule": "same runner, repeats, adjudication rubric, event deduplication, and cross-method event matching",
            },
            "generation_and_lineage": {
                "report": ["candidates", "retained tests", "calls", "tokens", "tasks with additions", "MG target checks", "distinct target mutants"],
                "applicability": "target-mutant checks and mutant lineage are MG-specific; report N/A for Original and Vanilla where no target-mutant mechanism exists",
            },
        },
        "historical_results_policy": "older MG-25, Vanilla-49, and MG-13 evaluation outputs are historical only and are not final-suite outcomes",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(RESULTS.resolve()):
        raise ValueError(f"output must stay under {RESULTS}")
    manifest = build(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote verified final-suite manifest: {output}")
    print("Added test counts:", ", ".join(f"{row['method']}={row['added_test_count']}" for row in manifest["methods"]))
    print(f"Checkpoint pairs: {manifest['longitudinal_pairs']['count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
