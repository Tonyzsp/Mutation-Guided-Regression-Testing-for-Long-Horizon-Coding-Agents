from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127"
MG = BASE / "mg_50"
SOURCE_STUDY = ROOT / "config/mg50_equal_test_count/mg50_expansion_study_budget.json"
SOURCE_GENERATION = ROOT / "config/mg50_equal_test_count/mg50_wave2_generation_budget.json"
SOURCE_TRIAGE = ROOT / "artifacts/results/rq1_recovery_v2/mutant_triage"
SUITE_ROOT = MG / "frozen_suite"
STUDY = BASE / "mg50_wave3_study_budget.json"
GENERATION = BASE / "mg50_wave3_generation_budget.json"
TRIAGE = MG / "triage_wave3"
PROMPT = ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_v6.md"
EXCLUDED_TASKS = {
    "cfgpipe": "Exclude this task because a previous generation request had an uncaptured response; do not retry an uncertain model attempt."
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def already_targeted_ids() -> set[str]:
    found: set[str] = set()
    for path in SUITE_ROOT.glob("*/C1/suite_manifest.json"):
        manifest = read_json(path)
        for row in manifest.get("selected_tests", []):
            found.update(row.get("target_mutant_ids", []))
    return found


def main() -> None:
    for path in (SOURCE_STUDY, SOURCE_GENERATION, SUITE_ROOT, SOURCE_TRIAGE):
        if not path.exists():
            raise FileNotFoundError(path)
    if TRIAGE.exists() or STUDY.exists() or GENERATION.exists() or PROMPT.exists():
        raise FileExistsError("wave-3 preparation outputs already exist; inspect them instead of overwriting")

    prior_lock = read_json(SOURCE_STUDY.with_name(f"{SOURCE_STUDY.stem}.lock.json"))
    prior_study_sha = prior_lock["sha256"]
    study = read_json(SOURCE_STUDY)
    study["experiment_id"] = "rq1_equal_test_count_mg50_supplemental_wave3_20261127"
    study["scope"] = (
        "Supplemental C1-only MG-50 generation wave 3 to add at most 11 strictly validated tests. "
        "One non-retried generation call per eligible task and one blind review call per task; "
        "up to four candidates per task. No later-checkpoint information or equal-generation-budget claim."
    )
    study["generation"].update({
        "max_calls_per_method_task": 1,
        "max_candidates_per_method_task": 4,
        "requested_output_tokens_per_call": 4096,
        "requested_output_tokens_per_method_task": 4096,
    })
    study["candidate_review"].update({
        "calls_per_method_task_max": 1,
        "candidates_per_review_call_max": 4,
        "max_total_calls": 25,
        "requested_output_tokens_per_call": 2048,
        "retry_policy": "One method-blind C1 review call per task in this wave; never repeat an attempted review. Failed or malformed review retains no candidates.",
    })
    study["wave_policy"] = {
        "wave": 3,
        "prior_frozen_suite": "artifacts/results/rq1_equal_test_count_50_20261127/mg_50/frozen_suite",
        "prior_waves": [
            "artifacts/results/rq1_equal_test_count_50_20261127/mg_50/generation_summary.json",
            "artifacts/results/rq1_equal_test_count_50_20261127/mg_50/generation_summary_wave2.json",
        ],
        "max_generation_calls": 25,
        "max_blind_review_calls": 25,
        "per_task_generation_calls": 1,
        "per_task_candidate_file_cap": 4,
        "excluded_tasks": EXCLUDED_TASKS,
        "already_target_verified_survivors_excluded_from_hints": True,
        "only_c1_information": True,
        "later_checkpoint_information_used": False,
        "regression_outcomes_used": False,
    }
    write_json(STUDY, study)
    study_sha = digest(STUDY.read_bytes())
    write_json(STUDY.with_name(f"{STUDY.stem}.lock.json"), {
        "format": "rq1-equal-test-count-study-budget-lock/v1",
        "experiment_id": study["experiment_id"],
        "budget_path": STUDY.relative_to(ROOT).as_posix(),
        "sha256": study_sha,
        "change_policy": "New wave-3 budget; all wave-1 and wave-2 study budgets and artifacts remain unchanged.",
    })

    generation = read_json(SOURCE_GENERATION)
    generation["budget_id"] = "rq1-mg50-c1-expansion-wave3-gpt6-luna-medium-1call-4096out-4candidates-20261127"
    generation["scope"] = study["scope"]
    generation["prompt_template_version"] = "c1_mg50_diversity_v3"
    generation["budget"].update({
        "max_calls": 1,
        "max_candidates": 4,
        "per_call_output_tokens": 4096,
        "max_output_tokens": 4096,
        "repair_calls": 0,
        "attempt_policy": "One supplemental wave-3 call per eligible task in a new isolated directory; do not retry after a request may have been sent.",
    })
    generation["validation"].update({"repeat_runs": 3, "target_repeat_runs": 3})
    write_json(GENERATION, generation)

    prompt = (ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_v5.md").read_text(encoding="utf-8")
    prompt = prompt.replace("Supplemental Wave 2", "Supplemental Wave 3")
    prompt = prompt.replace(
        "first-wave C1 candidates",
        "all previously retained MG tests and prior C1 candidates from waves 1 and 2",
    )
    prompt = prompt.replace(
        "The opportunity brief lists official base-test names, the frozen MG seed tests, and first-wave C1 candidates with their correctness/validation dispositions.",
        "The opportunity brief lists the complete current MG suite and prior C1 candidate tests from waves 1 and 2 with their correctness/validation dispositions. Use these only to avoid repeating behaviors; they are not an oracle for expected behavior.",
    )
    PROMPT.write_text(prompt, encoding="utf-8", newline="\n")

    killed_ids = already_targeted_ids()
    TRIAGE.mkdir(parents=True)
    task_rows = []
    for source_dir in sorted(SOURCE_TRIAGE.iterdir()):
        source = source_dir / "mutant_triage.json"
        sidecar = source_dir / "family_selection.json"
        if not source.is_file() or not sidecar.is_file():
            continue
        triage = read_json(source)
        source_sha = digest(source.read_bytes())
        if triage.get("study_budget_sha256") != prior_study_sha:
            raise ValueError(f"{source_dir.name}: source triage is not linked to the prior locked study budget")
        excluded = []
        for decision in triage.get("decisions", []):
            if decision.get("status") == "eligible" and decision.get("selected_for_generation", True) and decision.get("mutant_id") in killed_ids:
                decision["selected_for_generation"] = False
                decision["selection_rationale"] = "Excluded in wave 3 because this survivor already has a triple-killed target verification in the frozen MG-39 C1 suite."
                excluded.append(decision["mutant_id"])
        triage["selected_for_generation_ids"] = [
            row["mutant_id"] for row in triage["decisions"]
            if row.get("status") == "eligible" and row.get("selected_for_generation") is True
        ]
        triage["selected_for_generation_count"] = len(triage["selected_for_generation_ids"])
        triage["study_budget_sha256"] = study_sha
        triage["supplemental_wave"] = {
            "wave": 3,
            "source_triage_path": source.relative_to(ROOT).as_posix(),
            "source_triage_sha256": source_sha,
            "source_study_budget_sha256": prior_study_sha,
            "wave3_study_budget_sha256": study_sha,
            "already_target_verified_ids_excluded": sorted(excluded),
            "decisions_changed": bool(excluded),
            "decision_change_rule": "Unselect previously retained MG target survivors only; keep all original triage classifications and family-selection representatives unchanged.",
        }
        destination = TRIAGE / source_dir.name
        write_json(destination / "mutant_triage.json", triage)
        shutil.copy2(sidecar, destination / "family_selection.json")
        task_rows.append({
            "task_id": source_dir.name,
            "source_triage_path": source.relative_to(ROOT).as_posix(),
            "source_triage_sha256": source_sha,
            "wave3_triage_path": (destination / "mutant_triage.json").relative_to(ROOT).as_posix(),
            "wave3_triage_sha256": digest((destination / "mutant_triage.json").read_bytes()),
            "eligible_fresh_hint_count": triage["selected_for_generation_count"],
            "excluded_already_verified_hint_count": len(excluded),
            "excluded_already_verified_ids": sorted(excluded),
            "generation_excluded": source_dir.name in EXCLUDED_TASKS,
            "generation_exclusion_reason": EXCLUDED_TASKS.get(source_dir.name),
        })

    eligible_tasks = [row["task_id"] for row in task_rows if row["eligible_fresh_hint_count"] and not row["generation_excluded"]]
    manifest = {
        "format": "rq1-equal-test-count-wave3-triage-copy-manifest/v1",
        "wave": 3,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_study_budget_sha256": prior_study_sha,
        "wave3_study_budget_sha256": study_sha,
        "current_mg_suite": "artifacts/results/rq1_equal_test_count_50_20261127/mg_50/frozen_suite",
        "current_mg_test_count": sum(read_json(p).get("selected_generated_test_count", 0) for p in SUITE_ROOT.glob("*/C1/suite_manifest.json")),
        "already_targeted_unique_mutant_count": len(killed_ids),
        "triage_decisions_changed_only_to_exclude_already_verified_target_ids": True,
        "eligible_task_count": len(eligible_tasks),
        "eligible_task_ids": eligible_tasks,
        "excluded_tasks": EXCLUDED_TASKS,
        "task_count": len(task_rows),
        "tasks": task_rows,
    }
    write_json(MG / "wave3_triage_copy_manifest.json", manifest)
    print(json.dumps({
        "current_mg_test_count": manifest["current_mg_test_count"],
        "already_targeted_unique_mutants": len(killed_ids),
        "eligible_wave3_tasks": len(eligible_tasks),
        "eligible_wave3_task_ids": eligible_tasks,
        "fresh_selected_hints": sum(row["eligible_fresh_hint_count"] for row in task_rows if not row["generation_excluded"]),
        "study_budget_sha256": study_sha,
        "triage_manifest": str((MG / "wave3_triage_copy_manifest.json").relative_to(ROOT).as_posix()),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
