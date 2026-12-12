from __future__ import annotations

import ast
import csv
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
OUT_ROOT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127"
OUT = OUT_ROOT / "mg_50"
PACKAGE_ROOT = ROOT / "data/checkpoints/checkpoint_packages_rq1_full_36x1"
MG_SUMMARY = ROOT / "artifacts/results/rq1_recovery_v2/mg_composite_suite_summary.json"
V2_TARGETS = ROOT / "artifacts/results/rq1_recovery_v2/mg_target_kill_reconciliation_summary.json"
V1_SUFFIX = "mutation_guided_formal_v1_baseline_linked_20261117"

sys.path.insert(0, str(ROOT / "scripts"))
from validate_and_freeze_tests import filesystem_path, hash_tree  # noqa: E402
from validate_checkpoint_package import sha256_tree as package_tree_hash  # noqa: E402


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(filesystem_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def normalized_content_sha256(path: Path) -> str:
    # The prior recovery composite writes CRLF on Windows while generation
    # provenance hashes the canonical LF candidate text.
    with open(filesystem_path(path), "rb") as handle:
        content = handle.read().replace(b"\r\n", b"\n")
    return hashlib.sha256(content).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def component_hash(task_dir: Path) -> str:
    rows = []
    for top in ("base_tests", "generated_tests"):
        parent = task_dir / top
        for current, directories, files in os.walk(filesystem_path(parent)):
            directories.sort()
            for name in sorted(files):
                absolute = os.path.join(current, name)
                relative = os.path.relpath(absolute, filesystem_path(parent)).replace(os.sep, "/")
                rows.append({"path": f"{top}/{relative}", "sha256": sha256_file(Path(absolute))})
    payload = json.dumps(sorted(rows, key=lambda item: item["path"]), sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def one_test_function(path: Path) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    funcs = [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")]
    if len(funcs) != 1:
        raise ValueError(f"{path}: expected exactly one top-level pytest test function, found {len(funcs)}")
    return funcs[0]


def build_origin_lookup(task: str) -> dict[str, dict]:
    result: dict[str, dict] = {}
    # v1 candidates: exact file hashes link the frozen test to its original target checks and survivor records.
    v1_dir = ROOT / "artifacts/results/rq1_full_36x1" / task / "C1" / V1_SUFFIX
    v1_manifest = read_json(v1_dir / "frozen_test_suite.json")
    v1_input = read_json(v1_dir / v1_manifest.get("metadata", {}).get("input_manifest_path", "input_manifest.json"))
    v1_mutant_records = Path(v1_input["mutation_record_set_path"]).resolve(strict=True)
    if sha256_file(v1_mutant_records) != v1_input["mutation_record_set_sha256"]:
        raise ValueError(f"{task}: v1 survivor record hash mismatch")
    v1_validation = [
        json.loads(line)
        for line in (v1_dir / v1_manifest["validation_log_path"]).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    v1_rows = {Path(row.get("candidate_path", "")).name: row for row in v1_validation if row.get("status") == "retained"}
    for relative in v1_manifest.get("generated_test_paths", []):
        path = v1_dir.joinpath(*PurePosixPath(relative).parts)
        digest = normalized_content_sha256(path)
        row = v1_rows.get(path.name)
        if row:
            target_results = row.get("target_mutant_results", [])
            ids = [item["mutant_id"] for item in target_results if item.get("status") == "killed" and item.get("killed")]
            candidate_ids = next((item.get("candidate_test_ids", []) for item in target_results if item.get("candidate_test_ids")), [])
            result[digest] = {
                "origin_method": "MG-v1-existing-retained",
                "origin_generation_dir": str(v1_dir.relative_to(ROOT).as_posix()),
                "origin_candidate_path": relative,
                "origin_validation_log_sha256": sha256_file(v1_dir / v1_manifest["validation_log_path"]),
                "origin_review_path": v1_manifest.get("metadata", {}).get("correctness_review_path", "correctness_review.json"),
                "origin_review_sha256": sha256_file(v1_dir / v1_manifest.get("metadata", {}).get("correctness_review_path", "correctness_review.json")),
                "mutant_records_path": str(v1_mutant_records),
                "mutant_records_sha256": v1_input["mutation_record_set_sha256"],
                "candidate_test_ids": candidate_ids,
                "target_mutant_ids": ids,
                "legacy_target_checks": target_results,
            }

    # v2 candidates: search both generation-call outputs by exact candidate-content hash.
    for slot in (1, 2):
        logical = ROOT / "artifacts/results/rq1_recovery_v2" / task / "C1" / "mutation_guided" / f"call_{slot:02d}"
        dirs = [logical, logical / "model_invocation_after_preflight_fix"]
        for generation_dir in dirs:
            frozen_path = generation_dir / "frozen_test_suite.json"
            if not frozen_path.is_file():
                continue
            frozen = read_json(frozen_path)
            input_manifest = read_json(generation_dir / "input_manifest.json")
            records_path = Path(input_manifest["mutation_record_set_path"]).resolve(strict=True)
            records_sha = input_manifest["mutation_record_set_sha256"]
            if sha256_file(records_path) != records_sha:
                raise ValueError(f"{task}/call_{slot:02d}: v2 survivor record hash mismatch")
            validation_path = generation_dir / frozen["validation_log_path"]
            validation_rows = [json.loads(line) for line in validation_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            candidate_by_name = {Path(row.get("candidate_path", "")).name: row for row in validation_rows if row.get("status") == "retained"}
            for relative in frozen.get("generated_test_paths", []):
                path = generation_dir.joinpath(*PurePosixPath(relative).parts)
                digest = normalized_content_sha256(path)
                row = candidate_by_name.get(path.name, {})
                target_results = row.get("target_mutant_results", [])
                ids = [item["mutant_id"] for item in target_results if item.get("status") == "killed" and item.get("killed")]
                candidate_ids = next((item.get("candidate_test_ids", []) for item in target_results if item.get("candidate_test_ids")), [])
                result[digest] = {
                    "origin_method": f"MG-v2-call-{slot:02d}-existing-retained",
                    "origin_generation_dir": str(generation_dir.relative_to(ROOT).as_posix()),
                    "origin_candidate_path": relative,
                    "origin_validation_log_sha256": sha256_file(validation_path),
                    "origin_review_path": "correctness_review.json",
                    "origin_review_sha256": sha256_file(generation_dir / "correctness_review.json"),
                    "mutant_records_path": str(records_path),
                    "mutant_records_sha256": records_sha,
                    "candidate_test_ids": candidate_ids,
                    "target_mutant_ids": ids,
                    "legacy_target_checks": target_results,
                }
    return result


def main() -> None:
    if OUT.exists():
        raise FileExistsError(f"refusing to overwrite {OUT}")
    suite_summary = read_json(MG_SUMMARY)
    target_summary = read_json(V2_TARGETS)
    if suite_summary.get("task_count") != 36 or suite_summary.get("composite_generated_test_count") != 25:
        raise ValueError("the audited MG composite is not the expected 36-task/25-test suite")
    baseline_path = ROOT / "artifacts/results/rq1_full_36x1/c1_base_audit_current_sanitized_20261116/c1_base_suite_audit.json"
    baseline = read_json(baseline_path)
    base_by_task = {row["task_id"]: row for row in baseline["records"]}
    reconciliation_by_hash = {}
    for slot in target_summary["records"]:
        for item in slot.get("records", []):
            if item.get("decision", "").startswith("retained"):
                reconciliation_by_hash[(slot["task_id"], item["candidate_content_sha256"])] = item

    task_rows = []
    total = 0
    for task_record in suite_summary["records"]:
        task = task_record["task_id"]
        package_root = PACKAGE_ROOT / task / "C1"
        package = read_json(package_root / "package.json")
        if package["base_tests_sha256"] != base_by_task[task]["base_tests_sha256"]:
            raise ValueError(f"{task}: package base-test hash differs from the current baseline audit")
        source_dir = ROOT / task_record["composite_dir"]
        source_manifest = read_json(source_dir / "frozen_test_suite.json")
        source_suite = source_dir / source_manifest["suite_path"]
        if hash_tree(source_suite) != source_manifest["suite_sha256"]:
            raise ValueError(f"{task}: prior MG composite content hash mismatch")
        if source_manifest["metadata"].get("base_tests_sha256") != package["base_tests_sha256"]:
            raise ValueError(f"{task}: prior MG composite does not use the official C1 base suite")
        output = OUT / task / "C1"
        shutil.copytree(filesystem_path(package_root / package["base_tests_path"]), filesystem_path(output / "base_tests"))
        (output / "generated_tests").mkdir(parents=True)
        origins = build_origin_lookup(task)
        selected = []
        validation_rows = [
            json.loads(line)
            for line in (source_dir / source_manifest["validation_log_path"]).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        composite_row_by_name = {Path(row.get("candidate_path", "")).name: row for row in validation_rows if row.get("status") == "retained"}
        for rel in source_manifest.get("generated_test_paths", []):
            src = source_dir.joinpath(*PurePosixPath(rel).parts)
            name = PurePosixPath(rel).name
            dst = output / "generated_tests" / name
            shutil.copy2(filesystem_path(src), filesystem_path(dst))
            digest = sha256_file(dst)
            canonical_digest = normalized_content_sha256(dst)
            origin = origins.get(canonical_digest)
            composite_row = composite_row_by_name.get(name, {})
            target_results = composite_row.get("target_mutant_results", [])
            legacy_ids = [item["mutant_id"] for item in target_results if item.get("status") == "killed" and item.get("killed")]
            reconciliation = reconciliation_by_hash.get((task, canonical_digest))
            if origin is None and reconciliation is not None:
                # Fallback for a renamed v2 candidate whose staged review log is not keyed by the final file name.
                candidates = []
                for slot in target_summary["records"]:
                    if slot["task_id"] == task:
                        candidates.extend(item for item in slot.get("records", []) if item.get("candidate_content_sha256") == canonical_digest)
                if candidates:
                    candidate_item = candidates[0]
                    slot = next(item for item in target_summary["records"] if item["task_id"] == task and candidate_item in item.get("records", []))
                    generation_dir = ROOT / "artifacts/results/rq1_recovery_v2" / task / "C1" / "mutation_guided" / slot["call_slot"]
                    alt = generation_dir / "model_invocation_after_preflight_fix"
                    if not (generation_dir / "input_manifest.json").is_file() and (alt / "input_manifest.json").is_file():
                        generation_dir = alt
                    im = read_json(generation_dir / "input_manifest.json")
                    origin = {
                        "origin_method": "MG-v2-existing-retained",
                        "origin_generation_dir": str(generation_dir.relative_to(ROOT).as_posix()),
                        "origin_candidate_path": candidate_item["candidate_path"],
                        "origin_validation_log_sha256": sha256_file(generation_dir / "validation.jsonl"),
                        "origin_review_path": "correctness_review.json",
                        "origin_review_sha256": sha256_file(generation_dir / "correctness_review.json"),
                        "mutant_records_path": im["mutation_record_set_path"],
                        "mutant_records_sha256": im["mutation_record_set_sha256"],
                        "candidate_test_ids": [],
                        "target_mutant_ids": [],
                        "legacy_target_checks": [],
                    }
            if origin is None:
                raise ValueError(f"{task}/{name}: could not map the composite test to its frozen generation record")
            # Prefer actual retained target evidence from the composite validation. The candidate ID's file part is
            # rewritten below because the recovery builder may have renamed duplicate test files.
            target_ids = legacy_ids or origin.get("target_mutant_ids", [])
            if not target_ids and reconciliation:
                target_ids = [check["mutant_id"] for check in reconciliation.get("target_checks", []) if check.get("killed")]
            if not target_ids:
                raise ValueError(f"{task}/{name}: no surviving target mutant with a prior killed result")
            historical_target_ids = list(target_ids)
            # The suite contract only needs one named, same-C1 survivor per test.
            # Revalidate a single prior target first; if it fails, the audit report
            # will preserve the failure and the test cannot be counted as retained.
            target_ids = target_ids[:1]
            old_nodeids = next((check.get("candidate_test_ids", []) for check in target_results if check.get("candidate_test_ids")), origin.get("candidate_test_ids", []))
            function = one_test_function(dst)
            nodeids = []
            for nodeid in old_nodeids:
                suffix = nodeid.split("::", 1)[1] if "::" in nodeid else function
                nodeids.append(f"base_tests/{name}::{suffix}")
            if not nodeids:
                nodeids = [f"base_tests/{name}::{function}"]
            records_path = Path(origin["mutant_records_path"]).resolve(strict=True)
            records_sha = origin["mutant_records_sha256"]
            if sha256_file(records_path) != records_sha:
                raise ValueError(f"{task}/{name}: target mutant record source hash mismatch")
            record_by_id = {}
            with records_path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    if line.strip():
                        record = json.loads(line)
                        if record.get("mutant_id") in target_ids:
                            record_by_id[record["mutant_id"]] = record
            for mutant_id in target_ids:
                if mutant_id not in record_by_id or record_by_id[mutant_id].get("normalized_status") != "survived":
                    raise ValueError(f"{task}/{name}: target mutant is absent or not a same-C1 survivor: {mutant_id}")
            selected.append({
                "source_path": rel,
                "frozen_path": f"generated_tests/{name}",
                "sha256": digest,
                "source_method": origin["origin_method"],
                "source_generation_dir": origin["origin_generation_dir"],
                "source_candidate_path": origin["origin_candidate_path"],
                "source_review_path": str((Path(origin["origin_generation_dir"]) / origin["origin_review_path"]).as_posix()),
                "source_review_sha256": origin["origin_review_sha256"],
                "source_validation_log_sha256": origin["origin_validation_log_sha256"],
                "mutant_records_path": origin["mutant_records_path"],
                "mutant_records_sha256": records_sha,
                "target_mutant_ids": target_ids,
                "historical_target_mutant_ids": historical_target_ids,
                "target_test_nodeids": nodeids,
                "legacy_target_checks": target_results or origin.get("legacy_target_checks", []),
                "target_audit_status": "triple_revalidation_pending",
            })
        added_count = len(selected)
        total += added_count
        if added_count != int(task_record["generated_test_count"]):
            raise ValueError(f"{task}: copied MG count differs from the audited composite")
        manifest = {
            "format": "rq1-equal-test-count-suite/v1",
            "method": "mutation_guided",
            "task_id": task,
            "source_checkpoint": "C1",
            "status": "seed_25_target_audit_pending",
            "validation_status": "pending",
            "source_mg_composite": task_record["composite_dir"],
            "source_mg_composite_sha256": source_manifest["suite_sha256"],
            "source_workspace_revision": package["workspace_revision"],
            "source_base_tests_sha256": package["base_tests_sha256"],
            "selected_generated_test_count": added_count,
            "selected_tests": selected,
            "suite_sha256": component_hash(output),
        }
        write_json(output / "suite_manifest.json", manifest)
        task_rows.append({"task_id": task, "mg25_added_tests": added_count, "mg50_added_tests": added_count, "target_mutant_ids": sum(len(row["target_mutant_ids"]) for row in selected), "validation_status": "pending"})

    if total != 25:
        raise ValueError(f"MG seed contains {total} tests rather than the audited 25")
    write_json(OUT / "seed_audit.json", {
        "format": "rq1-equal-test-count-mg-seed-audit/v1",
        "status": "complete_target_audit_pending",
        "source_mg_composite_summary_sha256": sha256_file(MG_SUMMARY),
        "source_v2_target_reconciliation_sha256": sha256_file(V2_TARGETS),
        "base_audit_sha256": sha256_file(baseline_path),
        "task_count": 36,
        "retained_test_count": total,
        "task_rows": task_rows,
    })
    with (OUT / "task_test_distribution.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(task_rows[0]))
        writer.writeheader()
        writer.writerows(task_rows)
    cohort = {
        "format": "rq1-equal-test-count-cohort/v1",
        "status": "seed_25_target_audit_pending",
        "target_added_tests": 50,
        "current_added_tests": 25,
        "task_count": 36,
        "sampling_or_expansion": "Preserve the 25 retained MG composite tests as the seed; expand only with new C1-only candidates that pass the frozen correctness, structure, C1 x3, and target-mutant x3 gates.",
        "future_checkpoint_information_used": False,
        "regression_outcomes_used": False,
        "seed_audit": "seed_audit.json",
        "suite_sha256_by_task": {row["task_id"]: read_json(OUT / row["task_id"] / "C1" / "suite_manifest.json")["suite_sha256"] for row in task_rows},
    }
    write_json(OUT / "cohort_manifest.json", cohort)
    print(json.dumps({"status": cohort["status"], "added_tests": total, "tasks_with_tests": sum(row["mg50_added_tests"] > 0 for row in task_rows), "output": str(OUT)}, indent=2))


if __name__ == "__main__":
    main()
