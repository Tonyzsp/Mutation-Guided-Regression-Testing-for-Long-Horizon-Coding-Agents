from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127"
MG = BASE / "mg_50"
TASKS = ["circuit_eval", "database_migration", "dynamic_buffer", "migrate_configs", "mvvault"]
STUDY = BASE / "mg50_wave5_study_budget.json"
GENERATION = BASE / "mg50_wave5_generation_budget.json"
TRIAGE = MG / "triage_wave5"


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    adjustment = MG / "wave5_l2m_family_exhaustion_adjustment.json"
    if adjustment.exists():
        raise FileExistsError(adjustment)
    old_study_hash = sha(STUDY)
    old_lock = read_json(STUDY.with_name(f"{STUDY.stem}.lock.json"))
    archived_study = BASE / "mg50_wave5_study_budget_pre_l2m_adjustment.json"
    archived_lock = BASE / "mg50_wave5_study_budget_pre_l2m_adjustment.lock.json"
    shutil.copy2(STUDY, archived_study)
    shutil.copy2(STUDY.with_name(f"{STUDY.stem}.lock.json"), archived_lock)
    study = read_json(STUDY)
    study["scope"] = (
        "C1-only MG-50 top-up wave 5 for five tasks with remaining fresh survivor families after excluding "
        "the original and wave-4 family samples and all target-verified mutants in the MG-47 candidate suite. "
        "l2m is omitted because no additional family representative remains after these exclusions. "
        "One triage and generation call per task, up to eight candidates."
    )
    study["mutant_hint_selection"]["triage"]["max_total_calls"] = len(TASKS)
    study["mutant_hint_selection"]["triage"]["max_requested_output_tokens_total"] = len(TASKS) * study["mutant_hint_selection"]["triage"]["requested_output_tokens_per_call"]
    study["candidate_review"]["max_total_calls"] = len(TASKS)
    study["wave_policy"]["task_scope"] = TASKS
    study["wave_policy"]["max_triage_calls"] = len(TASKS)
    study["wave_policy"]["max_generation_calls"] = len(TASKS)
    study["wave_policy"]["omitted_task"] = {
        "task_id": "l2m",
        "reason": "All family representatives are in the prior original/wave-4 sample or are target-verified in the MG-47 candidate suite; no fresh representative remains.",
    }
    write_json(STUDY, study)
    study_hash = sha(STUDY)
    write_json(STUDY.with_name(f"{STUDY.stem}.lock.json"), {
        "format": "rq1-equal-test-count-study-budget-lock/v1",
        "experiment_id": study["experiment_id"],
        "budget_path": STUDY.relative_to(ROOT).as_posix(),
        "sha256": study_hash,
        "change_policy": "Pre-call scope adjustment after confirming l2m has no fresh family; no triage or generation calls had been made under the prior hash. Archived pre-adjustment budget and lock are preserved.",
    })
    generation = read_json(GENERATION)
    generation["scope"] = study["scope"]
    write_json(GENERATION, generation)

    task_rows = {}
    for task in TASKS:
        task_dir = TRIAGE / task
        selection_path = task_dir / "family_selection.json"
        prompt_path = task_dir / "triage_prompt.md"
        input_path = task_dir / "triage_input_manifest.json"
        task_rows[task] = {
            "task_id": task,
            "selected_representative_ids": read_json(selection_path)["selected_representative_ids"],
            "selection_manifest_sha256": read_json(selection_path)["selection_manifest_sha256"],
            "prompt_sha256": sha(prompt_path),
            "input_manifest_sha256": sha(input_path),
            "status": "prepared_pending_llm_call",
        }
    manifest = {
        "format": "rq1-equal-test-count-wave5-family-triage-inputs/v1",
        "wave": 5,
        "study_budget_path": STUDY.relative_to(ROOT).as_posix(),
        "study_budget_sha256": study_hash,
        "generation_budget_path": GENERATION.relative_to(ROOT).as_posix(),
        "generation_prompt_path": "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_v8.md",
        "current_candidate_suite_added_test_count": 47,
        "only_c1_information": True,
        "later_checkpoint_information_used": False,
        "regression_outcomes_used": False,
        "task_selection_basis": "C1-only wave-4 strict retained-test outcomes; no later-checkpoint outcomes.",
        "task_count": len(task_rows),
        "omitted_tasks": [study["wave_policy"]["omitted_task"]],
        "tasks": task_rows,
        "triage_status": "prepared_pending_llm_calls",
        "pre_adjustment_study_budget_sha256": old_study_hash,
        "pre_adjustment_lock_sha256": old_lock.get("sha256"),
        "adjustment_created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(MG / "wave5_family_triage_manifest.json", manifest)
    write_json(adjustment, {
        "wave": 5,
        "omitted_task": "l2m",
        "reason": "No fresh family representative remained after excluding the original selected sample, wave-4 sample, and already triple-killed mutant IDs.",
        "calls_under_pre_adjustment_budget": 0,
        "pre_adjustment_budget_sha256": old_study_hash,
        "final_study_budget_sha256": study_hash,
        "archived_pre_adjustment_budget": archived_study.relative_to(ROOT).as_posix(),
        "archived_pre_adjustment_lock": archived_lock.relative_to(ROOT).as_posix(),
    })
    print(json.dumps({"study_budget_sha256": study_hash, "tasks": list(task_rows), "omitted": "l2m: no fresh families", "triage_manifest": "artifacts/results/rq1_equal_test_count_50_20261127/mg_50/wave5_family_triage_manifest.json"}, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
