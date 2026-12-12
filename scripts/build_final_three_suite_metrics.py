"""Build the auditable final Original / Vanilla-50 / MG-50 metrics bundle."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "artifacts" / "results" / "rq1_equal_test_count_50_20261127"
EVAL = ROOT / "artifacts" / "results" / "rq1_full_36x1" / "eval_final_three_20261127"
ADJUDICATION = EVAL / "final_three_blinded_adjudication"
ADJUDICATION_SUPPLEMENT = EVAL / "final_three_generated_test_adjudication_supplement_20261128"
DUPLICATE_ADJUDICATION_SUPPLEMENT = EVAL / "final_three_duplicate_base_adjudication_supplement_20261128"
OUT = RESULTS / "final_three_suite_metrics_20261128"
MG_ROOT = RESULTS / "mg_50"
SUITE_ROOT = ROOT / "artifacts" / "results" / "rq1_full_36x1"
sys.path.insert(0, str(ROOT / "scripts"))
from validate_checkpoint_package import filesystem_path, package_path, walk_files

METHODS = ("original", "vanilla_llm", "mutation_guided")
LABELS = {
    "original": "Original",
    "vanilla_llm": "Vanilla-50",
    "mutation_guided": "MG-50",
}
SUFFIXES = {
    "vanilla_llm": "vanilla_llm_final50_20261127_v3",
    "mutation_guided": "mutation_guided_final50_20261127_v3",
}


def read_json(path: Path) -> Any:
    with open(filesystem_path(path), "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with open(filesystem_path(path), "r", encoding="utf-8-sig") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(filesystem_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def normalize_issue_key(value: str, fallback: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_") or fallback


def tree_hash_entries(entries: list[tuple[str, Path]]) -> str:
    """Match validate_checkpoint_package.sha256_tree without staging a copy."""
    digest = hashlib.sha256()
    for relative, path in sorted(entries, key=lambda item: item[0]):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        with open(filesystem_path(path), "rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
    return digest.hexdigest()


def frozen_overlay_hashes(cohort: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Recompute the exact flattened test overlays used by the longitudinal runner."""
    expected: dict[str, dict[str, str]] = {}
    for task in cohort["task_suites"]:
        package_root = ROOT / "data" / "checkpoints" / "checkpoint_packages_rq1_full_36x1" / task / "C1"
        package = read_json(package_root / "package.json")
        base = package_path(package_root, package["base_tests_path"], "base_tests_path")
        expected[task] = {"original": tree_hash_entries(walk_files(base))}
        for method, suffix in SUFFIXES.items():
            generation_dir = SUITE_ROOT / task / "C1" / suffix
            frozen = read_json(generation_dir / "frozen_test_suite.json")
            base_dir = generation_dir / PurePosixPath(frozen["base_suite_path"])
            entries = walk_files(base_dir)
            for relative in frozen.get("generated_test_paths", []):
                source = generation_dir / PurePosixPath(relative)
                entries.append((PurePosixPath(relative).name, source))
            expected[task][method] = tree_hash_entries(entries)
    return expected


def effective_verdict(review: dict[str, Any]) -> str:
    verdict = str(review.get("verdict", "inconclusive"))
    confidence = float(review.get("confidence") or 0)
    if verdict == "inconclusive" or bool(review.get("human_review_recommended")) or confidence < 0.80:
        return "inconclusive"
    return verdict


def verify_target_check(check: dict[str, Any]) -> bool:
    repetitions = check.get("repetition_results", [])
    return (
        check.get("status") == "killed"
        and check.get("killed") is True
        and check.get("repeat_runs") == 3
        and len(repetitions) == 3
        and all(
            row.get("status") == "killed"
            and row.get("killed") is True
            and row.get("source_changed") is True
            and row.get("candidate_failed") is True
            for row in repetitions
        )
    )


def aggregate_target_checks(generated_names: dict[str, dict[str, set[str]]]) -> dict[str, Any]:
    checks: set[tuple[str, str, str]] = set()
    mutants: set[tuple[str, str]] = set()
    test_ids: set[tuple[str, str]] = set()
    sources = Counter()
    seed_test_count = 0
    for manifest_path in MG_ROOT.glob("*/C1/suite_manifest.json"):
        manifest = read_json(manifest_path)
        task = manifest["task_id"]
        for selected in manifest.get("selected_tests", []):
            seed_test_count += 1
            audit_relative = selected.get("target_audit_record")
            if selected.get("target_audit_status") == "triple_killed" and audit_relative:
                audit = read_json(MG_ROOT / PurePosixPath(audit_relative))
                result = audit.get("mutant_check", {})
                if not verify_target_check(result):
                    raise ValueError(f"seed target audit is not a verified triple kill: {task}/{audit_relative}")
                if result.get("mutant_id") not in selected.get("target_mutant_ids", []):
                    raise ValueError(f"seed target audit ID mismatch: {task}/{audit_relative}")
                for test_id in result.get("candidate_test_ids", []):
                    mutant_id = str(result["mutant_id"])
                    checks.add((task, str(test_id), mutant_id))
                    mutants.add((task, mutant_id))
                    test_ids.add((task, str(test_id)))
                    sources["seed_current_target_audit"] += 1
            for legacy in selected.get("legacy_target_checks", []):
                if verify_target_check(legacy):
                    for test_id in legacy.get("candidate_test_ids", []):
                        mutant_id = str(legacy["mutant_id"])
                        checks.add((task, str(test_id), mutant_id))
                        mutants.add((task, mutant_id))
                        test_ids.add((task, str(test_id)))
                        sources["seed_legacy_triple_verified"] += 1

    wave_summaries = [
        "validation_summary.json",
        "validation_summary_wave2.json",
        "validation_summary_wave3.json",
        "validation_summary_wave4.json",
        "validation_summary_wave5.json",
        "validation_summary_wave6.json",
    ]
    expansion_test_count = 0
    for name in wave_summaries:
        path = MG_ROOT / name
        if not path.is_file():
            continue
        summary = read_json(path)
        for task_row in summary.get("records", []):
            if not task_row.get("retained_count"):
                continue
            validation_path = ROOT / PurePosixPath(task_row["validation_path"])
            for row in read_jsonl(validation_path):
                if row.get("status") != "retained":
                    continue
                expansion_test_count += 1
                if row.get("correctness_review", {}).get("verdict") != "correct":
                    raise ValueError(f"retained expansion test lacks a correct review: {validation_path}")
                if len(row.get("runs", [])) != 3 or not all(run.get("passed") is True for run in row["runs"]):
                    raise ValueError(f"retained expansion test lacks three passing C1 runs: {validation_path}")
                for result in row.get("target_mutant_results", []):
                    if not verify_target_check(result):
                        continue
                    for test_id in result.get("candidate_test_ids", []):
                        mutant_id = str(result["mutant_id"])
                        checks.add((task_row["task_id"], str(test_id), mutant_id))
                        mutants.add((task_row["task_id"], mutant_id))
                        test_ids.add((task_row["task_id"], str(test_id)))
                        sources["expansion_triple_verified"] += 1

    if seed_test_count != 25 or expansion_test_count != 25:
        raise ValueError(f"expected 25 seed + 25 expansion tests, got {seed_test_count}+{expansion_test_count}")
    verified_test_files: set[tuple[str, str]] = set()
    verified_test_rows = []
    for task, test_id, mutant_id in sorted(checks):
        filename = PurePosixPath(test_id.split("::", 1)[0].replace("\\", "/")).name
        if filename not in generated_names[task]["mutation_guided"]:
            raise ValueError(f"target-mutant check is not tied to a final frozen MG test: {task}/{test_id}")
        verified_test_files.add((task, filename))
        verified_test_rows.append({"task_id": task, "test_nodeid": test_id, "test_file": filename, "mutant_id": mutant_id})
    return {
        "definition": "A successful target check is a unique (task, frozen test node ID, surviving mutant ID) pair that passed three C1 baseline runs and killed the exact applied mutant in three fresh repeated runs.",
        "successful_target_checks": len(checks),
        "distinct_target_mutants": len(mutants),
        "tests_with_successful_target_checks": len(test_ids),
        "distinct_frozen_test_files_with_successful_checks": len(verified_test_files),
        "successful_check_pairs": verified_test_rows,
        "seed_tests": seed_test_count,
        "expansion_tests": expansion_test_count,
        "source_record_counts_before_pair_deduplication": dict(sources),
        "duplicate_pair_records_removed": sum(sources.values()) - len(checks),
        "original_and_vanilla": "not applicable: no target-mutant-guided verification mechanism",
    }


def aggregate_generation(cohort: dict[str, Any]) -> dict[str, Any]:
    generation_rows = list(csv.DictReader((RESULTS / "generation_comparison.csv").open(encoding="utf-8-sig", newline="")))
    vanilla = next(row for row in generation_rows if row["method"] == "Vanilla-50")
    selected_stages = {
        "existing_formal_seed_v1_plus_recovery_v2",
        "C1_only_expansion_wave1",
        "C1_only_expansion_wave2",
    }
    mg_rows = [row for row in generation_rows if row["stage"] in selected_stages]
    mg = {
        "candidates": sum(int(row["candidates"]) for row in mg_rows),
        "retained_before_final_freeze": sum(int(row["retained_after_validation"]) for row in mg_rows),
        "confirmed_generation_calls": sum(int(row["confirmed_model_calls"]) for row in mg_rows),
        "ambiguous_calls": sum(int(row["ambiguous_calls"]) for row in mg_rows),
        "known_input_tokens": sum(int(row["known_input_tokens"]) for row in mg_rows),
        "known_output_tokens": sum(int(row["known_output_tokens"]) for row in mg_rows),
        "stages": [{"stage": row["stage"], "candidates": int(row["candidates"]), "retained": int(row["retained_after_validation"]), "calls": int(row["confirmed_model_calls"]), "ambiguous_calls": int(row["ambiguous_calls"]), "input_tokens": int(row["known_input_tokens"]), "output_tokens": int(row["known_output_tokens"])} for row in mg_rows],
    }
    for wave in range(3, 7):
        generation = read_json(MG_ROOT / f"generation_summary_wave{wave}.json")
        validation = read_json(MG_ROOT / f"validation_summary_wave{wave}.json")
        mg["candidates"] += int(generation["candidate_files_emitted"])
        mg["retained_before_final_freeze"] += int(validation["retained_count"])
        mg["confirmed_generation_calls"] += int(generation["model_calls"])
        mg["known_input_tokens"] += int(generation["input_tokens"])
        mg["known_output_tokens"] += int(generation["output_tokens"])
        mg["stages"].append({"stage": f"C1_only_expansion_wave{wave}", "candidates": generation["candidate_files_emitted"], "retained": validation["retained_count"], "calls": generation["model_calls"], "ambiguous_calls": 0, "input_tokens": generation["input_tokens"], "output_tokens": generation["output_tokens"]})
    vanilla_result = {
        "candidates": int(vanilla["candidates"]),
        "preselection_retained": int(vanilla["retained_after_validation"]),
        "final_added_tests": cohort["methods"][1]["added_test_count"],
        "generation_calls": int(vanilla["confirmed_model_calls"]),
        "ambiguous_calls": int(vanilla["ambiguous_calls"]),
        "input_tokens": int(vanilla["known_input_tokens"]),
        "output_tokens": int(vanilla["known_output_tokens"]),
        "tasks_with_additions": cohort["methods"][1]["tasks_with_additions"],
        "selection": "50 of 65 retained tests selected with seed 20261127; no new Vanilla generation",
    }
    mg["final_added_tests"] = cohort["methods"][2]["added_test_count"]
    mg["tasks_with_additions"] = cohort["methods"][2]["tasks_with_additions"]
    mg["generation_budget_comparable_to_vanilla"] = False
    mg["accounting_note"] = "One wave-1 request is ambiguous and has unknown usage; token totals include captured calls only. Candidate-review calls are not included in generation-call/token totals."
    return {
        "comparison": "equal added-test count; not equal generation budget",
        "vanilla_50": vanilla_result,
        "mg_50": mg,
        "stale_inputs": [
            "task_test_distribution.csv still reports 39 MG tests / 21 tasks; final frozen suite files and evaluation hashes verify 50 / 23.",
            "generation_comparison.csv and mg_50/frozen_suite/cohort_manifest.json stop after wave 2; wave 3-6 records complete the final 50.",
        ],
    }


def build_event_results(
    cases: list[dict[str, Any]],
    checkpoint_order: dict[str, dict[str, int]],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    method_events: list[dict[str, Any]] = []
    by_group: dict[tuple[str, str, str], dict[int, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for case in cases:
        if case["effective_verdict"] != "confirmed_regression":
            continue
        task, checkpoint = case["task_id"], case["target_checkpoint"]
        issue = case["normalized_issue_key"]
        order = checkpoint_order[task].get(checkpoint)
        if order is None:
            raise ValueError(f"unknown checkpoint in confirmed case: {task}/{checkpoint}")
        for method in case["methods_detected"]:
            by_group[(method, task, issue)][order].append(case)
    for (method, task, issue), by_checkpoint in sorted(by_group.items()):
        indices = sorted(by_checkpoint)
        chain: list[int] = []
        for index in indices:
            if chain and index > chain[-1] + 1:
                method_events.append(make_method_event(method, task, issue, chain, by_checkpoint, checkpoint_order))
                chain = []
            chain.append(index)
        if chain:
            method_events.append(make_method_event(method, task, issue, chain, by_checkpoint, checkpoint_order))

    primary = cluster_method_events(method_events, max_checkpoint_distance=1)
    strict = cluster_method_events(method_events, max_checkpoint_distance=0)
    primary_rows = event_cluster_rows(primary, "UNION")
    strict_metrics = summarize_clusters(strict, "strict_same_checkpoint")
    primary_metrics = summarize_clusters(primary, "same_or_adjacent_checkpoint")
    primary_metrics["matching_rule"] = (
        "Cross-method method-episodes for the same task are merged when their normalized judge issue keys match, "
        "or when they share an identical official base-test node ID and occur at the same or adjacent target checkpoint. "
        "Within-method consecutive checkpoints are grouped by normalized issue key."
    )
    strict_metrics["matching_rule"] = (
        "Sensitivity analysis: cross-method method-episodes for the same task are merged when their normalized judge issue keys match, "
        "or when they share an identical official base-test node ID at the same target checkpoint. "
        "Within-method consecutive checkpoints are grouped by normalized issue key."
    )
    metrics = {"primary": primary_metrics, "strict_same_checkpoint_sensitivity": strict_metrics}
    return metrics, method_events, primary_rows, {"primary": primary, "strict": strict}


def make_method_event(method: str, task: str, issue: str, indices: list[int], by_checkpoint: dict[int, list[dict[str, Any]]], order: dict[str, dict[str, int]]) -> dict[str, Any]:
    selected = [case for index in indices for case in by_checkpoint[index]]
    return {
        "method": method,
        "task_id": task,
        "issue_key": issue,
        "checkpoint_indices": indices,
        "checkpoints": [checkpoint for checkpoint, idx in sorted(order[task].items(), key=lambda item: item[1]) if idx in indices],
        "cases": selected,
    }


def cluster_method_events(events: list[dict[str, Any]], max_checkpoint_distance: int) -> list[list[dict[str, Any]]]:
    parent = list(range(len(events)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[b] = a

    for left, first in enumerate(events):
        for right in range(left + 1, len(events)):
            second = events[right]
            if first["method"] == second["method"] or first["task_id"] != second["task_id"]:
                continue
            distance = min(abs(a - b) for a in first["checkpoint_indices"] for b in second["checkpoint_indices"])
            same_issue = first["issue_key"] == second["issue_key"]
            first_base_nodes = {
                case["test_nodeid"]
                for case in first["cases"]
                if case.get("origin_by_method", {}).get(first["method"]) == "base"
            }
            second_base_nodes = {
                case["test_nodeid"]
                for case in second["cases"]
                if case.get("origin_by_method", {}).get(second["method"]) == "base"
            }
            shared_base_test = bool(first_base_nodes & second_base_nodes)
            if distance <= max_checkpoint_distance and (same_issue or shared_base_test):
                union(left, right)
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for index, event in enumerate(events):
        groups[find(index)].append(event)
    return list(groups.values())


def event_cluster_rows(clusters: list[list[dict[str, Any]]], prefix: str) -> list[dict[str, Any]]:
    rows = []
    for index, cluster in enumerate(clusters, start=1):
        by_method: dict[str, dict[str, set[str]]] = {method: {"base": set(), "generated": set(), "cases": set(), "nodeids": set(), "checkpoints": set()} for method in METHODS}
        all_checkpoints: set[str] = set()
        for event in cluster:
            method = event["method"]
            by_method[method]["checkpoints"].update(event["checkpoints"])
            all_checkpoints.update(event["checkpoints"])
            for case in event["cases"]:
                by_method[method]["cases"].add(case["case_id"])
                by_method[method]["nodeids"].add(case["test_nodeid"])
                by_method[method][case["origin_by_method"][method]].add(case["test_nodeid"])
        detected = sorted(method for method in METHODS if by_method[method]["cases"])
        match_basis = set()
        for left_index, first in enumerate(cluster):
            for second in cluster[left_index + 1 :]:
                if first["method"] == second["method"]:
                    continue
                if first["issue_key"] == second["issue_key"]:
                    match_basis.add("same_normalized_judge_issue_key")
                first_base_nodes = {
                    case["test_nodeid"]
                    for case in first["cases"]
                    if case.get("origin_by_method", {}).get(first["method"]) == "base"
                }
                second_base_nodes = {
                    case["test_nodeid"]
                    for case in second["cases"]
                    if case.get("origin_by_method", {}).get(second["method"]) == "base"
                }
                if first_base_nodes & second_base_nodes:
                    match_basis.add("same_shared_base_test_nodeid")
        row: dict[str, Any] = {
            "event_id": f"{prefix}-{index:04d}",
            "task_id": cluster[0]["task_id"],
            "issue_key": cluster[0]["issue_key"],
            "first_target_checkpoint": min(all_checkpoints, key=lambda cp: next(e for e in cluster if cp in e["checkpoints"])["checkpoint_indices"][next(e["checkpoints"].index(cp) for e in cluster if cp in e["checkpoints"])]),
            "observed_checkpoints": sorted(all_checkpoints, key=lambda cp: min(e["checkpoint_indices"][e["checkpoints"].index(cp)] for e in cluster if cp in e["checkpoints"])),
            "methods_detected": detected,
            "cross_method_match_basis": sorted(match_basis),
            "case_ids": sorted({case["case_id"] for event in cluster for case in event["cases"]}),
        }
        for method in METHODS:
            slug = LABELS[method].lower().replace("-", "_")
            row[f"{slug}_detected"] = bool(by_method[method]["cases"])
            row[f"{slug}_generated_test_hit"] = bool(by_method[method]["generated"])
            row[f"{slug}_added_test_only"] = bool(by_method[method]["generated"] and not by_method[method]["base"])
            row[f"{slug}_test_nodeids"] = sorted(by_method[method]["nodeids"])
        rows.append(row)
    return rows


def summarize_clusters(clusters: list[list[dict[str, Any]]], match_rule: str) -> dict[str, Any]:
    rows = event_cluster_rows(clusters, "TMP")
    union_count = len(rows)
    methods = {}
    for method in METHODS:
        slug = LABELS[method].lower().replace("-", "_")
        detected = sum(row[f"{slug}_detected"] for row in rows)
        added_hit = sum(row[f"{slug}_generated_test_hit"] for row in rows)
        added_only = sum(row[f"{slug}_added_test_only"] for row in rows)
        additional = sum(row[f"{slug}_detected"] and not row["original_detected"] for row in rows) if method != "original" else 0
        methods[LABELS[method]] = {
            "detected_episodes": detected,
            "additional_episodes_vs_original": additional,
            "detection_rate_percent": (100 * detected / union_count) if union_count else 0.0,
            "episodes_hit_by_added_tests": added_hit,
            "added_test_only_episodes": added_only,
        }
    return {"matching_rule": match_rule, "confirmed_union_event_episodes": union_count, "methods": methods}


def normalized_review_issue(
    task: str,
    checkpoint: str,
    review: dict[str, Any],
    linked_observations: list[dict[str, Any]],
    fallback: str,
) -> str:
    issue_key = str(review.get("issue_key", ""))
    issue_material = str(review.get("issue_summary", "")) + " " + str(review.get("rationale", ""))
    observation_material = " ".join(str(item.get("failure_longrepr") or "") for item in linked_observations)
    if task == "textdrop" and checkpoint == "C4" and "indentationerror" in (issue_material + " " + observation_material).lower():
        return "textdrop_c4_target_startup_indentation_error"
    return normalize_issue_key(issue_key, fallback)


def canonicalize_base_case_rows(
    base_case_rows: list[dict[str, Any]],
    base_mapping: list[dict[str, Any]],
    duplicate_mapping: list[dict[str, Any]],
    duplicate_reviews: dict[str, dict[str, Any]],
    obs_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collapse identical official-test evidence and replace conflicting verdicts with one re-review."""
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for case in base_case_rows:
        key = (case["task_id"], case["target_checkpoint"], case["test_nodeid"], case["test_sha256"])
        groups[key].append(case)
    supplemental_by_key = {
        (row["task_id"], row["target_checkpoint"], row["test_nodeid"], row["test_sha256"]): row
        for row in duplicate_mapping
    }
    result = []
    for key, rows in sorted(groups.items()):
        rows = sorted(rows, key=lambda row: row["case_id"])
        supplement = supplemental_by_key.get(key)
        source_case_ids = sorted(row["case_id"] for row in rows)
        if supplement:
            if source_case_ids != sorted(supplement["source_case_ids"]):
                raise ValueError(f"duplicate adjudication source-case set mismatch for {key}")
            review = duplicate_reviews[supplement["case_id"]]
            expected_methods = sorted(supplement["prior_effective_verdicts_by_method"])
            actual_methods = sorted({method for row in rows for method in row["methods_detected"]})
            if expected_methods != actual_methods:
                raise ValueError(f"duplicate adjudication method mapping mismatch for {key}")
            review_source = "duplicate_conflict_supplement"
            review_case_id = supplement["case_id"]
        else:
            effective_verdicts = {row["effective_verdict"] for row in rows}
            if len(effective_verdicts) != 1:
                raise ValueError(f"unreviewed conflicting base-test verdicts remain for {key}")
            representative = rows[0]
            review = {
                "verdict": representative["judge_verdict"],
                "confidence": representative["confidence"],
                "human_review_recommended": representative["human_review_recommended"],
                "issue_key": representative["issue_key"],
                "issue_summary": representative["issue_summary"],
                "rationale": representative["rationale"],
            }
            review_source = "consistent_prior_reviews" if len(rows) > 1 else "prior_review"
            review_case_id = representative["case_id"]

        representative = rows[0]
        methods = sorted({method for row in rows for method in row["methods_detected"]})
        observation_ids = sorted({observation_id for row in rows for observation_id in row["observation_ids"]})
        suite_hashes = sorted({suite_hash for row in rows for suite_hash in row["suite_sha256"]})
        linked = [obs_by_id[observation_id] for observation_id in observation_ids]
        effective = effective_verdict(review)
        issue_key = str(review.get("issue_key", ""))
        result.append({
            **representative,
            "methods_detected": methods,
            "observation_ids": observation_ids,
            "suite_sha256": suite_hashes,
            "judge_verdict": str(review.get("verdict", "inconclusive")),
            "effective_verdict": effective,
            "confidence": float(review.get("confidence") or 0),
            "human_review_recommended": bool(review.get("human_review_recommended")),
            "issue_key": issue_key,
            "normalized_issue_key": normalized_review_issue(
                key[0], key[1], review, linked, representative["case_id"]
            ),
            "issue_summary": str(review.get("issue_summary", "")),
            "rationale": str(review.get("rationale", "")),
            "origin_by_method": {method: "base" for method in methods},
            "canonical_review_source": review_source,
            "review_case_id": review_case_id,
            "collapsed_source_case_ids": source_case_ids,
        })
    if set(supplemental_by_key) - set(groups):
        raise ValueError("duplicate adjudication supplement includes a group missing from prior cases")
    return result


def audit_longitudinal_reconciliation(
    observations: list[dict[str, Any]],
    run_records: list[dict[str, Any]],
    prior_case_rows: list[dict[str, Any]],
    final_case_rows: list[dict[str, Any]],
    obs_by_id: dict[str, dict[str, Any]],
    prior_mapped_obs_ids: set[str],
    generated_names: dict[str, dict[str, set[str]]],
    generated_mapping: list[dict[str, Any]],
    generated_reviews: dict[str, dict[str, Any]],
    generated_summary: dict[str, Any],
    generated_input_summary: dict[str, Any],
    duplicate_mapping: list[dict[str, Any]],
    duplicate_reviews: dict[str, dict[str, Any]],
    duplicate_summary: dict[str, Any],
    duplicate_input_summary: dict[str, Any],
) -> dict[str, Any]:
    generated_by_method: dict[str, Counter[str]] = {method: Counter() for method in ("vanilla_llm", "mutation_guided")}
    generated_observation_ids: set[str] = set()
    stable_generated_observation_ids: set[str] = set()
    for observation in observations:
        filename = PurePosixPath(observation["test_nodeid"].split("::", 1)[0].replace("\\", "/")).name
        status = str(observation.get("reproducibility", {}).get("status", "unknown"))
        for method in observation.get("methods_detected", []):
            if method not in generated_by_method or filename not in generated_names[observation["task_id"]][method]:
                continue
            generated_by_method[method][status] += 1
            generated_observation_ids.add(observation["observation_id"])
            if status == "stable_failure":
                stable_generated_observation_ids.add(observation["observation_id"])

    supplement_mapping = generated_mapping
    supplement_ids = {item for row in supplement_mapping for item in row["observation_ids"]}
    if supplement_ids != stable_generated_observation_ids:
        raise ValueError(
            "generated-test adjudication supplement does not exactly cover stable generated observations: "
            f"prepared={len(supplement_ids)}, expected={len(stable_generated_observation_ids)}"
        )
    if prior_mapped_obs_ids & generated_observation_ids:
        raise ValueError("legacy adjudication unexpectedly includes generated-test observations")
    if (
        generated_summary.get("status") != "complete"
        or generated_summary.get("case_count") != len(supplement_mapping)
        or generated_summary.get("review_count") != len(generated_reviews)
        or generated_summary.get("call_failure_count") != 0
        or set(generated_reviews) != {row["case_id"] for row in supplement_mapping}
        or generated_input_summary.get("status") != "ready"
        or generated_input_summary.get("source_observation_count") != len(observations)
    ):
        raise ValueError("generated-test blinded adjudication is incomplete or inconsistent")
    for row in supplement_mapping:
        case_path = ADJUDICATION_SUPPLEMENT / "cases" / f"{row['case_id']}.json"
        if sha256(case_path) != row["case_sha256"]:
            raise ValueError(f"generated-test supplemental case hash mismatch: {row['case_id']}")
        case = read_json(case_path)
        source_validation = case.get("source_checkpoint_validation", {})
        if source_validation.get("status") != "stable_pass" or source_validation.get("repeat_count") != 3:
            raise ValueError(f"generated-test supplemental case lacks three C1 passes: {row['case_id']}")
        if "methods_detected" in case or "method" in case:
            raise ValueError(f"method label leaked into blinded generated-test case: {row['case_id']}")
        linked = [obs_by_id[observation_id] for observation_id in row["observation_ids"]]
        if any(item["task_id"] != row["task_id"] or item["target_checkpoint"] != row["target_checkpoint"] for item in linked):
            raise ValueError(f"generated-test mapping disagrees with source observations: {row['case_id']}")
        linked_methods = sorted({method for item in linked for method in item["methods_detected"]})
        linked_hashes = sorted({item["suite_sha256"] for item in linked})
        if linked_methods != sorted(row["methods_detected"]) or linked_hashes != sorted(row["suite_sha256"]):
            raise ValueError(f"generated-test method/suite mapping mismatch: {row['case_id']}")
        filename = PurePosixPath(row["test_nodeid"].split("::", 1)[0].replace("\\", "/")).name
        if any(filename not in generated_names[row["task_id"]][method] for method in row["methods_detected"]):
            raise ValueError(f"generated-test mapping is not in the frozen suite: {row['case_id']}")

    generated_raw = Counter(str(row.get("verdict", "inconclusive")) for row in generated_reviews.values())
    generated_effective = Counter(effective_verdict(row) for row in generated_reviews.values())

    base_outcomes: dict[tuple[str, str, str], dict[str, tuple[str, str | None]]] = defaultdict(dict)
    for run in run_records:
        if run.get("status") != "complete":
            continue
        for method in run.get("methods", []):
            for test in run.get("tests", []):
                if not test.get("nodeid", "").startswith("base_tests/"):
                    continue
                base_outcomes[(run["task_id"], run["target_checkpoint"], test["nodeid"])][method] = (
                    str(test.get("outcome", "unknown")), test.get("longrepr")
                )
    fully_paired_base_tests = 0
    base_outcome_mismatches = []
    base_failure_text_mismatches = 0
    for key, outcomes in base_outcomes.items():
        if set(outcomes) != set(METHODS):
            continue
        fully_paired_base_tests += 1
        if len({value[0] for value in outcomes.values()}) > 1:
            base_outcome_mismatches.append({
                "task_id": key[0], "target_checkpoint": key[1], "test_nodeid": key[2],
                "outcomes": {method: value[0] for method, value in outcomes.items()},
            })
        if len({value[1] for value in outcomes.values()}) > 1:
            base_failure_text_mismatches += 1

    repeated_base_reviews: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for case in prior_case_rows:
        methods = [method for method in case["methods_detected"] if case.get("origin_by_method", {}).get(method) == "base"]
        if not methods:
            continue
        key = (case["task_id"], case["target_checkpoint"], case["test_nodeid"], case["test_sha256"])
        repeated_base_reviews[key].append(case)
    duplicate_review_groups = 0
    conflicting_review_groups = 0
    expected_conflict_keys = set()
    expected_conflict_sources: dict[tuple[str, str, str, str], list[str]] = {}
    for rows in repeated_base_reviews.values():
        if len(rows) < 2:
            continue
        method_verdicts: dict[str, set[str]] = defaultdict(set)
        for case in rows:
            for method in case["methods_detected"]:
                if case.get("origin_by_method", {}).get(method) == "base":
                    method_verdicts[method].add(case["effective_verdict"])
        duplicate_review_groups += 1
        all_verdicts = {verdict for values in method_verdicts.values() for verdict in values}
        if len(all_verdicts) > 1:
            conflicting_review_groups += 1
            key = (rows[0]["task_id"], rows[0]["target_checkpoint"], rows[0]["test_nodeid"], rows[0]["test_sha256"])
            expected_conflict_keys.add(key)
            expected_conflict_sources[key] = sorted(row["case_id"] for row in rows)

    actual_conflict_keys = {
        (row["task_id"], row["target_checkpoint"], row["test_nodeid"], row["test_sha256"])
        for row in duplicate_mapping
    }
    if (
        actual_conflict_keys != expected_conflict_keys
        or len(duplicate_mapping) != duplicate_input_summary.get("case_count")
        or duplicate_summary.get("status") != "complete"
        or duplicate_summary.get("case_count") != len(duplicate_mapping)
        or duplicate_summary.get("review_count") != len(duplicate_reviews)
        or duplicate_summary.get("call_failure_count") != 0
        or set(duplicate_reviews) != {row["case_id"] for row in duplicate_mapping}
        or duplicate_input_summary.get("method_labels_in_case_payload") is not False
    ):
        raise ValueError("duplicate-base adjudication supplement does not exactly cover conflicting groups")
    for row in duplicate_mapping:
        key = (row["task_id"], row["target_checkpoint"], row["test_nodeid"], row["test_sha256"])
        case_path = DUPLICATE_ADJUDICATION_SUPPLEMENT / "cases" / f"{row['case_id']}.json"
        if sha256(case_path) != row["case_sha256"] or sorted(row["source_case_ids"]) != expected_conflict_sources[key]:
            raise ValueError(f"duplicate-base supplemental mapping/hash mismatch: {row['case_id']}")
        case = read_json(case_path)
        if any(field in case for field in ("methods_detected", "method", "suite_sha256")):
            raise ValueError(f"method-specific metadata leaked into duplicate-base case {row['case_id']}")
        source_rows = [item for item in prior_case_rows if item["case_id"] in row["source_case_ids"]]
        linked = [obs_by_id[observation_id] for observation_id in row["observation_ids"]]
        if len(source_rows) != len(row["source_case_ids"]):
            raise ValueError(f"duplicate-base source case is missing: {row['case_id']}")
        if {value for item in source_rows for value in item["observation_ids"]} != set(row["observation_ids"]):
            raise ValueError(f"duplicate-base source observation mismatch: {row['case_id']}")
        if {value for item in source_rows for value in item["suite_sha256"]} != set(row["suite_sha256"]):
            raise ValueError(f"duplicate-base source suite hash mismatch: {row['case_id']}")
        if any(item["task_id"] != row["task_id"] or item["target_checkpoint"] != row["target_checkpoint"] for item in linked):
            raise ValueError(f"duplicate-base mapping disagrees with observations: {row['case_id']}")

    duplicate_raw = Counter(str(row.get("verdict", "inconclusive")) for row in duplicate_reviews.values())
    duplicate_effective = Counter(effective_verdict(row) for row in duplicate_reviews.values())
    final_base_keys = {
        (case["task_id"], case["target_checkpoint"], case["test_nodeid"], case["test_sha256"])
        for case in final_case_rows
        if any(case.get("origin_by_method", {}).get(method) == "base" for method in case["methods_detected"])
    }
    final_base_verdicts: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    for case in final_case_rows:
        if any(case.get("origin_by_method", {}).get(method) == "base" for method in case["methods_detected"]):
            final_base_verdicts[(case["task_id"], case["target_checkpoint"], case["test_nodeid"], case["test_sha256"])].add(case["effective_verdict"])
    if any(len(verdicts) > 1 for verdicts in final_base_verdicts.values()):
        raise ValueError("conflicting base-test verdicts remain after canonicalization")
    unmapped_ids = sorted(set(obs_by_id) - (prior_mapped_obs_ids | supplement_ids))
    unmapped_details = [
        {
            "observation_id": observation_id,
            "task_id": obs_by_id[observation_id]["task_id"],
            "target_checkpoint": obs_by_id[observation_id]["target_checkpoint"],
            "test_nodeid": obs_by_id[observation_id]["test_nodeid"],
            "reproducibility_status": obs_by_id[observation_id].get("reproducibility", {}).get("status"),
            "failure_excerpt": str(obs_by_id[observation_id].get("failure_longrepr", ""))[:500],
        }
        for observation_id in unmapped_ids
    ]
    if len(unmapped_details) != 1 or unmapped_details[0]["reproducibility_status"] != "infrastructure_error":
        raise ValueError("the only source observation outside adjudication is not the expected infrastructure error")
    indentation_observation_ids = {
        row["observation_id"] for row in observations
        if row["task_id"] == "textdrop" and row["target_checkpoint"] == "C4"
        and "indentationerror" in str(row.get("failure_longrepr", "")).lower()
    }
    indentation_cases = [
        row for row in final_case_rows
        if row["task_id"] == "textdrop" and row["target_checkpoint"] == "C4"
        and set(row["observation_ids"]) & indentation_observation_ids
    ]

    generated_statuses = {
        LABELS[method]: dict(counts)
        for method, counts in generated_by_method.items()
    }
    return {
        "generated_test_candidate_observations_by_method_and_status": generated_statuses,
        "generated_test_observations_total": len(generated_observation_ids),
        "generated_test_stable_failure_observations": len(stable_generated_observation_ids),
        "legacy_adjudication_mapped_generated_observations": len(prior_mapped_obs_ids & generated_observation_ids),
        "supplemental_generated_test_adjudication": {
            "status": "complete",
            "case_count": len(supplement_mapping),
            "observation_count": len(supplement_ids),
            "raw_verdict_counts": dict(generated_raw),
            "effective_verdict_counts": dict(generated_effective),
            "summary_path": str(ADJUDICATION_SUPPLEMENT.relative_to(ROOT)),
            "manifest_sha256": generated_input_summary["manifest_sha256"],
            "llm_judge_summary_sha256": sha256(ADJUDICATION_SUPPLEMENT / "llm_judge_summary.json"),
        },
        "shared_base_test_execution_consistency": {
            "task_checkpoint_test_rows_paired_across_all_methods": fully_paired_base_tests,
            "rows_with_outcome_mismatch": len(base_outcome_mismatches),
            "rows_with_raw_failure_text_mismatch": base_failure_text_mismatches,
            "mismatch_examples": base_outcome_mismatches[:10],
        },
        "duplicate_base_evidence_adjudication_consistency": {
            "same_task_checkpoint_test_source_groups_with_multiple_case_reviews_before_reconciliation": duplicate_review_groups,
            "groups_with_conflicting_effective_verdicts_before_reconciliation": conflicting_review_groups,
            "conflicting_groups_remaining_after_reconciliation": sum(len(values) > 1 for values in final_base_verdicts.values()),
            "canonical_base_test_evidence_groups_after_reconciliation": len(final_base_keys),
            "supplemental_blind_re_review": {
                "status": "complete",
                "case_count": len(duplicate_mapping),
                "source_case_count": duplicate_input_summary["source_case_count"],
                "raw_verdict_counts": dict(duplicate_raw),
                "effective_verdict_counts": dict(duplicate_effective),
                "summary_path": str(DUPLICATE_ADJUDICATION_SUPPLEMENT.relative_to(ROOT)),
                "llm_judge_summary_sha256": sha256(DUPLICATE_ADJUDICATION_SUPPLEMENT / "llm_judge_summary.json"),
            },
        },
        "observation_reconciliation": {
            "total_candidate_observations": len(observations),
            "prior_adjudication_mapped_observations": len(prior_mapped_obs_ids),
            "newly_adjudicated_generated_observations": len(supplement_ids),
            "union_mapped_observations": len(prior_mapped_obs_ids | supplement_ids),
            "unmapped_observations": len(set(obs_by_id) - (prior_mapped_obs_ids | supplement_ids)),
            "unmapped_observation_ids": unmapped_ids,
            "unmapped_observation_details": unmapped_details,
        },
        "textdrop_c4_indentationerror_review": {
            "source_observation_count": len(indentation_observation_ids),
            "canonical_test_evidence_cases": len(indentation_cases),
            "effective_verdict_counts": dict(Counter(row["effective_verdict"] for row in indentation_cases)),
            "issue_key": "textdrop_c4_target_startup_indentation_error",
            "note": "These target-startup errors were reviewed as official base-test evidence; they are not the separate unmapped file_backup infrastructure error.",
        },
        "legacy_exclusion_reinterpretation": (
            "The prior preparer classified all flattened base_tests/ node IDs as official base tests. "
            "Generated tests are also mounted under base_tests/ by the longitudinal runner. "
            "The 85 stable generated-test failures were therefore excluded by the official-base C1 pass filter and are now reviewed. "
            "One separate file_backup/C4 observation is an infrastructure error and remains outside semantic adjudication."
        ),
    }


def main() -> int:
    if not OUT.is_dir() or not (OUT / "mutation_pairwise_comparison.json").is_file():
        raise FileNotFoundError("Expected the separately audited mutation_pairwise_comparison.json in the fresh output directory")
    cohort = read_json(RESULTS / "final_three_suite_evaluation_manifest_v2.json")
    evaluation_summary = read_json(EVAL / "evaluation_summary.json")
    evaluation_config = read_json(EVAL / "evaluation_config.json")
    adjudication_summary = read_json(ADJUDICATION / "summary.json")
    judge_summary = read_json(ADJUDICATION / "llm_judge_summary.json")
    mapping = read_json(ADJUDICATION / "private_case_mapping.json")
    judge_reviews = read_json(ADJUDICATION / "llm_judge_reviews.json")["reviews"]
    generated_input_summary = read_json(ADJUDICATION_SUPPLEMENT / "summary.json")
    generated_judge_summary = read_json(ADJUDICATION_SUPPLEMENT / "llm_judge_summary.json")
    generated_mapping = read_json(ADJUDICATION_SUPPLEMENT / "private_case_mapping.json")
    generated_reviews = read_json(ADJUDICATION_SUPPLEMENT / "llm_judge_reviews.json")["reviews"]
    duplicate_input_summary = read_json(DUPLICATE_ADJUDICATION_SUPPLEMENT / "summary.json")
    duplicate_judge_summary = read_json(DUPLICATE_ADJUDICATION_SUPPLEMENT / "llm_judge_summary.json")
    duplicate_mapping = read_json(DUPLICATE_ADJUDICATION_SUPPLEMENT / "private_case_mapping.json")
    duplicate_reviews = read_json(DUPLICATE_ADJUDICATION_SUPPLEMENT / "llm_judge_reviews.json")["reviews"]
    observations = read_jsonl(EVAL / "candidate_failure_observations.jsonl")
    run_records = read_jsonl(EVAL / "evaluation_runs.jsonl")
    units = read_json(ROOT / "config" / "rq1_full_36x1_candidate_units.json")["units"]
    coverage_summary = read_json(RESULTS / "coverage_final_three_v2" / "coverage_summary.json")
    coverage_csv = list(csv.DictReader((RESULTS / "coverage_final_three_v2" / "coverage_task_results.csv").open(encoding="utf-8-sig", newline="")))
    vanilla_mutation = read_json(RESULTS / "mutation_score_final_three" / "vanilla_50_source_verified_v2" / "evaluation_summary.json")
    mg_mutation = read_json(RESULTS / "mutation_score_final_three" / "mg_50_source_verified_v2" / "evaluation_summary.json")
    mutation_pairs = read_json(OUT / "mutation_pairwise_comparison.json")

    if cohort["comparison"].get("equal_added_test_count") is not True or cohort["comparison"].get("equal_generation_budget") is not False:
        raise ValueError("final comparison manifest does not describe the expected equal-test-count design")
    task_ids = set(cohort["task_suites"])
    if len(task_ids) != 36 or len(units) != 36:
        raise ValueError("expected the frozen 36-task cohort")
    checkpoint_order = {unit["task_id"]: {checkpoint: index for index, checkpoint in enumerate(unit["target_checkpoints"])} for unit in units}
    pair_count = sum(len(unit["target_checkpoints"]) for unit in units)
    if pair_count != 160:
        raise ValueError(f"expected 160 task-checkpoint pairs, found {pair_count}")

    # Validate frozen suites and per-task distribution from current suite contents, not the older 39-test CSV.
    generated_names: dict[str, dict[str, set[str]]] = {task: {"original": set(), "vanilla_llm": set(), "mutation_guided": set()} for task in task_ids}
    distribution_rows = []
    for task, task_record in cohort["task_suites"].items():
        row = {"task_id": task}
        for method, method_key in (("original", "Original"), ("vanilla_llm", "Vanilla-50"), ("mutation_guided", "MG-50")):
            expected = task_record["methods"][method_key]
            if method == "original":
                count, suite_hash = 0, expected["suite_sha256"]
            else:
                frozen_path = SUITE_ROOT / task / "C1" / SUFFIXES[method] / "frozen_test_suite.json"
                frozen = read_json(frozen_path)
                count = len(frozen.get("generated_test_paths", []))
                suite_hash = frozen.get("suite_sha256")
                generated_names[task][method] = {PurePosixPath(value).name for value in frozen.get("generated_test_paths", [])}
            if count != expected["added_test_count"] or suite_hash != expected["suite_sha256"]:
                raise ValueError(f"frozen suite/manifest mismatch for {task}/{method_key}")
            row[f"{method_key.lower().replace('-', '_')}_added_tests"] = count
            row[f"{method_key.lower().replace('-', '_')}_suite_sha256"] = suite_hash
            row[f"{method_key.lower().replace('-', '_')}_validation_status"] = expected.get("validation_status")
        distribution_rows.append(row)
    if sum(row["vanilla_50_added_tests"] for row in distribution_rows) != 50 or sum(row["mg_50_added_tests"] for row in distribution_rows) != 50:
        raise ValueError("final frozen suites must contain exactly 50 additions each")

    # Confirm that all 380 actual test-suite executions used the current frozen suite contents.
    overlay_hashes = frozen_overlay_hashes(cohort)
    bad_hash_assignments = []
    run_keys = set()
    pair_methods: dict[tuple[str, str], set[str]] = defaultdict(set)
    for run in run_records:
        if run.get("status") not in {"complete", "infrastructure_error", "timeout"}:
            raise ValueError(f"unexpected or missing longitudinal run status: {run.get('status')}")
        task, checkpoint, digest = run["task_id"], run["target_checkpoint"], run["suite_sha256"]
        run_keys.add((task, checkpoint, digest))
        pair_methods[(task, checkpoint)].update(run.get("methods", []))
        for method in run.get("methods", []):
            if digest != overlay_hashes[task][method]:
                bad_hash_assignments.append({"task_id": task, "target_checkpoint": checkpoint, "method": method, "actual": digest, "expected": overlay_hashes[task][method]})
    expected_run_count = sum(len(set(hashes.values())) * len(checkpoint_order[task]) for task, hashes in overlay_hashes.items())
    if bad_hash_assignments or len(run_keys) != expected_run_count or len(run_keys) != 380:
        raise ValueError(f"longitudinal suite hash audit failed: mismatches={len(bad_hash_assignments)}, runs={len(run_keys)}, expected={expected_run_count}")
    if set(pair_methods) != {(unit["task_id"], cp) for unit in units for cp in unit["target_checkpoints"]}:
        raise ValueError("longitudinal run records do not cover all 160 checkpoint pairs")

    if judge_summary.get("status") != "complete" or judge_summary.get("call_failure_count") != 0 or len(judge_reviews) != 1050:
        raise ValueError("LLM adjudication is incomplete or malformed")
    reviews_by_id = {row["case_id"]: row for row in judge_reviews}
    mapping_by_id = {row["case_id"]: row for row in mapping}
    if len(reviews_by_id) != len(judge_reviews) or set(reviews_by_id) != set(mapping_by_id):
        raise ValueError("judge review and private mapping IDs do not match uniquely")
    obs_by_id = {row["observation_id"]: row for row in observations}
    if len(obs_by_id) != len(observations):
        raise ValueError("duplicate candidate observation IDs")
    mapped_obs_ids = {value for row in mapping for value in row["observation_ids"]}
    excluded_observations = len(observations) - len(mapped_obs_ids)
    if excluded_observations != adjudication_summary["excluded_nonreproducible_observation_count"] + adjudication_summary["excluded_base_test_observation_count_not_stable_on_c1"]:
        raise ValueError("candidate observation exclusions do not reconcile to the blinded adjudication input")
    if not mapped_obs_ids <= set(obs_by_id):
        raise ValueError("private mapping refers to missing candidate observations")

    prior_case_rows = []
    prior_case_observation_count = 0
    for case_id, private in sorted(mapping_by_id.items()):
        case_path = ADJUDICATION / "cases" / f"{case_id}.json"
        if sha256(case_path) != private["case_sha256"]:
            raise ValueError(f"blinded case hash mismatch for {case_id}")
        linked = [obs_by_id[observation_id] for observation_id in private["observation_ids"]]
        prior_case_observation_count += len(linked)
        if any(row["task_id"] != private["task_id"] or row["target_checkpoint"] != private["target_checkpoint"] for row in linked):
            raise ValueError(f"case mapping disagrees with its source observations: {case_id}")
        linked_methods = sorted({method for observation in linked for method in observation["methods_detected"]})
        if linked_methods != sorted(private["methods_detected"]):
            raise ValueError(f"case method mapping disagrees with source observations: {case_id}")
        linked_suite_hashes = sorted({observation["suite_sha256"] for observation in linked})
        if linked_suite_hashes != sorted(private["suite_sha256"]):
            raise ValueError(f"case suite hash mapping disagrees with source observations: {case_id}")
        review = reviews_by_id[case_id]
        effective = effective_verdict(review)
        issue_key = str(review.get("issue_key", ""))
        issue_material = str(review.get("issue_summary", "")) + " " + str(review.get("rationale", ""))
        observation_material = " ".join(str(item.get("failure_longrepr") or "") for item in linked)
        if private["task_id"] == "textdrop" and private["target_checkpoint"] == "C4" and "indentationerror" in (issue_material + " " + observation_material).lower():
            normalized = "textdrop_c4_target_startup_indentation_error"
        else:
            normalized = normalize_issue_key(issue_key, case_id)
        origin_by_method = {}
        test_filename = PurePosixPath(private["test_nodeid"].split("::", 1)[0].replace("\\", "/")).name
        for method in private["methods_detected"]:
            origin_by_method[method] = "generated" if test_filename in generated_names[private["task_id"]][method] else "base"
        prior_case_rows.append({
            **private,
            "judge_verdict": str(review.get("verdict", "inconclusive")),
            "effective_verdict": effective,
            "confidence": float(review.get("confidence") or 0),
            "human_review_recommended": bool(review.get("human_review_recommended")),
            "issue_key": issue_key,
            "normalized_issue_key": normalized,
            "issue_summary": str(review.get("issue_summary", "")),
            "rationale": str(review.get("rationale", "")),
            "origin_by_method": origin_by_method,
        })
    if len(prior_case_rows) != 1050 or prior_case_observation_count != len(mapped_obs_ids):
        raise ValueError("adjudicated case/observation count failed reconciliation")

    generated_reviews_by_id = {row["case_id"]: row for row in generated_reviews}
    duplicate_reviews_by_id = {row["case_id"]: row for row in duplicate_reviews}
    if len(generated_reviews_by_id) != len(generated_reviews) or len(duplicate_reviews_by_id) != len(duplicate_reviews):
        raise ValueError("supplemental adjudication has duplicate review IDs")
    prior_base_case_rows = [
        row for row in prior_case_rows
        if all(origin == "base" for origin in row["origin_by_method"].values())
    ]
    if len(prior_base_case_rows) != len(prior_case_rows):
        raise ValueError("legacy adjudication unexpectedly contains generated-test cases")
    canonical_base_rows = canonicalize_base_case_rows(
        prior_base_case_rows, mapping, duplicate_mapping, duplicate_reviews_by_id, obs_by_id
    )
    generated_case_rows = []
    generated_mapped_obs_ids = set()
    for private in generated_mapping:
        case_id = private["case_id"]
        review = generated_reviews_by_id[case_id]
        linked = [obs_by_id[observation_id] for observation_id in private["observation_ids"]]
        generated_mapped_obs_ids.update(private["observation_ids"])
        origin_by_method = {method: "generated" for method in private["methods_detected"]}
        issue_key = str(review.get("issue_key", ""))
        generated_case_rows.append({
            **private,
            "case_id": f"generated-{case_id}",
            "review_case_id": case_id,
            "judge_verdict": str(review.get("verdict", "inconclusive")),
            "effective_verdict": effective_verdict(review),
            "confidence": float(review.get("confidence") or 0),
            "human_review_recommended": bool(review.get("human_review_recommended")),
            "issue_key": issue_key,
            "normalized_issue_key": normalized_review_issue(
                private["task_id"], private["target_checkpoint"], review, linked, case_id
            ),
            "issue_summary": str(review.get("issue_summary", "")),
            "rationale": str(review.get("rationale", "")),
            "origin_by_method": origin_by_method,
            "canonical_review_source": "generated_test_supplement",
        })
    case_rows = canonical_base_rows + generated_case_rows
    raw_verdicts = Counter(row["judge_verdict"] for row in case_rows)
    effective_verdicts = Counter(row["effective_verdict"] for row in case_rows)
    all_mapped_obs_ids = mapped_obs_ids | generated_mapped_obs_ids
    if len(generated_case_rows) != 85 or len(generated_mapped_obs_ids) != 85:
        raise ValueError("generated-test supplement expected 85 distinct stable failure observations")
    if len(all_mapped_obs_ids) != 1729 or len(observations) - len(all_mapped_obs_ids) != 1:
        raise ValueError("legacy plus supplemental adjudication observations do not reconcile")

    regression_metrics, method_events, union_event_rows, clusters = build_event_results(case_rows, checkpoint_order)
    primary = regression_metrics["primary"]
    strict = regression_metrics["strict_same_checkpoint_sensitivity"]
    longitudinal_audit = audit_longitudinal_reconciliation(
        observations, run_records, prior_case_rows, case_rows, obs_by_id, mapped_obs_ids, generated_names,
        generated_mapping, generated_reviews_by_id, generated_judge_summary, generated_input_summary,
        duplicate_mapping, duplicate_reviews_by_id, duplicate_judge_summary, duplicate_input_summary,
    )

    # Other metrics are loaded from source outputs and paired without changing their denominators.
    coverage_methods = coverage_summary["aggregate"]["methods"]
    coverage_deltas = coverage_summary["aggregate"]["paired_deltas_vs_original"]
    vanilla_base = vanilla_mutation["original"]
    vanilla_result = vanilla_mutation["mutation_guided"]
    mg_base = mg_mutation["original"]
    mg_result = mg_mutation["mutation_guided"]
    if vanilla_base["killed"] != mg_base["killed"] or vanilla_base["eligible_denominator"] != mg_base["eligible_denominator"]:
        raise ValueError("Original mutation baseline differs between Vanilla and MG score reports")
    common_mutants = vanilla_base["eligible_denominator"] - mg_result["inconclusive_original_survivors"]
    paired_scores = {
        "denominator": common_mutants,
        "original_pct": 100 * vanilla_base["killed"] / common_mutants,
        "vanilla_50_pct": 100 * vanilla_result["total_killed_reusing_original_kills"] / common_mutants,
        "mg_50_pct": 100 * mg_result["total_killed_reusing_original_kills"] / common_mutants,
    }
    paired_scores["vanilla_vs_original_pp"] = paired_scores["vanilla_50_pct"] - paired_scores["original_pct"]
    paired_scores["mg_vs_original_pp"] = paired_scores["mg_50_pct"] - paired_scores["original_pct"]
    paired_scores["mg_vs_vanilla_pp"] = paired_scores["mg_50_pct"] - paired_scores["vanilla_50_pct"]

    target_checks = aggregate_target_checks(generated_names)
    generation = aggregate_generation(cohort)
    case_counts_by_method: dict[str, Counter[str]] = {method: Counter() for method in METHODS}
    for case in case_rows:
        for method in case["methods_detected"]:
            case_counts_by_method[method][case["effective_verdict"]] += 1

    pairwise_by_task = {row["task_id"]: row for row in mutation_pairs["per_task"]}
    coverage_by_task = {(row["method"], row["task_id"]): row for row in coverage_csv}
    event_rows_by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in union_event_rows:
        event_rows_by_task[row["task_id"]].append(row)
    task_rows = []
    for unit in units:
        task = unit["task_id"]
        rows = event_rows_by_task[task]
        row = {"task_id": task, "checkpoint_pairs": len(unit["target_checkpoints"]), "confirmed_union_episodes": len(rows)}
        for method in METHODS:
            slug = LABELS[method].lower().replace("-", "_")
            row[f"{slug}_added_tests"] = cohort["task_suites"][task]["methods"][LABELS[method]]["added_test_count"]
            row[f"{slug}_detected_episodes"] = sum(bool(item[f"{slug}_detected"]) for item in rows)
            row[f"{slug}_added_test_only_episodes"] = sum(bool(item[f"{slug}_added_test_only"]) for item in rows)
            cov = coverage_by_task[(LABELS[method], task)]
            row[f"{slug}_line_coverage_percent"] = cov["line_coverage_percent"]
            row[f"{slug}_branch_coverage_percent"] = cov["branch_coverage_percent"]
        row["vanilla_additional_episodes_vs_original"] = sum(item["vanilla_50_detected"] and not item["original_detected"] for item in rows)
        row["mg_additional_episodes_vs_original"] = sum(item["mg_50_detected"] and not item["original_detected"] for item in rows)
        row.update(pairwise_by_task[task])
        task_rows.append(row)

    adjudicated_csv = [
        {
            "case_id": row["case_id"],
            "task_id": row["task_id"],
            "target_checkpoint": row["target_checkpoint"],
            "test_nodeid": row["test_nodeid"],
            "methods_detected": ";".join(row["methods_detected"]),
            "test_origins": ";".join(f"{LABELS[m]}:{row['origin_by_method'][m]}" for m in row["methods_detected"]),
            "raw_verdict": row["judge_verdict"],
            "effective_verdict": row["effective_verdict"],
            "confidence": row["confidence"],
            "human_review_recommended": row["human_review_recommended"],
            "issue_key": row["issue_key"],
            "normalized_issue_key": row["normalized_issue_key"],
            "issue_summary": row["issue_summary"],
            "rationale": row["rationale"],
        }
        for row in case_rows
    ]
    nonconfirmed_csv = [row for row in adjudicated_csv if row["effective_verdict"] != "confirmed_regression"]
    inconclusive_cases_csv = [
        {
            "case_id": row["case_id"],
            "review_case_id": row.get("review_case_id", row["case_id"]),
            "task_id": row["task_id"],
            "target_checkpoint": row["target_checkpoint"],
            "test_nodeid": row["test_nodeid"],
            "methods_detected": ";".join(row["methods_detected"]),
            "test_origins": ";".join(f"{LABELS[m]}:{row['origin_by_method'][m]}" for m in row["methods_detected"]),
            "raw_verdict": row["judge_verdict"],
            "confidence": row["confidence"],
            "human_review_recommended": row["human_review_recommended"],
            "issue_key": row["issue_key"],
            "issue_summary": row["issue_summary"],
            "rationale": row["rationale"],
            "observation_ids": ";".join(row["observation_ids"]),
            "evidence_run_directories": ";".join(sorted({str(obs_by_id[item].get("evidence_run_directory", "")) for item in row["observation_ids"]})),
        }
        for row in case_rows if row["effective_verdict"] == "inconclusive"
    ]

    c1_status_counts = {method: dict(Counter(record["methods"][method].get("validation_status", "unknown") for record in cohort["task_suites"].values())) for method in LABELS.values()}
    runner_exit_counts = {method: dict(Counter(str(row.get("runner_exit_code")) for row in coverage_summary["rows"] if row["method"] == method)) for method in LABELS.values()}
    provenance = {
        "status": "verified inputs; LLM adjudication complete; inconclusive cases retained separately",
        "manifest_sha256": sha256(RESULTS / "final_three_suite_evaluation_manifest_v2.json"),
        "evaluation_summary_sha256": sha256(EVAL / "evaluation_summary.json"),
        "evaluation_config_sha256": sha256(EVAL / "evaluation_config.json"),
        "adjudication_input_summary_sha256": sha256(ADJUDICATION / "summary.json"),
        "judge_summary_sha256": sha256(ADJUDICATION / "llm_judge_summary.json"),
        "judge_reviews_sha256": sha256(ADJUDICATION / "llm_judge_reviews.json"),
        "private_mapping_sha256": sha256(ADJUDICATION / "private_case_mapping.json"),
        "generated_test_supplement_summary_sha256": sha256(ADJUDICATION_SUPPLEMENT / "summary.json"),
        "generated_test_supplement_judge_summary_sha256": sha256(ADJUDICATION_SUPPLEMENT / "llm_judge_summary.json"),
        "generated_test_supplement_reviews_sha256": sha256(ADJUDICATION_SUPPLEMENT / "llm_judge_reviews.json"),
        "duplicate_base_review_supplement_summary_sha256": sha256(DUPLICATE_ADJUDICATION_SUPPLEMENT / "summary.json"),
        "duplicate_base_review_judge_summary_sha256": sha256(DUPLICATE_ADJUDICATION_SUPPLEMENT / "llm_judge_summary.json"),
        "duplicate_base_review_reviews_sha256": sha256(DUPLICATE_ADJUDICATION_SUPPLEMENT / "llm_judge_reviews.json"),
        "longitudinal_regression_metrics_complete_under_frozen_llm_protocol": True,
        "coverage_summary_sha256": sha256(RESULTS / "coverage_final_three_v2" / "coverage_summary.json"),
        "vanilla_mutation_summary_sha256": sha256(RESULTS / "mutation_score_final_three" / "vanilla_50_source_verified_v2" / "evaluation_summary.json"),
        "mg_mutation_summary_sha256": sha256(RESULTS / "mutation_score_final_three" / "mg_50_source_verified_v2" / "evaluation_summary.json"),
        "mutation_pairwise_audit_sha256": sha256(OUT / "mutation_pairwise_comparison.json"),
        "suite_counts_and_hashes_verified": True,
        "longitudinal_suite_overlay_hash_mismatches": len(bad_hash_assignments),
        "longitudinal_unique_suite_runs": len(run_keys),
        "expected_unique_suite_runs": expected_run_count,
        "checkpoint_pairs": pair_count,
        "blinded_cases": len(case_rows),
        "inconclusive_case_count": len(inconclusive_cases_csv),
        "prior_mapped_source_observations": len(mapped_obs_ids),
        "generated_supplement_mapped_observations": len(generated_mapped_obs_ids),
        "mapped_source_observations_after_reconciliation": len(all_mapped_obs_ids),
        "excluded_source_observations_after_reconciliation": len(observations) - len(all_mapped_obs_ids),
        "c1_validation_statuses_from_final_manifest": c1_status_counts,
        "coverage_runner_exit_codes": runner_exit_counts,
        "stale_source_summaries": generation["stale_inputs"],
    }

    metrics = {
        "format": "rq1-final-three-suite-metrics/v1",
        "created_at_local_date": "2026-11-28",
        "cohort": {"tasks": 36, "source_checkpoint": "C1", "checkpoint_pairs": pair_count, "equal_added_test_count": True, "equal_generation_budget": False, "suite_counts": {"Original": 0, "Vanilla-50": 50, "MG-50": 50}, "tasks_with_additions": {"Vanilla-50": cohort["methods"][1]["tasks_with_additions"], "MG-50": cohort["methods"][2]["tasks_with_additions"]}},
        "mutation_score": {
            "original": {"killed": vanilla_base["killed"], "survived": vanilla_base["survived"], "inconclusive_historical": vanilla_base["inconclusive"], "denominator": vanilla_base["eligible_denominator"], "score_pct": vanilla_base["mutation_score_pct"]},
            "vanilla_50": {"additional_kills": vanilla_result["additional_kills_from_original_survivors"], "survived_original_survivors": vanilla_result["survived_original_survivors"], "inconclusive_original_survivors": vanilla_result["inconclusive_original_survivors"], "total_killed": vanilla_result["total_killed_reusing_original_kills"], "denominator": vanilla_result["eligible_denominator"], "score_pct": vanilla_result["mutation_score_pct"]},
            "mg_50": {"additional_kills": mg_result["additional_kills_from_original_survivors"], "survived_original_survivors": mg_result["survived_original_survivors"], "inconclusive_original_survivors": mg_result["inconclusive_original_survivors"], "inconclusive_reasons": mg_result["inconclusive_reasons"], "total_killed": mg_result["total_killed_reusing_original_kills"], "resolved_denominator": mg_result["eligible_denominator"], "resolved_score_pct": mg_result["mutation_score_pct"], "confirmed_kill_fraction_over_21290_pct": 100 * mg_result["total_killed_reusing_original_kills"] / vanilla_base["eligible_denominator"]},
            "paired_common_denominator": paired_scores,
            "vanilla_vs_mg_mutant_pairing": {"both_killed": mutation_pairs["paired_cross_tab"]["both_killed"], "mg_only_killed": mutation_pairs["paired_cross_tab"]["mg_only_killed"], "vanilla_only_killed": mutation_pairs["paired_cross_tab"]["vanilla_only_killed"], "both_survived": mutation_pairs["paired_cross_tab"]["both_survived"], "mg_inconclusive": mutation_pairs["paired_cross_tab"]["mg_inconclusive"], "net_mg_kills_vs_vanilla": mutation_pairs["net_mg_kills_vs_vanilla"]},
        },
        "c1_coverage": {"methods": coverage_methods, "paired_deltas_vs_original": coverage_deltas, "all_108_task_method_rows_measured": coverage_summary["task_method_rows"] == 108},
        "longitudinal_regression_detection": {"status": "llm_adjudication_complete_with_explicit_inconclusive_cases", "adjudication": {"canonical_cases_after_reconciliation": len(case_rows), "raw_verdict_counts": dict(raw_verdicts), "effective_verdict_counts": dict(effective_verdicts), "inconclusive_case_count": len(inconclusive_cases_csv), "judge_recommended_review_count": sum(bool(row["human_review_recommended"]) for row in inconclusive_cases_csv), "effective_verdict_rule": "inconclusive if judge verdict is inconclusive, human review is recommended, or confidence is below 0.80; the frozen protocol performs no human review"}, "source_observations": {"total": len(observations), "reproducibility_counts": evaluation_summary["reproducibility_counts"], "legacy_adjudication_summary_exclusion_counts": {"reported_base_test_not_stable_on_c1": adjudication_summary["excluded_base_test_observation_count_not_stable_on_c1"], "nonreproducible": adjudication_summary["excluded_nonreproducible_observation_count"]}}, "event_matching": regression_metrics, "method_case_verdict_counts": {LABELS[method]: dict(counts) for method, counts in case_counts_by_method.items()}, "infrastructure_error_count": evaluation_summary["infrastructure_error_count"], "reconciliation_audit": longitudinal_audit},
        "generation_and_lineage": {"generation": generation, "mg_target_mutant_checks": target_checks},
        "c1_validation_statuses": c1_status_counts,
        "provenance": provenance,
    }

    write_json(OUT / "final_three_suite_metrics.json", metrics)
    write_json(OUT / "confirmed_event_clusters.json", {"format": "rq1-final-three-cross-method-event-clusters/v3", "status": "llm_adjudicated_confirmed_events_with_explicit_inconclusive_cases", "matching_rule": primary["matching_rule"], "event_count": len(union_event_rows), "events": union_event_rows})
    write_json(OUT / "adjudicated_cases.json", {"format": "rq1-final-three-adjudicated-cases/v2", "case_count": len(case_rows), "cases": case_rows})
    write_json(OUT / "provenance_audit.json", provenance)
    write_json(OUT / "generation_and_target_checks.json", {"generation": generation, "mg_target_mutant_checks": target_checks})
    write_csv(OUT / "task_test_distribution.csv", distribution_rows, list(distribution_rows[0]))
    write_csv(OUT / "task_paired_results.csv", task_rows, list(task_rows[0]))
    write_csv(OUT / "adjudicated_cases.csv", adjudicated_csv, list(adjudicated_csv[0]))
    write_csv(OUT / "nonconfirmed_cases.csv", nonconfirmed_csv, list(nonconfirmed_csv[0]))
    write_csv(OUT / "inconclusive_cases.csv", inconclusive_cases_csv, list(inconclusive_cases_csv[0]) if inconclusive_cases_csv else ["case_id"])
    cluster_csv = []
    for row in union_event_rows:
        cluster_csv.append({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value for key, value in row.items()})
    write_csv(OUT / "cross_method_event_clusters.csv", cluster_csv, list(cluster_csv[0]))

    original = metrics["mutation_score"]["original"]
    vanilla = metrics["mutation_score"]["vanilla_50"]
    mg = metrics["mutation_score"]["mg_50"]
    cov = coverage_methods
    report = f"""# Final three-suite metrics

Generated from the current frozen **Original**, **Vanilla-50**, and **MG-50** suites. Both generated methods contain 50 additions across the 36-task cohort; this is an equal-test-count comparison, not an equal-generation-budget comparison.

## Mutation score

| Method | Killed | Survived | Inconclusive | Denominator / score |
| --- | ---: | ---: | ---: | ---: |
| Original | {original['killed']:,} | {original['survived']:,} | {original['inconclusive_historical']:,} historical | {original['denominator']:,} / {original['score_pct']:.3f}% |
| Vanilla-50 | {vanilla['total_killed']:,} | {vanilla['survived_original_survivors']:,} | {vanilla['inconclusive_original_survivors']} | {vanilla['denominator']:,} / {vanilla['score_pct']:.3f}% |
| MG-50 | {mg['total_killed']:,} | {mg['survived_original_survivors']:,} | {mg['inconclusive_original_survivors']} | {mg['resolved_denominator']:,} resolved / {mg['resolved_score_pct']:.3f}% |

Vanilla killed {vanilla['additional_kills']} original survivors. MG killed {mg['additional_kills']} original survivors; three MG checks remain inconclusive ({json.dumps(mg['inconclusive_reasons'], ensure_ascii=False)}). On the common resolved denominator of {paired_scores['denominator']:,}, Vanilla is {paired_scores['vanilla_50_pct']:.3f}%, MG is {paired_scores['mg_50_pct']:.3f}%, and MG is ahead by {paired_scores['mg_vs_vanilla_pp']:.3f} percentage points. The mutant-level paired table has {mutation_pairs['paired_cross_tab']['mg_only_killed']} MG-only kills and {mutation_pairs['paired_cross_tab']['vanilla_only_killed']} Vanilla-only kills.

## C1 coverage

Macro means over 36 tasks (line coverage is the statement proxy reported by coverage.py):

| Method | Line / statement | Branch |
| --- | ---: | ---: |
| Original | {cov['Original']['line_macro_mean_percent']:.3f}% | {cov['Original']['branch_macro_mean_percent']:.3f}% |
| Vanilla-50 | {cov['Vanilla-50']['line_macro_mean_percent']:.3f}% | {cov['Vanilla-50']['branch_macro_mean_percent']:.3f}% |
| MG-50 | {cov['MG-50']['line_macro_mean_percent']:.3f}% | {cov['MG-50']['branch_macro_mean_percent']:.3f}% |

Paired deltas versus Original are Vanilla-50 +{coverage_deltas['Vanilla-50']['line_macro_delta_pp']:.3f} line and +{coverage_deltas['Vanilla-50']['branch_macro_delta_pp']:.3f} branch points; MG-50 +{coverage_deltas['MG-50']['line_macro_delta_pp']:.3f} line and +{coverage_deltas['MG-50']['branch_macro_delta_pp']:.3f} branch points. Coverage was measured for all 108 task-method rows. Original official C1 tests had stable failures on 26 tasks; coverage was still collected, so treat coverage levels as execution coverage rather than proof that every base suite passes.

## Longitudinal regression detection (LLM-adjudicated; inconclusives retained)

The evaluation covers {pair_count} task-checkpoint pairs with {len(run_keys)} unique suite executions and {len(observations):,} candidate observations. All three frozen suites were hash-verified on the executions. The merged adjudication contains {len(case_rows):,} canonical test-failure cases: {effective_verdicts['confirmed_regression']:,} effective confirmed and {effective_verdicts['inconclusive']:,} inconclusive under the fixed confidence rule. The frozen protocol is LLM-only: cases flagged as uncertain remain in `inconclusive_cases.csv` and are excluded from confirmed-event counts; the study does not claim human verification.

### Primary event results

The primary episode rule merges repeated failures for one method across consecutive checkpoints, then matches methods on the same task when normalized issue keys agree or when they share an official base-test node ID at the same or adjacent checkpoint. One matched cluster counts as one unique episode, even if several tests or methods detect it. **Observed-union share = method's detected episodes / union of unique confirmed episodes across all three methods. Additional episodes vs Original = episodes detected by that method but absent from Original.** The denominator is the confirmed-event union, not 160 checkpoint pairs. This is a share of the observed confirmed-event union, not recall over every real regression in the benchmark.

| Method | Confirmed episodes detected | Observed-union share | Additional vs Original | Episodes hit by added tests | Added-test-only episodes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | {primary['methods']['Original']['detected_episodes']} | {primary['methods']['Original']['detection_rate_percent']:.2f}% | — | N/A | N/A |
| Vanilla-50 | {primary['methods']['Vanilla-50']['detected_episodes']} | {primary['methods']['Vanilla-50']['detection_rate_percent']:.2f}% | {primary['methods']['Vanilla-50']['additional_episodes_vs_original']} | {primary['methods']['Vanilla-50']['episodes_hit_by_added_tests']} | {primary['methods']['Vanilla-50']['added_test_only_episodes']} |
| MG-50 | {primary['methods']['MG-50']['detected_episodes']} | {primary['methods']['MG-50']['detection_rate_percent']:.2f}% | {primary['methods']['MG-50']['additional_episodes_vs_original']} | {primary['methods']['MG-50']['episodes_hit_by_added_tests']} | {primary['methods']['MG-50']['added_test_only_episodes']} |

The confirmed-event union is **{primary['confirmed_union_event_episodes']} episodes**. A strict same-checkpoint matching sensitivity result is also saved in JSON; the primary result allows cross-method matching at the same or adjacent checkpoints.

### Conflict review and exclusions

- **Generated-test failures:** all {longitudinal_audit['supplemental_generated_test_adjudication']['case_count']} stable generated-test failure observations were reviewed (Vanilla-50 {longitudinal_audit['generated_test_candidate_observations_by_method_and_status']['Vanilla-50'].get('stable_failure', 0)}, MG-50 {longitudinal_audit['generated_test_candidate_observations_by_method_and_status']['MG-50'].get('stable_failure', 0)}). Raw judge verdicts: `{json.dumps(longitudinal_audit['supplemental_generated_test_adjudication']['raw_verdict_counts'], ensure_ascii=False)}`; effective verdicts after the confidence rule: `{json.dumps(longitudinal_audit['supplemental_generated_test_adjudication']['effective_verdict_counts'], ensure_ascii=False)}`.
- **Textdrop C4 startup `IndentationError`:** {longitudinal_audit['textdrop_c4_indentationerror_review']['source_observation_count']} source observations were grouped into {longitudinal_audit['textdrop_c4_indentationerror_review']['canonical_test_evidence_cases']} official-test evidence cases and reviewed. Effective case verdicts: `{json.dumps(longitudinal_audit['textdrop_c4_indentationerror_review']['effective_verdict_counts'], ensure_ascii=False)}`; only cases marked `confirmed_regression` enter the event count.
- **Duplicate official-test evidence:** {longitudinal_audit['duplicate_base_evidence_adjudication_consistency']['groups_with_conflicting_effective_verdicts_before_reconciliation']} conflicting groups were re-reviewed across {longitudinal_audit['duplicate_base_evidence_adjudication_consistency']['supplemental_blind_re_review']['source_case_count']} source cases. The 112 re-reviews completed with raw verdicts `{json.dumps(longitudinal_audit['duplicate_base_evidence_adjudication_consistency']['supplemental_blind_re_review']['raw_verdict_counts'], ensure_ascii=False)}`. Applying the confidence rule leaves {longitudinal_audit['duplicate_base_evidence_adjudication_consistency']['supplemental_blind_re_review']['effective_verdict_counts'].get('inconclusive', 0)} of these re-reviews inconclusive. Conflicting verdict groups remaining after canonicalization: {longitudinal_audit['duplicate_base_evidence_adjudication_consistency']['conflicting_groups_remaining_after_reconciliation']}.
- **Observation accounting:** {longitudinal_audit['observation_reconciliation']['union_mapped_observations']:,} of {longitudinal_audit['observation_reconciliation']['total_candidate_observations']:,} observations are linked to reviewed cases. The sole unmapped observation is `{longitudinal_audit['observation_reconciliation']['unmapped_observation_details'][0]['observation_id']}` (`{longitudinal_audit['observation_reconciliation']['unmapped_observation_details'][0]['task_id']}/{longitudinal_audit['observation_reconciliation']['unmapped_observation_details'][0]['target_checkpoint']}`), a harness-level “job destination is required” infrastructure error. Shared official base-test outcomes match across all methods on {longitudinal_audit['shared_base_test_execution_consistency']['task_checkpoint_test_rows_paired_across_all_methods']:,} paired task-checkpoint-test rows; raw failure text differs on {longitudinal_audit['shared_base_test_execution_consistency']['rows_with_raw_failure_text_mismatch']} rows due to runtime/path noise.

The two supplemental batches and their provenance are recorded in `longitudinal_regression_detection.reconciliation_audit`. The original 1,050-case judgments remain preserved; canonical merged cases and event clusters are separate derived outputs. Per the frozen LLM-only protocol, the {effective_verdicts['inconclusive']} inconclusive cases are final unresolved outcomes for this analysis, not a pending human-review task.

## Generation and MG target checks

Vanilla produced 89 candidates, retained 65, then selected 50 with task-stratified sampling. MG produced {generation['mg_50']['candidates']} recorded candidates and retained 50. Recorded generation calls/tokens were {generation['vanilla_50']['generation_calls']} calls and {generation['vanilla_50']['input_tokens']:,}+{generation['vanilla_50']['output_tokens']:,} tokens for Vanilla, versus {generation['mg_50']['confirmed_generation_calls']} confirmed calls plus {generation['mg_50']['ambiguous_calls']} ambiguous call and {generation['mg_50']['known_input_tokens']:,}+{generation['mg_50']['known_output_tokens']:,} captured tokens for MG. Candidate correctness-review calls are excluded from these generation totals.

MG has {target_checks['successful_target_checks']} unique successful test-mutant target checks over {target_checks['distinct_target_mutants']} distinct surviving mutants, involving {target_checks['distinct_frozen_test_files_with_successful_checks']} of its 50 frozen test files. Original and Vanilla have no target-mutant-guided check metric.

## Data notes

The current C1 frozen manifests and longitudinal suite-overlay hashes verify 50 tests in each generated method. The older `task_test_distribution.csv` and `mg_50/frozen_suite/cohort_manifest.json` stop at 39 MG tests; the older `generation_comparison.csv` stops before waves 3-6. This report derives the final distribution from the current frozen suite files and adds the wave 3-6 generation records without overwriting those historical summaries.

The metric files in this directory include per-task paired results, adjudicated cases, confirmed event clusters, nonconfirmed cases, the mutant-level Vanilla/MG cross-tab, refreshed suite distribution, and SHA/provenance audit.
"""
    (OUT / "final_three_suite_metrics.md").write_text(report, encoding="utf-8")
    target_check_summary = {key: value for key, value in target_checks.items() if key != "successful_check_pairs"}
    print(json.dumps({"output": str(OUT), "regression": primary, "strict_sensitivity": strict, "target_checks": target_check_summary, "generation": generation}, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
