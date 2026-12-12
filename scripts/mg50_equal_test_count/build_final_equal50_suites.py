from __future__ import annotations

import ast
import csv
import hashlib
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127"
MG = OUT / "mg_50"
MG_FINAL = MG / "frozen_suite"
PACKAGE_ROOT = ROOT / "data/checkpoints/checkpoint_packages_rq1_full_36x1"
BASE_AUDIT = ROOT / "artifacts/results/rq1_full_36x1/c1_base_audit_current_sanitized_20261116/c1_base_suite_audit.json"
EXPECTED_DOCKER = "sha256:6e2014630e988cd28a345fb6f42beccac812b2e6ab5c92089e2804a4c9800270"

sys.path.insert(0, str(ROOT / "scripts"))
from validate_and_freeze_tests import filesystem_path  # noqa: E402


def read_json(path: Path) -> Any:
    with open(filesystem_path(path), "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(filesystem_path(path), "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree_hash(path: Path) -> str:
    digest = hashlib.sha256()
    entries = []
    for current, directories, files in os.walk(filesystem_path(path)):
        directories.sort()
        for name in sorted(files):
            full = Path(current) / name
            relative = os.path.relpath(os.fspath(full), filesystem_path(path)).replace(os.sep, "/")
            entries.append({"path": relative, "sha256": sha256_file(full)})
    for row in sorted(entries, key=lambda item: item["path"]):
        digest.update(row["path"].encode("utf-8"))
        digest.update(b"\0")
        with open(filesystem_path(path / PurePosixPath(row["path"])), "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def component_hash(task_dir: Path) -> str:
    entries = []
    for top in ("base_tests", "generated_tests"):
        base = task_dir / top
        for current, directories, files in os.walk(filesystem_path(base)):
            directories.sort()
            for name in sorted(files):
                full = Path(current) / name
                relative = os.path.relpath(os.fspath(full), filesystem_path(base)).replace(os.sep, "/")
                entries.append({"path": f"{top}/{relative}", "sha256": sha256_file(full)})
    entries.sort(key=lambda row: row["path"])
    payload = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def count_test_functions(path: Path) -> int:
    with open(filesystem_path(path), "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=str(path))
    return sum(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
        for node in ast.walk(tree)
    )


def one_test_function(path: Path) -> str:
    with open(filesystem_path(path), "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=str(path))
    functions = [
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    if len(functions) != 1:
        raise ValueError(f"{path}: expected one top-level pytest test, found {len(functions)}")
    return functions[0]


def verified_candidate_records(task: str, stage_dir: Path) -> list[dict[str, Any]]:
    validation = stage_dir / "validation.jsonl"
    response = stage_dir / "candidate_response.json"
    if not validation.is_file() or not response.is_file():
        return []
    with open(filesystem_path(validation), "r", encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle.read().splitlines() if line.strip()]
    if not rows:
        return []
    response_tests = {item["relative_path"]: item for item in read_json(response).get("tests", [])}
    accepted = []
    for row in rows:
        if row.get("status") != "retained":
            continue
        review = row.get("correctness_review", {})
        if review.get("verdict") != "correct":
            raise ValueError(f"{task}: retained {row.get('candidate_path')} lacks correct spec review")
        if row.get("static_check") != "passed":
            raise ValueError(f"{task}: retained {row.get('candidate_path')} lacks structural validation")
        if len(row.get("runs", [])) != 3 or not all(run.get("passed") for run in row["runs"]):
            raise ValueError(f"{task}: retained {row.get('candidate_path')} lacks three C1 passes")
        target_results = row.get("target_mutant_results", [])
        if not target_results or not all(
            item.get("killed") is True
            and item.get("repeat_runs") == 3
            and len(item.get("repetition_results", [])) == 3
            and all(rep.get("killed") is True for rep in item["repetition_results"])
            for item in target_results
        ):
            raise ValueError(f"{task}: retained {row.get('candidate_path')} lacks triple target-mutant kills")
        relative = row["candidate_path"]
        candidate = response_tests.get(relative)
        if candidate is None or not isinstance(candidate.get("content"), str):
            raise ValueError(f"{task}: retained {relative} has no recoverable candidate content")
        content = candidate["content"]
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if row.get("content_sha256") != digest:
            raise ValueError(f"{task}: retained {relative} content hash mismatch")
        accepted.append({
            "filename": PurePosixPath(relative).name,
            "content": content,
            "content_sha256": digest,
            "stage": stage_dir.relative_to(OUT).as_posix(),
            "candidate_path": relative,
            "correctness_review": review,
            "target_mutant_ids": [item["mutant_id"] for item in target_results],
            "target_mutant_results": target_results,
            "c1_runs": row["runs"],
        })
    return accepted


def build_mg_final(base_by_task: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if MG_FINAL.exists():
        raise FileExistsError(f"refusing to overwrite final MG suite path: {MG_FINAL}")
    seed_audit = read_json(MG / "seed_audit.json")
    target_audit = read_json(MG / "seed_target_audit_summary.json")
    if seed_audit.get("status") != "complete" or seed_audit.get("retained_test_count") != 25:
        raise ValueError("MG seed audit is not the expected complete 25-test audit")
    if target_audit.get("status_counts") != {"triple_killed": 25}:
        raise ValueError("all 25 seed tests must have a triple-killed C1 target audit")
    seed_target_by_key = {
        (row.get("task_id"), row.get("candidate_test_path")): row
        for row in target_audit.get("records", [])
    }

    expansion_by_task: dict[str, list[dict[str, Any]]] = {}
    for task in sorted(base_by_task):
        wave1_dir = MG / "revalidation_exact_diff_v2" / task / "01"
        wave2_dir = MG / "revalidation_exact_diff_wave2" / task / "02"
        items = verified_candidate_records(task, wave1_dir) + verified_candidate_records(task, wave2_dir)
        if items:
            expansion_by_task[task] = items

    records = []
    total_added = 0
    seed_count = 0
    expansion_count = 0
    target_ids: set[str] = set()
    all_task_hashes: dict[str, str] = {}
    all_tasks = sorted(base_by_task)
    for task in all_tasks:
        package_root = PACKAGE_ROOT / task / "C1"
        package = read_json(package_root / "package.json")
        if package.get("task_id") != task or package.get("checkpoint_id") != "C1":
            raise ValueError(f"{task}: malformed C1 package identity")
        if package.get("base_tests_sha256") != base_by_task[task].get("base_tests_sha256"):
            raise ValueError(f"{task}: C1 package base hash differs from locked baseline audit")
        base_src = package_root / package["base_tests_path"]
        if tree_hash(base_src) != package["base_tests_sha256"]:
            raise ValueError(f"{task}: official C1 base tests do not match their package hash")

        out = MG_FINAL / task / "C1"
        out.mkdir(parents=True)
        shutil.copytree(filesystem_path(base_src), filesystem_path(out / "base_tests"))
        generated = out / "generated_tests"
        generated.mkdir()
        selected: list[dict[str, Any]] = []
        seed_root = MG / task / "C1"
        seed_manifest = read_json(seed_root / "suite_manifest.json")
        if seed_manifest.get("source_base_tests_sha256") != package["base_tests_sha256"]:
            raise ValueError(f"{task}: seed suite was built from another base test suite")
        seed_files = sorted((seed_root / "generated_tests").glob("*.py"))
        if len(seed_files) != seed_manifest.get("selected_generated_test_count"):
            raise ValueError(f"{task}: seed file count differs from the seed manifest")
        for src in seed_files:
            name = src.name
            if (generated / name).exists():
                raise ValueError(f"{task}: duplicate seed test filename {name}")
            shutil.copy2(filesystem_path(src), filesystem_path(generated / name))
            one_test_function(generated / name)
            candidate_path = f"generated_tests/{name}"
            audit = seed_target_by_key.get((task, candidate_path))
            if audit is None or audit.get("status") != "triple_killed":
                raise ValueError(f"{task}/{name}: no matching triple-killed seed target audit")
            mutant_id = audit["mutant_check"]["mutant_id"]
            target_ids.add(mutant_id)
            selected.append({
                "path": candidate_path,
                "sha256": sha256_file(generated / name),
                "source_stage": "frozen MG composite seed",
                "source_manifest": f"{(MG / task / 'C1' / 'suite_manifest.json').relative_to(OUT).as_posix()}",
                "source_target_audit": f"{(MG / 'seed_target_audit_summary.json').relative_to(OUT).as_posix()}",
                "target_mutant_ids": [mutant_id],
                "target_audit_status": "triple_killed",
                "target_audit_repeat_count": 3,
            })

        for item in expansion_by_task.get(task, []):
            name = item["filename"]
            if (generated / name).exists():
                raise ValueError(f"{task}: expansion test filename collides with another test: {name}")
            with open(filesystem_path(generated / name), "w", encoding="utf-8", newline="\n") as handle:
                handle.write(item["content"])
            one_test_function(generated / name)
            for mutant_id in item["target_mutant_ids"]:
                target_ids.add(mutant_id)
            selected.append({
                "path": f"generated_tests/{name}",
                "sha256": sha256_file(generated / name),
                "source_stage": item["stage"],
                "source_candidate_path": item["candidate_path"],
                "candidate_content_sha256": item["content_sha256"],
                "correctness_review": item["correctness_review"],
                "target_mutant_ids": item["target_mutant_ids"],
                "target_mutant_results": item["target_mutant_results"],
                "c1_candidate_runs": item["c1_runs"],
                "target_audit_status": "triple_killed",
                "target_audit_repeat_count": 3,
            })

        added = len(selected)
        total_added += added
        seed_count += len(seed_files)
        expansion_count += len(expansion_by_task.get(task, []))
        suite_sha = component_hash(out)
        all_task_hashes[task] = suite_sha
        write_json(out / "suite_manifest.json", {
            "format": "rq1-equal-test-count-suite/v1",
            "method": "mg_50",
            "task_id": task,
            "source_checkpoint": "C1",
            "status": "awaiting_final_composite_c1_validation",
            "validation_status": "pending",
            "source_workspace_revision": package["workspace_revision"],
            "source_base_tests_sha256": package["base_tests_sha256"],
            "selected_generated_test_count": added,
            "selected_tests": selected,
            "suite_sha256": suite_sha,
        })
        records.append({
            "task_id": task,
            "added_test_count": added,
            "seed_test_count": len(seed_files),
            "expansion_test_count": len(expansion_by_task.get(task, [])),
            "suite_sha256": suite_sha,
            "source_workspace_revision": package["workspace_revision"],
            "source_base_tests_sha256": package["base_tests_sha256"],
        })

    if seed_count != 25 or expansion_count != 14 or total_added != 39:
        raise ValueError(f"expected 25 seed + 14 expanded = 39, got {seed_count}+{expansion_count}={total_added}")
    if len(records) != 36:
        raise ValueError("MG final suite must include all 36 tasks")
    write_json(MG_FINAL / "cohort_manifest.json", {
        "format": "rq1-equal-test-count-cohort/v1",
        "status": "target_not_met_39_of_50_final_validation_pending",
        "method": "MG-50 requested; 39 accepted tests currently available",
        "target_added_tests": 50,
        "actual_added_tests": total_added,
        "seed_tests": seed_count,
        "expansion_tests": expansion_count,
        "task_count": 36,
        "tasks_with_additions": sum(row["added_test_count"] > 0 for row in records),
        "distinct_target_mutants": len(target_ids),
        "target_mutant_ids_sha256": hashlib.sha256("\n".join(sorted(target_ids)).encode("utf-8")).hexdigest(),
        "base_audit_sha256": sha256_file(BASE_AUDIT),
        "docker_image_id": EXPECTED_DOCKER,
        "future_checkpoint_information_used": False,
        "regression_outcomes_used": False,
        "suite_sha256_by_task": all_task_hashes,
        "reason_target_not_met": "After two C1-only generation waves under the preregistered per-task call and candidate caps, only 14 of 44 supplemental candidates passed correctness, structure, three-run baseline-aware C1 validation, and three-run target-mutant verification. The remaining 11 tests are not filled by relaxing criteria.",
        "records": records,
    })
    return {"added_tests": total_added, "seed_tests": seed_count, "expansion_tests": expansion_count, "tasks_with_additions": sum(row["added_test_count"] > 0 for row in records), "distinct_target_mutants": len(target_ids)}


def finalize_vanilla() -> dict[str, Any]:
    suite_root = OUT / "vanilla_50"
    cohort_path = suite_root / "cohort_manifest.json"
    cohort = read_json(cohort_path)
    validation = read_json(suite_root / "c1_validation_summary.json")
    if validation.get("task_count") != 36 or validation.get("added_test_count") != 50:
        raise ValueError("Vanilla-50 validation summary is incomplete or has a different test count")
    counts = validation.get("status_counts", {})
    if counts != {"stable_baseline_reused": 10, "stable_pass": 26}:
        raise ValueError(f"unexpected Vanilla-50 C1 validation statuses: {counts}")
    for record in validation["records"]:
        task = record["task_id"]
        manifest_path = suite_root / task / "C1" / "suite_manifest.json"
        manifest = read_json(manifest_path)
        manifest["status"] = "frozen"
        manifest["validation_status"] = record["status"]
        write_json(manifest_path, manifest)
    cohort["status"] = "frozen"
    cohort["frozen_added_test_count"] = 50
    cohort["validation_summary"] = "c1_validation_summary.json"
    cohort["validation_status_counts"] = counts
    cohort["sampling"]["validation_status"] = "stable_pass"
    cohort["suite_sha256_by_task"] = {
        task: read_json(suite_root / task / "C1" / "suite_manifest.json")["suite_sha256"]
        for task in sorted(cohort["suite_sha256_by_task"])
    }
    write_json(cohort_path, cohort)
    return {"added_tests": 50, "tasks_with_additions": 26, "status_counts": counts}


def main() -> None:
    if MG_FINAL.exists():
        raise FileExistsError(f"refusing to overwrite {MG_FINAL}")
    baseline = read_json(BASE_AUDIT)
    if baseline.get("status") != "complete" or baseline.get("task_count") != 36 or baseline.get("docker_image_id") != EXPECTED_DOCKER:
        raise ValueError("locked C1 baseline audit is incomplete or has a different Docker image")
    base_by_task = {row["task_id"]: row for row in baseline["records"]}
    if set(base_by_task) != {path.name for path in PACKAGE_ROOT.iterdir() if path.is_dir()}:
        raise ValueError("C1 checkpoint package task set differs from the locked 36-task baseline")
    vanilla = finalize_vanilla()
    mg = build_mg_final(base_by_task)
    print(json.dumps({"vanilla": vanilla, "mg": mg, "mg_final_root": str(MG_FINAL)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
