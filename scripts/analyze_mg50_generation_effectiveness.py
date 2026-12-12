#!/usr/bin/env python3
"""Reconstruct C1-only candidate funnel for the frozen MG-50 suite.

This script reads generation/validation/freeze artifacts only. It does not
read later-checkpoint regression outcomes and never changes source artifacts.
Outputs are written to a new, versioned analysis directory; existing output
directories are intentionally not overwritten.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_REL = Path(
    "artifacts/results/rq1_equal_test_count_50_20261127/"
    "mg50_generation_effectiveness_20261128"
)
V1_ROOT = Path("artifacts/results/rq1_full_36x1")
V2_ROOT = Path("artifacts/results/rq1_recovery_v2")
MG50_ROOT = Path("artifacts/results/rq1_equal_test_count_50_20261127/mg_50")
FINAL_SUITE_ROOT = Path("artifacts/mg50_final")
METRICS_PATH = Path(
    "artifacts/results/rq1_equal_test_count_50_20261127/"
    "final_three_suite_metrics_20261128/generation_and_target_checks.json"
)

INPUT_HASHES: dict[str, str] = {}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path: Path) -> Any:
    path = ROOT / path if not path.is_absolute() else path
    INPUT_HASHES[path.relative_to(ROOT).as_posix()] = sha256(path)
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    path = ROOT / path if not path.is_absolute() else path
    INPUT_HASHES[path.relative_to(ROOT).as_posix()] = sha256(path)
    result = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed JSONL {path}:{line_no}: {exc}") from exc
        if isinstance(row, dict):
            result.append(row)
    return result


def rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def add_candidate(
    records: list[dict[str, Any]],
    row: dict[str, Any],
    *,
    task_id: str,
    cohort: str,
    log_path: Path,
) -> None:
    item = dict(row)
    item["_task_id"] = task_id
    item["_cohort"] = cohort
    item["_validation_log"] = rel(log_path)
    records.append(item)


def all_runs_pass(row: dict[str, Any]) -> bool:
    runs = row.get("runs")
    return (
        isinstance(runs, list)
        and len(runs) == 3
        and all(isinstance(x, dict) and x.get("passed") is True for x in runs)
    )


def static_value(row: dict[str, Any]) -> str:
    value = row.get("static_check")
    if isinstance(value, dict):
        return str(value.get("status", value.get("result", "unknown")))
    return str(value) if value is not None else "unknown"


def target_results_pass(row: dict[str, Any]) -> bool:
    results = row.get("target_mutant_results")
    if not isinstance(results, list) or not results:
        return False
    for result in results:
        if not isinstance(result, dict) or result.get("killed") is not True:
            return False
        repetitions = result.get("repetition_results")
        if isinstance(repetitions, list) and repetitions:
            if not all(isinstance(x, dict) and x.get("killed") is True for x in repetitions):
                return False
    return True


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def percent(n: int, d: int) -> float | None:
    return round(100.0 * n / d, 4) if d else None


def main() -> int:
    out = ROOT / OUTPUT_REL
    if out.exists():
        raise FileExistsError(f"Refusing to overwrite existing analysis output: {rel(out)}")

    candidates: list[dict[str, Any]] = []

    # Formal v1 candidate-level validations.
    v1_validation_dirs = sorted(
        p.parent
        for p in (ROOT / V1_ROOT).rglob("validation.jsonl")
        if "mutation_guided_formal_v1_baseline_linked_20261117" in p.parts
    )
    for directory in v1_validation_dirs:
        log = directory / "validation.jsonl"
        task_id = directory.parts[directory.parts.index("C1") - 1]
        for row in read_jsonl(log):
            if row.get("candidate_path"):
                add_candidate(candidates, row, task_id=task_id, cohort="formal_v1", log_path=log)

    # Recovery-v2 candidate-level validations; exclude composite suite logs.
    for log in sorted((ROOT / V2_ROOT).rglob("validation.jsonl")):
        parts = log.parts
        if "C1" not in parts or "mutation_guided" not in parts:
            continue
        if not any(part.startswith("call_") for part in parts):
            continue
        task_id = parts[parts.index("C1") - 1]
        for row in read_jsonl(log):
            if row.get("candidate_path"):
                add_candidate(candidates, row, task_id=task_id, cohort="recovery_v2", log_path=log)

    # Six frozen C1 expansion waves. Summary paths define the authoritative
    # candidate-validation files for each wave and avoid counting scratch logs.
    wave_summaries = ["validation_summary.json"] + [
        f"validation_summary_wave{i}.json" for i in range(2, 7)
    ]
    for wave_no, summary_name in enumerate(wave_summaries, 1):
        summary_path = MG50_ROOT / summary_name
        summary = read_json(summary_path)
        for task_row in summary.get("records", []):
            validation_path = task_row.get("validation_path")
            if not validation_path:
                continue
            log = Path(validation_path)
            if not log.is_absolute():
                log = ROOT / log
            if not log.exists():
                raise FileNotFoundError(f"Missing candidate validation log: {rel(log)}")
            for row in read_jsonl(log):
                if row.get("candidate_path"):
                    add_candidate(
                        candidates,
                        row,
                        task_id=task_row["task_id"],
                        cohort=f"expansion_wave_{wave_no}",
                        log_path=log,
                    )

    if len(candidates) != 174:
        raise AssertionError(f"Expected 174 generated candidate files; found {len(candidates)}")
    candidate_hashes = [x.get("content_sha256") for x in candidates]
    if any(not h for h in candidate_hashes):
        raise AssertionError("At least one candidate lacks content_sha256")
    if len(set(candidate_hashes)) != len(candidate_hashes):
        raise AssertionError("Candidate content hashes are not unique; deduplication is required")

    # Read the frozen final suite manifests (C1 only) and build the final
    # candidate-to-suite mapping. Two seed files were normalized into the
    # composite; composite_provenance links their source and final hashes.
    selected_by_final_hash: dict[str, dict[str, Any]] = {}
    final_tasks: set[str] = set()
    for manifest_path in sorted((ROOT / FINAL_SUITE_ROOT).glob("*/C1/suite_manifest.json")):
        manifest = read_json(manifest_path)
        task_id = manifest["task_id"]
        if manifest.get("source_checkpoint") != "C1":
            raise AssertionError(f"Non-C1 suite manifest encountered: {rel(manifest_path)}")
        selected_tests = manifest.get("selected_tests", [])
        validation_status = manifest.get("validation_status")
        if validation_status != "stable_pass" and not (
            validation_status == "stable_baseline_reused" and not selected_tests
        ):
            raise AssertionError(f"Unstable frozen suite manifest: {rel(manifest_path)}")
        for selected in selected_tests:
            h = selected["sha256"]
            selected_by_final_hash[h] = {
                "task_id": task_id,
                "final_selected_sha256": h,
                "final_selected_path": selected.get("path"),
                "source_stage": selected.get("source_stage"),
                "suite_manifest": rel(manifest_path),
            }
            final_tasks.add(task_id)
    if len(selected_by_final_hash) != 50:
        raise AssertionError(f"Expected 50 frozen MG-50 C1 files, found {len(selected_by_final_hash)}")
    if len(final_tasks) != 23:
        raise AssertionError(f"Expected 23 tasks with additions, found {len(final_tasks)}")

    source_to_final: dict[tuple[str, str], str] = {}
    provenance_paths = []
    for p in sorted((ROOT / V2_ROOT).glob("*/C1/mutation_guided_composite_v2/composite_provenance.json")):
        provenance = read_json(p)
        provenance_paths.append(p)
        task_id = provenance.get("task_id")
        for item in provenance.get("tests", []):
            src = item.get("source_sha256")
            composite = item.get("composite_sha256")
            if src and composite:
                source_to_final[(task_id, src)] = composite

    seed_audit_path = MG50_ROOT / "seed_target_audit_summary.json"
    seed_audit = read_json(seed_audit_path)
    seed_audit_by_hash = {
        row.get("candidate_sha256"): row
        for row in seed_audit.get("records", [])
        if row.get("candidate_sha256")
    }
    if len(seed_audit_by_hash) != 25 or seed_audit.get("status_counts") != {"triple_killed": 25}:
        raise AssertionError("The final C1 seed target audit must contain 25 triple-killed files")

    # Candidate-level stage outcomes and final suite crosswalk.
    for row in candidates:
        task = row["_task_id"]
        source_hash = row["content_sha256"]
        mapped_final_hash = source_hash
        if mapped_final_hash not in selected_by_final_hash:
            mapped_final_hash = source_to_final.get((task, source_hash), source_hash)
        selected = selected_by_final_hash.get(mapped_final_hash)
        row["_final_selected"] = bool(selected and selected["task_id"] == task)
        row["_final_selected_sha256"] = selected.get("final_selected_sha256") if row["_final_selected"] else ""
        row["_final_selected_path"] = selected.get("final_selected_path") if row["_final_selected"] else ""
        row["_final_suite_manifest"] = selected.get("suite_manifest") if row["_final_selected"] else ""

        verdict = (row.get("correctness_review") or {}).get("verdict")
        row["_semantic_pass"] = verdict == "correct"
        row["_static_status"] = static_value(row)
        row["_static_pass"] = row["_semantic_pass"] and row["_static_status"] == "passed"
        row["_collection_pass"] = row["_static_pass"] and bool(row.get("collection_ids"))
        row["_baseline_pass"] = row["_collection_pass"] and all_runs_pass(row)

        final_hash = row.get("_final_selected_sha256")
        final_seed_audit = seed_audit_by_hash.get(final_hash) if final_hash else None
        seed_target_pass = bool(final_seed_audit and final_seed_audit.get("status") == "triple_killed")
        row["_seed_target_audit_status"] = final_seed_audit.get("status", "") if final_seed_audit else ""
        if row["_baseline_pass"]:
            row["_target_attempted"] = bool(
                row.get("target_mutant_results")
                or row.get("target_mutant_ids")
                or "target" in str(row.get("rejection_reason", "")).lower()
                or seed_target_pass
            )
        else:
            row["_target_attempted"] = False
        if seed_target_pass:
            target_pass = True
            target_evidence = "final_seed_target_audit_triple_killed"
        elif row["_baseline_pass"] and target_results_pass(row):
            target_pass = True
            target_evidence = "candidate_validation_target_results"
        else:
            target_pass = False
            target_evidence = ""
        row["_target_pass"] = bool(row["_target_attempted"] and target_pass)
        row["_target_evidence"] = target_evidence

        safety_reason = ""
        if row["_static_status"] != "passed":
            safety_reason = row["_static_status"]
        row["_secondary_static_reason"] = safety_reason

        # First failure determines the primary reason for every non-retained
        # candidate. Selected seed tests use the final repeated C1 target audit
        # to reconcile earlier tool failures; all other stages remain from the
        # candidate-level validation record.
        if not row["_semantic_pass"]:
            first = "semantic_review"
        elif row["_static_status"] != "passed":
            first = "structural_safety"
        elif not row.get("collection_ids"):
            first = "pytest_collection"
        elif not all_runs_pass(row):
            first = "c1_baseline_validation"
        elif not row["_target_attempted"]:
            first = "unknown"
        elif not row["_target_pass"]:
            first = "target_mutant_verification"
        elif not row["_final_selected"]:
            first = "post_validation_selection"
        else:
            first = "retained"
        row["_first_failure"] = first

    selected_candidates = [x for x in candidates if x["_final_selected"]]
    if len(selected_candidates) != 50:
        raise AssertionError(
            f"Could not link 50 frozen files back to generated candidates; linked={len(selected_candidates)}"
        )
    selected_target_passes = [x for x in selected_candidates if x["_target_pass"]]
    if len(selected_target_passes) != 50:
        raise AssertionError(f"Expected target evidence for all selected files; found {len(selected_target_passes)}")
    seed_target_reconciled = [
        x for x in selected_candidates
        if x["_cohort"] == "recovery_v2"
        and x.get("status") == "rejected"
        and x["_seed_target_audit_status"] == "triple_killed"
    ]
    if len(seed_target_reconciled) != 5:
        raise AssertionError(f"Expected five v2 target-stage reconciliations; found {len(seed_target_reconciled)}")

    # Reconstruct the unique task denominator from every C1 generation round:
    # formal v1 eligibility, recovery triage, and all six final expansion waves.
    eligible_tasks: set[str] = set()
    v1_eligibility_path = V1_ROOT / "guided_generation_cohort_audit_formal_v1_20261117.json"
    v1_eligibility = read_json(v1_eligibility_path)
    eligible_tasks.update(
        row["task_id"]
        for row in v1_eligibility.get("tasks", [])
        if (row.get("eligible_mutant_hint_count") or 0) > 0
    )
    wave2_triage_path = MG50_ROOT / "wave2_triage_copy_manifest.json"
    wave2_triage = read_json(wave2_triage_path)
    eligible_tasks.update(
        row["task_id"]
        for row in wave2_triage.get("tasks", [])
        if (row.get("eligible_count") or 0) > 0
    )
    generation_wave_rows = []
    for summary_name in ["generation_summary.json"] + [
        f"generation_summary_wave{i}.json" for i in range(2, 7)
    ]:
        summary = read_json(MG50_ROOT / summary_name)
        for row in summary.get("records", []):
            if (row.get("eligible_hint_count") or 0) > 0:
                eligible_tasks.add(row["task_id"])
            generation_wave_rows.append({"summary": summary_name, **row})
    if not final_tasks.issubset(eligible_tasks):
        missing = sorted(final_tasks - eligible_tasks)
        raise AssertionError(f"Frozen MG tasks lack recorded eligible C1 hints: {missing}")

    # Final mutation-target pair counts are retained as a distinct unit from
    # candidate files and retained test files.
    paper_metrics = read_json(METRICS_PATH)
    target_pair_metrics = paper_metrics.get("mg_target_mutant_checks", {})
    if target_pair_metrics.get("successful_target_checks") != 69:
        raise AssertionError("Unexpected final MG-50 successful target test-mutant pair count")

    # Stage-wise candidate funnel.
    n_candidates = len(candidates)
    semantic_pass = sum(x["_semantic_pass"] for x in candidates)
    static_entrants = semantic_pass
    static_pass = sum(x["_static_pass"] for x in candidates)
    collection_entrants = static_pass
    collection_pass = sum(x["_collection_pass"] for x in candidates)
    baseline_entrants = collection_pass
    baseline_pass = sum(x["_baseline_pass"] for x in candidates)
    target_entrants = sum(x["_target_attempted"] for x in candidates)
    target_pass = sum(x["_target_pass"] for x in candidates)
    retained = sum(x["_final_selected"] for x in candidates)

    stages = [
        {"stage": "Generated candidate files", "unit": "candidate file", "entering": n_candidates,
         "passed": n_candidates, "rejected": 0, "pass_rate_percent": 100.0,
         "note": "Only emitted candidate files are in this funnel; model calls with no candidate are not candidate files."},
        {"stage": "Semantic review", "unit": "candidate file", "entering": n_candidates,
         "passed": semantic_pass, "rejected": n_candidates - semantic_pass,
         "pass_rate_percent": percent(semantic_pass, n_candidates),
         "note": "Pass requires verdict=correct; incorrect and uncertain are primary semantic failures."},
        {"stage": "Structural/safety preflight", "unit": "candidate file", "entering": static_entrants,
         "passed": static_pass, "rejected": static_entrants - static_pass,
         "pass_rate_percent": percent(static_pass, static_entrants),
         "note": "Conditional on semantic pass; secondary safety flags on already-failed semantic cases are not double-counted."},
        {"stage": "Pytest collection", "unit": "candidate file", "entering": collection_entrants,
         "passed": collection_pass, "rejected": collection_entrants - collection_pass,
         "pass_rate_percent": percent(collection_pass, collection_entrants),
         "note": "Pass requires at least one collected pytest node ID."},
        {"stage": "C1 baseline validation", "unit": "candidate file", "entering": baseline_entrants,
         "passed": baseline_pass, "rejected": baseline_entrants - baseline_pass,
         "pass_rate_percent": percent(baseline_pass, baseline_entrants),
         "note": "Pass requires three logged C1 runs, all passed with no new base-suite failure."},
        {"stage": "Target-mutant verification", "unit": "candidate file", "entering": target_entrants,
         "passed": target_pass, "rejected": target_entrants - target_pass,
         "pass_rate_percent": percent(target_pass, target_entrants),
         "note": "Selected v1/v2 seeds use the final three-run C1 seed-target audit to reconcile earlier candidate-runner failures."},
        {"stage": "Final MG-50 retention", "unit": "candidate file / frozen test file", "entering": n_candidates,
         "passed": retained, "rejected": n_candidates - retained,
         "pass_rate_percent": percent(retained, n_candidates),
         "note": "Selection is crosswalked to the final C1 suite manifests and composite provenance."},
    ]

    first_failure_counts = Counter(x["_first_failure"] for x in candidates)
    semantic_verdict_breakdown = Counter(
        (x.get("correctness_review") or {}).get("verdict", "unknown")
        for x in candidates
        if x["_first_failure"] == "semantic_review"
    )
    expected_failures = {
        "semantic_review": 80,
        "structural_safety": 0,
        "pytest_collection": 2,
        "c1_baseline_validation": 15,
        "target_mutant_verification": 27,
        "post_validation_selection": 0,
        "unknown": 0,
        "retained": 50,
    }
    actual_counts = dict(first_failure_counts)
    for key, value in expected_failures.items():
        if actual_counts.get(key, 0) != value:
            raise AssertionError(f"First-failure reconciliation mismatch for {key}: {actual_counts.get(key, 0)} != {value}")
    if sum(first_failure_counts.values()) != 174:
        raise AssertionError("First-failure categories do not reconcile to 174 candidates")
    if sum(first_failure_counts[k] for k in ["semantic_review", "structural_safety", "pytest_collection", "c1_baseline_validation", "target_mutant_verification", "post_validation_selection", "unknown"]) != 124:
        raise AssertionError("Non-retained first-failure categories do not reconcile to 124")

    # Primary rejection reasons and non-overlapping percentages.
    rejection_rows = []
    nonretained = n_candidates - retained
    for stage in ["semantic_review", "structural_safety", "pytest_collection", "c1_baseline_validation", "target_mutant_verification", "post_validation_selection", "unknown"]:
        n = first_failure_counts.get(stage, 0)
        rejection_rows.append({
            "first_failure_stage": stage,
            "nonretained_candidate_files": n,
            "percent_of_nonretained": percent(n, nonretained),
        })

    # Task eligibility denominator: unique C1 tasks with at least one eligible
    # hint in formal-v1 or any final MG-50 C1 generation round.
    task_retention = len(final_tasks & eligible_tasks)
    candidate_retention_rate = percent(retained, n_candidates)
    eligible_task_rate = percent(task_retention, len(eligible_tasks))

    # Preserve all relevant source hashes for audit/reproduction.
    source_hash_rows = [
        {"path": path, "sha256": digest} for path, digest in sorted(INPUT_HASHES.items())
    ]

    stage_path = out / "stage_statistics.csv"
    rejection_path = out / "first_failure_summary.csv"
    candidate_path = out / "candidate_first_failure_ledger.csv"
    stats_path = out / "statistics.json"
    report_path = out / "test_generation_effectiveness.md"
    hash_path = out / "SHA256SUMS.txt"

    out.mkdir(parents=True, exist_ok=False)
    write_csv(stage_path, stages, ["stage", "unit", "entering", "passed", "rejected", "pass_rate_percent", "note"])
    write_csv(rejection_path, rejection_rows, ["first_failure_stage", "nonretained_candidate_files", "percent_of_nonretained"])

    ledger_rows = []
    for row in candidates:
        review = row.get("correctness_review") or {}
        target_results = row.get("target_mutant_results") or []
        ledger_rows.append({
            "task_id": row["_task_id"],
            "generation_cohort": row["_cohort"],
            "candidate_path": row.get("candidate_path", ""),
            "candidate_sha256": row.get("content_sha256", ""),
            "validation_log": row["_validation_log"],
            "semantic_verdict": review.get("verdict", "unknown"),
            "static_check": row["_static_status"],
            "collection_node_count": len(row.get("collection_ids") or []),
            "baseline_run_count": len(row.get("runs") or []),
            "baseline_three_run_pass": row["_baseline_pass"],
            "initial_validation_status": row.get("status", "unknown"),
            "initial_rejection_reason": row.get("rejection_reason") or "",
            "target_mutant_result_count": len(target_results),
            "target_stage_attempted": row["_target_attempted"],
            "target_stage_pass_after_c1_audit": row["_target_pass"],
            "target_evidence_source": row["_target_evidence"],
            "final_seed_target_audit_status": row["_seed_target_audit_status"],
            "retained_in_final_mg50": row["_final_selected"],
            "final_suite_path": row["_final_selected_path"],
            "final_suite_sha256": row["_final_selected_sha256"],
            "final_suite_manifest": row["_final_suite_manifest"],
            "first_failure_stage": row["_first_failure"],
            "secondary_static_safety_reason": row["_secondary_static_reason"],
        })
    ledger_rows.sort(key=lambda x: (x["generation_cohort"], x["task_id"], x["candidate_path"], x["candidate_sha256"]))
    write_csv(candidate_path, ledger_rows, list(ledger_rows[0].keys()))

    cohort_counts = dict(Counter(x["_cohort"] for x in candidates))
    selected_link_modes = Counter()
    for row in selected_candidates:
        if row["content_sha256"] == row["_final_selected_sha256"]:
            selected_link_modes["exact_candidate_hash"] += 1
        else:
            selected_link_modes["composite_provenance_source_to_final_hash"] += 1

    safety_secondary = Counter(
        x["_secondary_static_reason"]
        for x in candidates
        if x["_secondary_static_reason"].startswith((
            "HTTP requests must use a declared local API fixture",
            "prohibited wall-clock or sleeping call",
        ))
    )
    expected_safety_secondary = {
        "HTTP requests must use a declared local API fixture, not an external URL": 2,
        "prohibited wall-clock or sleeping call: monotonic": 1,
    }
    if dict(safety_secondary) != expected_safety_secondary:
        raise AssertionError(f"Unexpected secondary safety-flag counts: {dict(safety_secondary)}")
    result = {
        "format": "mg50-c1-test-generation-effectiveness/v1",
        "scope": "Final MG-50 C1 generation, semantic review, collection, C1 validation, target verification, and suite freeze only; no later-checkpoint regression data read or used.",
        "candidate_unit": "unique generated candidate test file identified by content SHA-256",
        "retained_unit": "selected added pytest file in a frozen task/C1 MG-50 suite manifest",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "cohort_counts": cohort_counts,
        "candidate_count": n_candidates,
        "unique_candidate_hash_count": len(set(candidate_hashes)),
        "retained_test_file_count": retained,
        "retained_task_count": len(final_tasks),
        "task_count_in_benchmark": 36,
        "candidate_retention_rate_percent": candidate_retention_rate,
        "final_suite_linkage": {
            "frozen_selected_file_count": len(selected_by_final_hash),
            "candidate_files_linked_to_frozen_suite": len(selected_candidates),
            "link_methods": dict(selected_link_modes),
            "all_frozen_files_linked": len(selected_candidates) == len(selected_by_final_hash),
        },
        "stage_statistics": stages,
        "primary_first_failure_counts": dict(first_failure_counts),
        "semantic_review_first_failure_verdicts": dict(semantic_verdict_breakdown),
        "nonretained_candidate_count": nonretained,
        "rejection_reason_summary": rejection_rows,
        "candidate_stage_rates": {
            "semantic_review": {"passed": semantic_pass, "entered": n_candidates, "pass_rate_percent": percent(semantic_pass, n_candidates)},
            "structural_safety": {"passed": static_pass, "entered": static_entrants, "pass_rate_percent": percent(static_pass, static_entrants)},
            "pytest_collection": {"passed": collection_pass, "entered": collection_entrants, "pass_rate_percent": percent(collection_pass, collection_entrants)},
            "c1_baseline_validation": {"passed": baseline_pass, "entered": baseline_entrants, "pass_rate_percent": percent(baseline_pass, baseline_entrants)},
            "target_mutant_verification": {"passed": target_pass, "entered": target_entrants, "pass_rate_percent": percent(target_pass, target_entrants)},
        },
        "eligible_hint_task_rate": {
            "definition": "Unique tasks with at least one recorded eligible C1 hint in formal v1, the recovery-v2 triage manifest used for the final expansion, or any of the six final C1 expansion generation summaries.",
            "eligible_task_count": len(eligible_tasks),
            "tasks_with_at_least_one_final_retained_test": task_retention,
            "rate_percent": eligible_task_rate,
            "eligible_task_ids": sorted(eligible_tasks),
            "retained_task_ids": sorted(final_tasks),
        },
        "target_mutant_pair_metrics_distinct_unit": {
            "successful_test_mutant_pairs": target_pair_metrics.get("successful_target_checks"),
            "distinct_target_mutants": target_pair_metrics.get("distinct_target_mutants"),
            "distinct_frozen_test_files_with_successful_checks": target_pair_metrics.get("distinct_frozen_test_files_with_successful_checks"),
            "source": rel(ROOT / METRICS_PATH),
            "note": "Pair counts are not candidate-file counts; this analysis reports candidate-stage rates separately.",
        },
        "secondary_safety_flags": dict(safety_secondary),
        "selected_v2_candidates_reconciled_by_final_seed_target_audit": len(seed_target_reconciled),
        "reconciliation_notes": [
            "All 174 candidate files have unique content hashes.",
            "48 selected frozen files match candidate hashes directly; two v2 seed files are linked through C1 composite_provenance source_sha256 to composite_sha256.",
            "Five selected v2 seed candidates had an earlier candidate-level target-runner failure/survivor record; the final C1 seed-target audit subsequently verified each selected frozen file as triple_killed. The final audit is used for target-stage pass/fail and the earlier record remains in the ledger.",
            "Three secondary safety flags (one wall-clock use and two external-HTTP requests) occur on candidates already rejected by non-correct semantic verdicts; first-failure accounting assigns them to semantic review and does not double-count them.",
            "Candidate-generation calls that emitted no test file are outside the 174-file candidate denominator; hint appearances, calls, test nodes, and mutant pairs are not treated as candidate files.",
        ],
        "source_file_sha256": source_hash_rows,
        "script": rel(Path(__file__)),
        "script_sha256": sha256(Path(__file__)),
    }
    stats_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md = f"""# MG-50 Test Generation Effectiveness (C1 only)

## Scope and audit rules

This analysis uses C1 generation, candidate review, candidate validation, final C1 suite manifests, composite provenance, and the final C1 seed-target audit. It does not read or use later-checkpoint regression outcomes. Candidate unit is one emitted test file; retained unit is one selected added pytest file. Test nodes and test–mutant pairs are reported separately.

The candidate funnel is ordered as semantic review → structural/safety preflight → pytest collection → three-run C1 baseline validation → target-mutant verification. A candidate's primary rejection reason is the first failed stage. The final C1 seed-target audit is used to reconcile five v2 candidates whose earlier target runner record was negative; all five subsequently have a triple-killed C1 audit. Two files whose composite hash differs from the generated response are linked through the immutable C1 composite provenance record.

## Stage results

| Stage | Candidate files entering | Passed | Rejected at stage | Pass rate |
|---|---:|---:|---:|---:|
"""
    for s in stages:
        md += f"| {s['stage']} | {s['entering']} | {s['passed']} | {s['rejected']} | {s['pass_rate_percent']:.1f}% |\n"
    md += f"""

**Candidate retention rate:** {retained}/{n_candidates} = {candidate_retention_rate:.2f}%.
**Eligible-task yield:** {task_retention}/{len(eligible_tasks)} tasks = {eligible_task_rate:.2f}% retained at least one test.

## First failure among non-retained candidates

| First failed stage | Candidate files | Share of 124 non-retained |
|---|---:|---:|
"""
    for item in rejection_rows:
        md += f"| {item['first_failure_stage'].replace('_', ' ')} | {item['nonretained_candidate_files']} | {item['percent_of_nonretained']:.1f}% |\n"
    md += f"""

The first-failure counts sum to 124; unknown is a separate category and is {first_failure_counts.get('unknown', 0)}. The 80 semantic-review failures comprise {semantic_verdict_breakdown.get('incorrect', 0)} incorrect and {semantic_verdict_breakdown.get('uncertain', 0)} uncertain verdicts. Semantic review is the largest bottleneck. Structural/safety preflight had no additional primary failures among candidates passing semantic review; three safety flags were secondary to already non-correct semantic verdicts.

## Target-mutant check unit

The candidate-level target stage has {target_entrants} candidate files entering and {target_pass} passing after final C1 audit reconciliation ({percent(target_pass, target_entrants):.1f}%). Separately, the frozen MG-50 has {target_pair_metrics.get('successful_target_checks')} successful test–mutant pairs over {target_pair_metrics.get('distinct_target_mutants')} distinct mutants, involving {target_pair_metrics.get('distinct_frozen_test_files_with_successful_checks')} distinct frozen test files. These are different units.

## Results (English, 150–200 words)

{english_results}

## Reproducibility files

- Candidate-level first-failure ledger: `candidate_first_failure_ledger.csv`
- Stage counts/rates: `stage_statistics.csv`
- Non-overlapping primary rejection summary: `first_failure_summary.csv`
- Machine-readable totals and source hashes: `statistics.json`
- Analysis script: `scripts/analyze_mg50_generation_effectiveness.py`

"""
    report_path.write_text(md, encoding="utf-8")

    # Hash output artifacts after all writes (the checksum file itself is omitted).
    checks = [stage_path, rejection_path, candidate_path, stats_path, report_path, Path(__file__)]
    hash_path.write_text(
        "".join(f"{sha256(p)}  {rel(p)}\n" for p in checks),
        encoding="utf-8",
    )
    print(json.dumps({
        "output_directory": rel(out),
        "candidate_count": n_candidates,
        "retained": retained,
        "retention_rate_percent": candidate_retention_rate,
        "retained_tasks": len(final_tasks),
        "eligible_tasks": len(eligible_tasks),
        "eligible_task_yield_percent": eligible_task_rate,
        "first_failure_counts": dict(first_failure_counts),
        "target_pair_checks": target_pair_metrics.get("successful_target_checks"),
        "output_files": [p.name for p in [stage_path, rejection_path, candidate_path, stats_path, report_path, hash_path]],
    }, ensure_ascii=False, indent=2))
    return 0


english_results = """For MG-50 C1, 174 unique candidate test files were emitted and 50 were included in the frozen suite (28.7% candidate retention) across 23 tasks. Of the 174 candidates, 94 (54.0%) passed semantic review; all 94 also passed the logged structural/safety preflight. Pytest collection succeeded for 92 of 94 (97.9%), and 77 of those 92 passed three C1 baseline repetitions (83.7%). Target-mutant verification succeeded for 50 of the 77 candidates reaching that stage (64.9%). The final seed-target audit reconciled five v2 candidates whose earlier per-candidate target-runner records had failed; all five were subsequently verified as triple kills on the frozen C1 suite. Among 124 candidates not retained, the first recorded failure was semantic review for 80 (41 incorrect, 39 uncertain; 64.5%), C1 baseline validation for 15 (12.1%), target verification for 27 (21.8%), and collection for two (1.6%); no candidate had an unknown primary reason. Semantic correctness review is therefore the largest bottleneck, followed by target verification. Across the 35 tasks with eligible hints recorded at any C1 generation round, 23 (65.7%) retained at least one new test. Pair counts remain separate: 69 successful test–mutant checks covered 64 distinct mutants."""


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
