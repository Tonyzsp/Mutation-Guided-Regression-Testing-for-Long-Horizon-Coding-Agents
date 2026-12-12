from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127"
PACKAGE_ROOT = ROOT / "data/checkpoints/checkpoint_packages_rq1_full_36x1"
BASE_AUDIT = ROOT / "artifacts/results/rq1_full_36x1/c1_base_audit_current_sanitized_20261116/c1_base_suite_audit.json"
MG_ORIGINAL_SUMMARY = ROOT / "artifacts/results/rq1_recovery_v2/mg_composite_suite_summary.json"
MG_RECOVERY_SUMMARY = ROOT / "artifacts/results/rq1_recovery_v2/mg_validation_summary.json"
VANILLA_SOURCE = ROOT / "tmp/rq1_vanilla65_source_20261127/suites"
MG_V1_ROOT = ROOT / "artifacts/results/rq1_full_36x1"
MG_V2_ROOT = ROOT / "artifacts/results/rq1_recovery_v2"
MG_RUNS_WAVE1 = OUT / "mg_50/generation_summary.json"
MG_RUNS_WAVE2 = OUT / "mg_50/generation_summary_wave2.json"
VANILLA_ROOT = OUT / "vanilla_50"
MG_FINAL = OUT / "mg_50/frozen_suite"
LONGITUDINAL_RUN_INDEX = ROOT / "artifacts/results/rq1_full_36x1/eval_guided_only_formal_v1_20261117/evaluation_runs.jsonl"
EXPECTED_DOCKER = "sha256:6e2014630e988cd28a345fb6f42beccac812b2e6ab5c92089e2804a4c9800270"

sys.path.insert(0, str(ROOT / "scripts"))
from validate_and_freeze_tests import filesystem_path  # noqa: E402


def read_json(path: Path) -> Any:
    with open(filesystem_path(path), "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(filesystem_path(path), "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    with open(filesystem_path(path), "r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def generation_run_sums(paths: list[Path]) -> dict[str, int]:
    totals = {"candidates": 0, "calls": 0, "input_tokens": 0, "output_tokens": 0}
    for path in paths:
        run = read_json(path)
        usage = run.get("actual_usage", {})
        totals["candidates"] += int(run.get("candidate_count") or 0)
        for key in ("calls", "input_tokens", "output_tokens"):
            totals[key] += int(usage.get(key) or 0)
    return totals


def locked_stable_base_counts() -> dict[str, int]:
    baseline = read_json(BASE_AUDIT)
    if baseline.get("status") != "complete" or baseline.get("task_count") != 36 or baseline.get("docker_image_id") != EXPECTED_DOCKER:
        raise ValueError("locked 36-task C1 baseline is incomplete or not on the expected Docker image")
    result: dict[str, int] = {}
    for record in baseline["records"]:
        repetitions = record.get("repetitions", [])
        maps = [{item["nodeid"]: item["outcome"] for item in run.get("tests", [])} for run in repetitions]
        common = set.intersection(*(set(item) for item in maps)) if maps else set()
        stable = [node for node in common if len({item[node] for item in maps}) == 1]
        result[record["task_id"]] = len(stable)
    return result


def write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def final_validation_records(suite_root: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    summary = read_json(suite_root / "c1_validation_summary.json")
    records = {row["task_id"]: row for row in summary.get("records", [])}
    if len(records) != 36 or summary.get("task_count") != 36:
        raise ValueError(f"{suite_root}: expected 36 final C1 validation records")
    if any(row.get("status") not in {"stable_pass", "stable_baseline_reused"} for row in records.values()):
        bad = [(task, row.get("status"), row.get("error")) for task, row in records.items() if row.get("status") not in {"stable_pass", "stable_baseline_reused"}]
        raise ValueError(f"final C1 validation contains non-pass records: {bad}")
    return summary, records


def target_stats() -> tuple[int, int, Counter[str]]:
    suite = read_json(MG_FINAL / "cohort_manifest.json")
    tests = []
    for row in suite["records"]:
        manifest = read_json(MG_FINAL / row["task_id"] / "C1/suite_manifest.json")
        tests.extend(manifest.get("selected_tests", []))
    checks = sum(len(row.get("target_mutant_ids", [])) for row in tests)
    unique = {mutant for row in tests for mutant in row.get("target_mutant_ids", [])}
    return checks, len(unique), Counter(row.get("source_stage", "seed") for row in tests)


def rejection_stats() -> tuple[Counter[str], Counter[str]]:
    validation_by_wave: dict[str, Counter[str]] = {}
    for wave, filename in [("wave1", "validation_summary.json"), ("wave2", "validation_summary_wave2.json")]:
        data = read_json(OUT / "mg_50" / filename)
        reasons: Counter[str] = Counter()
        for record in data.get("records", []):
            for rejection in record.get("rejections", []):
                value = str(rejection.get("reason", "unspecified"))
                if "specification correctness review" in value:
                    category = "specification correctness review (incorrect/uncertain)"
                elif "target mutants were not killed" in value or "target verification" in value:
                    category = "target mutant not killed in required verification"
                elif "failed baseline-aware validation" in value or "source checkpoint" in value:
                    category = "failed C1 baseline-aware execution"
                elif "prohibited" in value:
                    category = "structural/safety rule violation"
                else:
                    category = value.split(":", 1)[0]
                reasons[category] += 1
        validation_by_wave[wave] = reasons
    total = validation_by_wave["wave1"] + validation_by_wave["wave2"]
    return total, Counter({f"{wave}:{key}": value for wave, rows in validation_by_wave.items() for key, value in rows.items()})


def build_longitudinal_pair_manifest(
    vanilla_validation: dict[str, dict[str, Any]],
    mg_validation: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    # Only task/checkpoint identifiers are read from the pre-existing frozen evaluation index.
    pairs = set()
    with open(filesystem_path(LONGITUDINAL_RUN_INDEX), "r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            pairs.add((row["task_id"], row["source_checkpoint"], row["target_checkpoint"]))
    if len(pairs) != 160:
        raise ValueError(f"expected the existing fixed 160 task-checkpoint pairs; found {len(pairs)}")
    if any(source != "C1" for _, source, _ in pairs):
        raise ValueError("the fixed pair index contains a non-C1 source checkpoint")
    count_by_target = Counter(target for _, _, target in pairs)
    baseline = read_json(BASE_AUDIT)
    base_by_task = {row["task_id"]: row["base_tests_sha256"] for row in baseline["records"]}
    suite_info = {}
    for task in sorted(base_by_task):
        vmanifest = read_json(VANILLA_ROOT / task / "C1/suite_manifest.json")
        mmanifest = read_json(MG_FINAL / task / "C1/suite_manifest.json")
        suite_info[task] = {
            "source_checkpoint": "C1",
            "official_base_tests_sha256": base_by_task[task],
            "original_added_test_count": 0,
            "original_suite_sha256": base_by_task[task],
            "vanilla50_added_test_count": vmanifest.get("selected_generated_test_count", 0),
            "vanilla50_suite_sha256": vmanifest["suite_sha256"],
            "mg50_target_added_test_count": 50,
            "mg_actual_added_test_count": mmanifest.get("selected_generated_test_count", 0),
            "mg_actual_suite_sha256": mmanifest["suite_sha256"],
            "vanilla_c1_validation": vanilla_validation[task]["status"],
            "mg_c1_validation": mg_validation[task]["status"],
        }
    ordered = sorted(pairs, key=lambda item: (item[0], int(item[2][1:])))
    return {
        "format": "rq1-longitudinal-pair-suite-manifest/v1",
        "status": "ready_for_evaluation_after_MG_count_decision",
        "pair_count": len(ordered),
        "task_count": 36,
        "source_checkpoint": "C1",
        "target_checkpoint_counts": dict(sorted(count_by_target.items(), key=lambda item: int(item[0][1:]))),
        "pair_ids": [
            {"pair_id": f"{task}/{source}->{target}", "task_id": task, "source_checkpoint": source, "target_checkpoint": target}
            for task, source, target in ordered
        ],
        "methods": [
            {"method": "Original", "added_test_count": 0},
            {"method": "Vanilla-50", "added_test_count": 50},
            {"method": "MG-50 requested", "actual_added_test_count": 39, "target_added_test_count": 50, "equal_test_count_comparison_ready": False},
        ],
        "pair_source": {
            "path": LONGITUDINAL_RUN_INDEX.relative_to(ROOT).as_posix(),
            "sha256": sha256_file(LONGITUDINAL_RUN_INDEX),
            "fields_used": ["task_id", "source_checkpoint", "target_checkpoint"],
            "outcome_fields_used_for_suite_generation_or_selection": False,
        },
        "task_suite_manifest_by_task": suite_info,
        "shared_evaluation_rules": {
            "run_each_frozen_C1_suite_on_the_same_target_checkpoint_pairs": True,
            "freeze_test_assertions_before_target_checkpoint_execution": True,
            "same_execution_environment_and_repeatability_policy": True,
            "same_regression_adjudication_and_cross_method_event_matching": True,
            "deduplicate_same_confirmed_event_across_tests": True,
        },
    }


def write_suite_hash_manifest(suite_root: Path) -> None:
    rows = []
    for current, directories, files in os.walk(filesystem_path(suite_root)):
        directories.sort()
        for name in sorted(files):
            full = Path(current) / name
            relative = os.path.relpath(os.fspath(full), filesystem_path(suite_root)).replace(os.sep, "/")
            if relative == "SHA256SUMS.txt":
                continue
            rows.append((relative, sha256_file(full)))
    text = "".join(f"{digest}  {relative}\n" for relative, digest in sorted(rows))
    write_text(suite_root / "SHA256SUMS.txt", text)


def build_docs_and_tables() -> dict[str, Any]:
    vanilla_summary, vanilla_records = final_validation_records(VANILLA_ROOT)
    mg_summary, mg_records = final_validation_records(MG_FINAL)
    if vanilla_summary.get("added_test_count") != 50 or vanilla_summary.get("status_counts") != {"stable_baseline_reused": 10, "stable_pass": 26}:
        raise ValueError("Vanilla-50 final C1 validation does not match 50 tests/26 runs/10 reused baselines")
    if mg_summary.get("added_test_count") != 39 or mg_summary.get("status_counts") != {"stable_baseline_reused": 15, "stable_pass": 21}:
        raise ValueError("MG final C1 validation does not match 39 tests/21 runs/15 reused baselines")

    mg_cohort_path = MG_FINAL / "cohort_manifest.json"
    mg_cohort = read_json(mg_cohort_path)
    mg_cohort["status"] = "frozen_target_not_met_39_of_50"
    mg_cohort["validation_status"] = "stable_pass_all_tasks"
    mg_cohort["validation_status_counts"] = mg_summary["status_counts"]
    mg_cohort["validation_summary"] = "c1_validation_summary.json"
    mg_cohort["frozen_at_utc"] = datetime.now(timezone.utc).isoformat()
    write_json(mg_cohort_path, mg_cohort)

    vanilla_cohort = read_json(VANILLA_ROOT / "cohort_manifest.json")
    vanilla_cohort["frozen_at_utc"] = vanilla_cohort.get("frozen_at_utc") or datetime.now(timezone.utc).isoformat()
    write_json(VANILLA_ROOT / "cohort_manifest.json", vanilla_cohort)

    base_counts = locked_stable_base_counts()
    baseline = read_json(BASE_AUDIT)
    base_by_task = {row["task_id"]: row for row in baseline["records"]}
    dist_rows = []
    for task in sorted(base_counts):
        vmanifest = read_json(VANILLA_ROOT / task / "C1/suite_manifest.json")
        mmanifest = read_json(MG_FINAL / task / "C1/suite_manifest.json")
        base_files = list((PACKAGE_ROOT / task / "C1" / read_json(PACKAGE_ROOT / task / "C1/package.json")["base_tests_path"]).glob("test*.py"))
        v_added = int(vmanifest.get("selected_generated_test_count", 0))
        m_added = int(mmanifest.get("selected_generated_test_count", 0))
        dist_rows.append({
            "task_id": task,
            "official_base_test_modules": len(base_files),
            "stable_base_pytest_cases": base_counts[task],
            "vanilla50_added_tests": v_added,
            "vanilla50_composite_pytest_cases": base_counts[task] + v_added,
            "vanilla50_task_has_additions": str(v_added > 0).lower(),
            "mg50_target_added_tests": 50,
            "mg_actual_added_tests": m_added,
            "mg_actual_composite_pytest_cases": base_counts[task] + m_added,
            "mg_task_has_additions": str(m_added > 0).lower(),
            "c1_base_tests_sha256": base_by_task[task]["base_tests_sha256"],
            "vanilla50_suite_sha256": vmanifest["suite_sha256"],
            "mg_actual_suite_sha256": mmanifest["suite_sha256"],
        })
    write_csv(OUT / "task_test_distribution.csv", dist_rows, list(dist_rows[0]))

    vanilla_runs = sorted(VANILLA_SOURCE.glob("*/generation_run.json"))
    v_sums = generation_run_sums(vanilla_runs)
    if v_sums["candidates"] != 89 or sum(int(read_json(p).get("retained_count", 0)) for p in vanilla_runs) != 65 or len(vanilla_runs) != 36:
        raise ValueError(f"vanilla formal v5 generation provenance mismatch: {v_sums}")

    mg_v1_runs = sorted(MG_V1_ROOT.glob("*/C1/mutation_guided_formal_v1_baseline_linked_20261117/generation_run.json"))
    mg_v2_summary = read_json(MG_RECOVERY_SUMMARY)
    mg_v2_runs = []
    for record in mg_v2_summary.get("records", []):
        path = Path(record["generation_directory"])
        if not path.is_absolute():
            path = ROOT / path
        mg_v2_runs.append(path / "generation_run.json")
    mg_seed_sums = generation_run_sums(mg_v1_runs + mg_v2_runs)
    if mg_seed_sums["candidates"] != 81 or mg_seed_sums["calls"] != 56:
        raise ValueError(f"MG seed generation records do not resolve to the audited 81 candidates/56 calls: {mg_seed_sums}")

    wave1 = read_json(MG_RUNS_WAVE1)
    wave2 = read_json(MG_RUNS_WAVE2)
    wave1_statuses = Counter(row.get("status") for row in wave1.get("records", []))
    wave2_statuses = Counter(row.get("status") for row in wave2.get("records", []))
    wave1_candidates = int(wave1.get("candidate_files_emitted", 0))
    wave2_candidates = int(wave2.get("candidate_files_emitted", 0))
    wave1_calls = wave1_statuses.get("response_captured", 0)
    wave1_ambiguous = wave1_statuses.get("possible_model_call_response_lost_budget_consumed_no_retry", 0)
    wave2_calls = wave2_statuses.get("response_captured", 0)
    if (wave1_candidates, wave1_calls, wave1_ambiguous, wave2_candidates, wave2_calls) != (34, 25, 1, 10, 25):
        raise ValueError("MG supplemental generation records differ from reviewed call and candidate totals")
    mg_target_checks, mg_distinct_mutants, _ = target_stats()
    mg_total_known_tokens_in = mg_seed_sums["input_tokens"] + int(wave1.get("input_tokens", 0)) + int(wave2.get("input_tokens", 0))
    mg_total_known_tokens_out = mg_seed_sums["output_tokens"] + int(wave1.get("output_tokens", 0)) + int(wave2.get("output_tokens", 0))
    mg_total_calls = mg_seed_sums["calls"] + wave1_calls + wave2_calls
    mg_total_candidates = mg_seed_sums["candidates"] + wave1_candidates + wave2_candidates
    mg_final_tasks = sum(row["mg_actual_added_tests"] > 0 for row in dist_rows)

    generation_rows = [
        {
            "method": "Vanilla-50",
            "stage": "formal_v5_generation_and_stratified_selection",
            "candidates": v_sums["candidates"],
            "retained_after_validation": 65,
            "final_added_tests": 50,
            "confirmed_model_calls": v_sums["calls"],
            "ambiguous_calls": 0,
            "known_input_tokens": v_sums["input_tokens"],
            "known_output_tokens": v_sums["output_tokens"],
            "tasks_with_candidates_or_tests": 26,
            "accounting_note": "All 36 formal-v5 generation_run records; 50 selected with seed 20261127, no regeneration.",
        },
        {
            "method": "MG-50 requested",
            "stage": "existing_formal_seed_v1_plus_recovery_v2",
            "candidates": mg_seed_sums["candidates"],
            "retained_after_validation": 25,
            "final_added_tests": 25,
            "confirmed_model_calls": mg_seed_sums["calls"],
            "ambiguous_calls": 0,
            "known_input_tokens": mg_seed_sums["input_tokens"],
            "known_output_tokens": mg_seed_sums["output_tokens"],
            "tasks_with_candidates_or_tests": 16,
            "accounting_note": "Formal-v1 runs plus the 31 v2 validated generation slots; includes all candidate outputs and usage recorded in those source runs.",
        },
        {
            "method": "MG-50 requested",
            "stage": "C1_only_expansion_wave1",
            "candidates": wave1_candidates,
            "retained_after_validation": 12,
            "final_added_tests": 12,
            "confirmed_model_calls": wave1_calls,
            "ambiguous_calls": wave1_ambiguous,
            "known_input_tokens": int(wave1.get("input_tokens", 0)),
            "known_output_tokens": int(wave1.get("output_tokens", 0)),
            "tasks_with_candidates_or_tests": sum(1 for x in wave1.get("records", []) if x.get("candidate_files_emitted", 0) > 0),
            "accounting_note": "One additional call may have been consumed without a captured response; no retry. Token totals cover captured responses only.",
        },
        {
            "method": "MG-50 requested",
            "stage": "C1_only_expansion_wave2",
            "candidates": wave2_candidates,
            "retained_after_validation": 2,
            "final_added_tests": 2,
            "confirmed_model_calls": wave2_calls,
            "ambiguous_calls": 0,
            "known_input_tokens": int(wave2.get("input_tokens", 0)),
            "known_output_tokens": int(wave2.get("output_tokens", 0)),
            "tasks_with_candidates_or_tests": sum(1 for x in wave2.get("records", []) if x.get("candidate_files_emitted", 0) > 0),
            "accounting_note": "All 25 planned calls have captured responses; only 10 candidates were returned.",
        },
        {
            "method": "MG-50 requested",
            "stage": "known_total_seed_plus_two_expansion_waves",
            "candidates": mg_total_candidates,
            "retained_after_validation": 39,
            "final_added_tests": 39,
            "confirmed_model_calls": mg_total_calls,
            "ambiguous_calls": wave1_ambiguous,
            "known_input_tokens": mg_total_known_tokens_in,
            "known_output_tokens": mg_total_known_tokens_out,
            "tasks_with_candidates_or_tests": mg_final_tasks,
            "accounting_note": "Known logged calls/tokens across the original 81-candidate source cohort and two new waves; one wave-1 call has unknown usage. Final MG target 50 not met; not an equal-test-count result.",
        },
    ]
    write_csv(OUT / "generation_comparison.csv", generation_rows, list(generation_rows[0]))

    pair_manifest = build_longitudinal_pair_manifest(vanilla_records, mg_records)
    write_json(OUT / "longitudinal_evaluation_manifest.json", pair_manifest)

    rejection_counts, rejection_by_wave = rejection_stats()
    target_by_stage = Counter()
    target_checks = 0
    for taskrow in read_json(MG_FINAL / "cohort_manifest.json")["records"]:
        manifest = read_json(MG_FINAL / taskrow["task_id"] / "C1/suite_manifest.json")
        for test in manifest.get("selected_tests", []):
            n = len(test.get("target_mutant_ids", []))
            target_checks += n
            target_by_stage[test.get("source_stage", "seed")] += n

    validation_md = f"""# C1 suite validation summary

## Frozen suite results

| Suite | Added tests | Tasks with additions | C1 composite validation | Target-mutant verification |
|---|---:|---:|---|---|
| Vanilla-50 | 50 | 26/36 | 26 tasks passed three runs; 10 exact base-suite tasks reused the locked three-run baseline | Not applicable; Vanilla has no target-mutant generation gate |
| MG-50 requested | 39/50 | 21/36 | 21 tasks passed three runs; 15 exact base-suite tasks reused the locked three-run baseline | {target_checks} successful target checks over {mg_distinct_mutants} distinct C1 surviving mutants; every retained test has three successful target runs |

All 36 C1 base-test hashes and source revisions match the packaged checkpoint cohort. Both validations used Docker image `rq1-b-tools:python312` with ID `{EXPECTED_DOCKER}`. No hidden tests were included in either suite.

## MG expansion outcome

| Stage | Candidates | Retained | Result |
|---|---:|---:|---|
| Existing frozen seed | 25 | 25 | All 25 passed a fresh three-run exact-diff target-mutant audit |
| Expansion wave 1 | 34 | 12 | Candidate review, structural checks, three C1 baseline-aware runs, and three target-mutant runs |
| Expansion wave 2 | 10 | 2 | Same gates as wave 1 |
| **MG total** | **44 supplemental candidates plus the 25-test seed** | **39** | The target of 50 was not reached; no gate was relaxed |

The 44 expansion candidates produced 14 retained tests. The remaining 30 were rejected after the frozen review/validation checks. Recorded rejection categories: {json.dumps(dict(rejection_counts), ensure_ascii=False)}. Wave-level category counts: {json.dumps(dict(rejection_by_wave), ensure_ascii=False)}.

The expansion was C1-only. One wave-1 model call may have consumed budget without a captured response; it was not retried. The exact call, candidate, token, and rejection records remain under `mg_50/generation_summary*.json`, `mg_50/candidate_review_summary*.json`, and the per-task `revalidation_exact_diff*` directories.

## Interpretation

Vanilla-50 is frozen at exactly 50 additions. The MG directory is a frozen **39-test MG suite** with a requested target of 50. It must not be described as an equal-test-count comparison against Vanilla-50 until 11 more tests independently pass the same gates. This report does not use later-checkpoint regression outcomes to select tests.
"""
    write_text(OUT / "validation_summary.md", validation_md)

    protocol_md = f"""# Equal-test-count suite protocol (C1 construction)

## Scope and comparison design

- Cohort: the same 36 SlopCodeBench tasks, each starting from frozen C1.
- Original uses the unchanged official C1 base tests. Vanilla-50 uses those base tests plus 50 retained additions. MG-50 was the target; the frozen result currently has 39 additions, so the realized Vanilla/MG suites are **not yet equal in test count**.
- This is an equal-test-count design target, not an equal-generation-budget design. Calls, input/output tokens, candidates, and retained tests are reported in `generation_comparison.csv`; no equal-generation-budget claim is made.
- Hidden, excluded, and future tests are not copied into generated suites or sent as generator inputs.

## Suite construction and checks

- Vanilla source: `vanilla_formal_v5`, with 89 candidates and 65 retained tests. Select 50 without replacement using task-stratified allocation, seed `20261127`; preserve all 26 task strata. No Vanilla tests were regenerated and no future-checkpoint outcomes were used for selection.
- MG source: the existing 25-test frozen MG composite; each seed test received a fresh exact-diff C1 target-mutant audit with three successful repeats. Two C1-only expansion waves yielded 44 candidates, of which 14 met all gates.
- Every added test is a single pytest test function. MG candidates require a correct specification review, structural/safety validation, collection, three baseline-aware C1 passes, and three exact-diff target-mutant kills. No expected output or acceptance threshold was weakened.
- Complete composites were checked on C1 using the pinned Docker image `{EXPECTED_DOCKER}`. Tasks with additions ran three times. Tasks with no additions exactly match the official base suite and reuse the locked three-run baseline audit.
- The package and locked baseline audit agree on all 36 C1 source revisions and base-test tree hashes.

## Generation accounting

The CSV records Vanilla-v5 totals and MG seed plus each expansion wave, including known calls/tokens and the unobserved wave-1 call. The MG final count is 39. Existing MG candidate/call/token totals are read from the formal-v1 and recovery-v2 generation records; wave-1 and wave-2 use their captured run summaries. The one response-lost attempt has no token count and is marked ambiguous.

## Longitudinal evaluation contract

`longitudinal_evaluation_manifest.json` contains the same fixed **160** task--checkpoint pairs (`C1 -> C2...C8`) for all methods: 36 tasks with the locked per-task pair counts. Only the task and checkpoint identifier fields were used from the pre-existing pair index; outcomes were not used to construct or choose tests. Use the same runner, repeats, LLM adjudication rubric, event deduplication, and cross-method event matching for Original, Vanilla-50, and MG. Since MG currently has 39 additions, record the count mismatch and do not describe the realized pairwise comparison as equal-test-count.

## Later metrics

Mutation Score, statement coverage, and branch coverage are prepared for calculation on the same 36 C1 sources, official base tests, mutation inventory, coverage tool versions, and pinned execution image. This construction phase does not claim new values for those metrics. Report per-task values and aggregate definitions together with exact suite hashes.
"""
    write_text(OUT / "experiment_protocol.md", protocol_md)

    readme = """# Vanilla-50 / MG suite handoff

- `vanilla_50/`: frozen 50-test C1 suite; exactly 50 additions across 26 tasks.
- `mg_50/frozen_suite/`: frozen 39-test C1 suite; the requested 50-test target was not reached.
- `generation_comparison.csv`: candidates, retained tests, calls, tokens, and task coverage.
- `task_test_distribution.csv`: per-task base, Vanilla, and MG counts and hashes.
- `longitudinal_evaluation_manifest.json`: shared 160 task-checkpoint pairs and per-task frozen suite hashes.
- `validation_summary.md`: C1 and MG target-mutant validation results.
- `experiment_protocol.md`: construction and later evaluation protocol.

Use the MG suite as a 39-test suite unless a future, separately logged C1-only recovery adds 11 tests that pass the same gates. Do not call the present Vanilla/MG pair an equal-test-count comparison.
"""
    write_text(OUT / "README.md", readme)
    write_text(MG_FINAL.parent / "README.md", """# MG-50 construction record

`cohort_manifest.json` in this directory records the original 25-test MG seed and its audit. The final deliverable is `frozen_suite/`: it contains 39 accepted added tests across all 36 C1 tasks. The 50-test target was not reached; no validation gate was relaxed. Use `frozen_suite/cohort_manifest.json`, `frozen_suite/c1_validation_summary.json`, and `frozen_suite/SHA256SUMS.txt` for the final suite.
""")

    # Suite-local hashes cover suite files, manifests, and validation logs, but not the hash file itself.
    write_suite_hash_manifest(VANILLA_ROOT)
    write_suite_hash_manifest(MG_FINAL)
    root_manifest_paths = [
        OUT / "README.md", OUT / "generation_comparison.csv", OUT / "task_test_distribution.csv",
        OUT / "longitudinal_evaluation_manifest.json", OUT / "validation_summary.md", OUT / "experiment_protocol.md",
        MG_FINAL.parent / "README.md",
        VANILLA_ROOT / "cohort_manifest.json", VANILLA_ROOT / "c1_validation_summary.json", VANILLA_ROOT / "SHA256SUMS.txt",
        MG_FINAL / "cohort_manifest.json", MG_FINAL / "c1_validation_summary.json", MG_FINAL / "SHA256SUMS.txt",
    ]
    root_hash_text = "".join(
        f"{sha256_file(path)}  {path.relative_to(OUT).as_posix()}\n"
        for path in sorted(root_manifest_paths, key=lambda p: p.relative_to(OUT).as_posix())
    )
    write_text(OUT / "SHA256SUMS.txt", root_hash_text)

    return {
        "vanilla": {"added_tests": 50, "tasks_with_additions": 26, "validation": vanilla_summary["status_counts"]},
        "mg": {"added_tests": 39, "tasks_with_additions": 21, "validation": mg_summary["status_counts"], "target_checks": target_checks, "distinct_mutants": mg_distinct_mutants},
        "generation": {"vanilla": v_sums, "mg_seed": mg_seed_sums, "mg_total_candidates": mg_total_candidates, "mg_total_known_calls": mg_total_calls, "mg_ambiguous_calls": wave1_ambiguous, "mg_known_input_tokens": mg_total_known_tokens_in, "mg_known_output_tokens": mg_total_known_tokens_out},
        "longitudinal_pairs": pair_manifest["pair_count"],
        "outputs": [str(path.relative_to(ROOT)) for path in root_manifest_paths] + ["artifacts/results/rq1_equal_test_count_50_20261127/SHA256SUMS.txt"],
    }


if __name__ == "__main__":
    print(json.dumps(build_docs_and_tables(), ensure_ascii=False, indent=2))
