from __future__ import annotations

import argparse
import copy
import hashlib
import json
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127"
MG = BASE / "mg_50"
SOURCE_TRIAGE = ROOT / "artifacts/results/rq1_recovery_v2/mutant_triage"
TRIAGE_OUT = MG / "triage_wave4"
STUDY_PATH = ROOT / "config/mg50_equal_test_count/mg50_wave4_study_budget.json"
GENERATION_PATH = ROOT / "config/mg50_equal_test_count/mg50_wave4_generation_budget.json"
GENERATION_PROMPT = ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_v7.md"
SURVIVOR_MANIFEST = ROOT / "artifacts/results/rq1_full_36x1/survivor_only_input_v1/manifest.json"
TMP_ROOT = ROOT / "tmp/mg50_wave4_triage"
EXCLUDED_TASKS = {"cfgpipe": "Excluded because an earlier generation attempt was launched but its response was not captured; no repeat call."}

sys.path.insert(0, str(ROOT / "scripts"))
import run_mutant_family_triage as family_triage  # noqa: E402
import run_mg50_generation_batch as generation_base  # noqa: E402


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def target_ids_in_suite() -> set[str]:
    result: set[str] = set()
    for path in (MG / "frozen_suite").glob("*/C1/suite_manifest.json"):
        manifest = read_json(path)
        for row in manifest.get("selected_tests", []):
            result.update(row.get("target_mutant_ids", []))
    return result


def next_round_robin(families: list[dict[str, Any]], cap: int, already_targeted: set[str]) -> list[dict[str, Any]]:
    previous = family_triage.round_robin_representatives(families, cap)
    prior_ids = {row["representative_mutant_id"] for row in previous}
    remaining = [
        row for row in families
        if row["representative_mutant_id"] not in prior_ids
        and row["representative_mutant_id"] not in already_targeted
    ]
    return family_triage.round_robin_representatives(remaining, cap)


def create_budgets() -> tuple[dict[str, Any], str, dict[str, Any]]:
    study = read_json(ROOT / "config/mg50_equal_test_count/mg50_wave3_study_budget.json")
    study["experiment_id"] = "rq1_equal_test_count_mg50_supplemental_wave4_new_family_triage_20261127"
    study["scope"] = (
        "C1-only MG-50 expansion wave 4. Re-triage the next previously deferred survivor-family representatives "
        "(after the prior 16-family sample), excluding already target-verified mutants. One triage and generation call "
        "per selected task, up to eight candidates; method-blind C1 review and unchanged three-run validation gates. "
        "No later-checkpoint information."
    )
    study["mutant_hint_selection"] = copy.deepcopy(read_json(ROOT / "config/rq1_full_study_budget_v1.json")["mutant_hint_selection"])
    study["mutant_hint_selection"]["guided_max_hints_per_task"] = 16
    study["mutant_hint_selection"]["triage"].update({
        "model": "gpt-6-luna",
        "reasoning_effort": "medium",
        "max_calls_per_task": 1,
        "max_technical_retries_per_task": 0,
        "max_total_calls": 26,
        "max_requested_output_tokens_total": 26 * 4096,
        "max_family_representatives_per_call": 16,
        "requested_output_tokens_per_call": 4096,
        "timeout_seconds_per_attempt": 900,
        "retry_only_if_no_structured_response": False,
        "malformed_or_unavailable_result": "Mark selected families deferred; do not retry or silently pass them to Guided generation.",
    })
    study["generation"].update({
        "max_calls_per_method_task": 1,
        "max_candidates_per_method_task": 8,
        "requested_output_tokens_per_call": 8192,
        "requested_output_tokens_per_method_task": 8192,
    })
    study["candidate_review"].update({
        "calls_per_method_task_max": 1,
        "candidates_per_review_call_max": 8,
        "max_total_calls": 26,
        "requested_output_tokens_per_call": 2048,
        "retry_policy": "One blind C1 review call per task in this wave; do not repeat attempted reviews.",
    })
    study["wave_policy"] = {
        "wave": 4,
        "triage_selection": "Next stratified round-robin family representatives after the prior 16-family sample; exclude mutants already target-verified by the MG-39 frozen suite.",
        "max_triage_calls": 26,
        "max_generation_calls": 26,
        "per_task_triage_calls": 1,
        "per_task_generation_calls": 1,
        "per_task_candidate_file_cap": 8,
        "excluded_tasks": EXCLUDED_TASKS,
        "only_c1_information": True,
        "later_checkpoint_information_used": False,
        "regression_outcomes_used": False,
    }
    if STUDY_PATH.exists() or GENERATION_PATH.exists() or STUDY_PATH.with_name(f"{STUDY_PATH.stem}.lock.json").exists() or GENERATION_PROMPT.exists():
        raise FileExistsError("wave-4 budget outputs already exist; inspect rather than overwrite")
    write_json(STUDY_PATH, study)
    study_sha = sha(STUDY_PATH)
    write_json(STUDY_PATH.with_name(f"{STUDY_PATH.stem}.lock.json"), {
        "format": "rq1-equal-test-count-study-budget-lock/v1",
        "experiment_id": study["experiment_id"],
        "budget_path": STUDY_PATH.relative_to(ROOT).as_posix(),
        "sha256": study_sha,
        "change_policy": "New C1-only wave-4 budget. Waves 1-3 and the MG-39 frozen suite are immutable.",
    })
    generation = read_json(ROOT / "config/mg50_equal_test_count/mg50_wave3_generation_budget.json")
    generation["budget_id"] = "rq1-mg50-c1-wave4-gpt6-luna-medium-1call-8192out-8candidates-20261127"
    generation["scope"] = study["scope"]
    generation["prompt_template_version"] = "c1_mg50_diversity_v4_next_families"
    generation["budget"].update({"max_calls": 1, "max_candidates": 8, "per_call_output_tokens": 8192, "max_output_tokens": 8192, "repair_calls": 0, "attempt_policy": "One generation call per task using newly triaged family representatives; no retries after a request may have been sent."})
    generation["validation"].update({"repeat_runs": 3, "target_repeat_runs": 3})
    write_json(GENERATION_PATH, generation)
    prompt = (ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_v6.md").read_text(encoding="utf-8")
    prompt = prompt.replace("Supplemental Wave 3", "Supplemental Wave 4")
    prompt = prompt.replace("at most {{MAX_CANDIDATE_FILES}} root-level files", "at most {{MAX_CANDIDATE_FILES}} root-level files")
    prompt += (
        "\n\n## Wave-4 guidance\n"
        "The eligible survivors in this prompt come from a new C1-only semantic triage of family representatives "
        "that were deferred solely by the previous per-task family-hint cap. For each independently specified and "
        "publicly observable behavior, you may provide a separate test file (up to the locked cap). A different "
        "boundary input for an already tested requirement is acceptable only when it is directly justified by the "
        "C1 specification, is not a duplicate of any supplied prior test, and plausibly distinguishes a supplied "
        "surviving mutant. Never force a test when the specification does not support its expected result.\n"
    )
    GENERATION_PROMPT.write_text(prompt, encoding="utf-8", newline="\n")
    return study, study_sha, generation


def prepare() -> dict[str, Any]:
    if TRIAGE_OUT.exists():
        raise FileExistsError(f"refusing to overwrite {TRIAGE_OUT}")
    if not SURVIVOR_MANIFEST.is_file():
        raise FileNotFoundError(SURVIVOR_MANIFEST)
    study, study_sha, _ = create_budgets()
    survivor_manifest = read_json(SURVIVOR_MANIFEST)
    target_ids = target_ids_in_suite()
    source_rows = []
    tasks = []
    task_manifest = {}
    for source_dir in sorted(SOURCE_TRIAGE.iterdir()):
        source_path = source_dir / "mutant_triage.json"
        family_path = source_dir / "family_selection.json"
        if not source_path.is_file() or not family_path.is_file() or source_dir.name in EXCLUDED_TASKS:
            continue
        task = source_dir.name
        if task not in survivor_manifest.get("tasks", {}):
            continue
        task_row, package, records_path, survivors, package_root, _ = family_triage.load_task_inputs(survivor_manifest, task)
        old_triage = read_json(source_path)
        old_selection = read_json(family_path)
        old_study_lock = read_json(source_path.with_name("mutant_triage.json").with_name("unused")) if False else None
        selected_ids_old = set(old_selection["selected_representative_ids"])
        raw_records = {row["mutant_id"]: row for row in survivors}
        families_for_selection = []
        selected_new_ids: set[str] = set()
        # Reconstruct family records for the existing deterministic selector, then ask it for the next stratum-balanced batch.
        family_by_id = {row["representative_mutant_id"]: row for row in old_selection["family_members"]}
        for fam in old_selection["family_members"]:
            rep_id = fam["representative_mutant_id"]
            if rep_id not in raw_records:
                raise ValueError(f"{task}: selected family representative is absent from the survivor inventory")
            families_for_selection.append({
                "family_id": fam["family_id"],
                "family_key": fam["family_key"],
                "representative_mutant_id": rep_id,
                "members": [raw_records[mid] for mid in fam["member_ids"]],
            })
        selector = family_triage.round_robin_representatives
        family_triage.round_robin_representatives = lambda rows, cap, selected=selected_ids_old, targets=target_ids: selector(
            [row for row in rows if row["representative_mutant_id"] not in selected and row["representative_mutant_id"] not in targets], cap
        )
        try:
            # build_selection re-derives all keys from complete survivor records; this preserves the exact family key policy.
            selection = family_triage.build_selection(task, task_row, package, records_path, survivors, package_root, 16)
        finally:
            family_triage.round_robin_representatives = selector
        # The selector excludes the original 16 and target-verified representatives. Bind this rule into the sidecar hash.
        selection["family_selection_rule"] = "Next lexicographically smallest representative per exact normalized-diff family; round-robin by source_file/edit-kind after excluding the prior 16-family sample and all target-verified IDs in MG-39."
        payload = dict(selection)
        payload.pop("selection_manifest_sha256", None)
        payload.pop("selected_representatives", None)
        payload.pop("package_hashes", None)
        selection_sha = family_triage.sha256_bytes(family_triage.stable_json_bytes(payload))
        selection["selection_manifest_sha256"] = selection_sha
        selected_new_ids = set(selection["selected_representative_ids"])
        if not selected_new_ids:
            continue
        out = TRIAGE_OUT / task
        out.mkdir(parents=True, exist_ok=False)
        write_json(out / "family_selection.json", selection)
        selected_path = out / "selected_representatives.json"
        write_json(selected_path, selection["selected_representatives"])
        prompt, input_manifest = family_triage.make_prompt(task, package, package_root, selected_path, study)
        prompt_path = out / "triage_prompt.md"
        manifest_path = out / "triage_input_manifest.json"
        prompt_path.write_text(prompt, encoding="utf-8", newline="\n")
        write_json(manifest_path, input_manifest)
        source_sha = sha(source_path)
        source_family_sha = sha(family_path)
        task_manifest[task] = {
            "task_id": task,
            "source_triage_path": source_path.relative_to(ROOT).as_posix(),
            "source_triage_sha256": source_sha,
            "source_family_selection_sha256": source_family_sha,
            "source_mutant_records_path": str(records_path.relative_to(ROOT).as_posix()),
            "source_mutant_records_sha256": sha(records_path),
            "selected_representative_ids": selection["selected_representative_ids"],
            "selected_family_count": selection["selected_family_count"],
            "target_verified_ids_excluded_count": sum(rep in target_ids for rep in selected_ids_old),
            "selection_manifest_sha256": selection_sha,
            "prompt_sha256": sha(prompt_path),
            "input_manifest_sha256": sha(manifest_path),
        }
        tasks.append(task)
    if not tasks:
        raise ValueError("no untriaged C1 survivor families remain after target-ID exclusion")
    run_manifest = {
        "format": "rq1-equal-test-count-wave4-family-triage-inputs/v1",
        "wave": 4,
        "study_budget_path": STUDY_PATH.relative_to(ROOT).as_posix(),
        "study_budget_sha256": study_sha,
        "generation_budget_path": GENERATION_PATH.relative_to(ROOT).as_posix(),
        "generation_prompt_path": GENERATION_PROMPT.relative_to(ROOT).as_posix(),
        "current_mg_suite": "artifacts/results/rq1_equal_test_count_50_20261127/mg_50/frozen_suite",
        "current_mg_added_test_count": 39,
        "current_unique_target_verified_mutant_count": len(target_ids),
        "selection_policy": "Next 16-family stratified sample after prior family cap; exclude previously selected representative families and already target-verified MG mutants.",
        "only_c1_information": True,
        "later_checkpoint_information_used": False,
        "regression_outcomes_used": False,
        "task_count": len(tasks),
        "tasks": task_manifest,
        "triage_status": "prepared_pending_llm_calls",
    }
    write_json(MG / "wave4_family_triage_manifest.json", run_manifest)
    return run_manifest


def build_wave4_triage(task: str, response: dict[str, Any], call: dict[str, Any], study_sha: str) -> dict[str, Any]:
    task_meta = read_json(MG / "wave4_family_triage_manifest.json")["tasks"][task]
    source = read_json(ROOT / task_meta["source_triage_path"])
    selection = read_json(TRIAGE_OUT / task / "family_selection.json")
    response_by_id = {row["mutant_id"]: row for row in response["decisions"]}
    selected_ids = set(selection["selected_representative_ids"])
    decisions = []
    for old in source["decisions"]:
        row = copy.deepcopy(old)
        mid = row["mutant_id"]
        row["selected_for_generation"] = False
        row["selection_rationale"] = "Not selected for this supplemental wave-4 family batch; existing C1 triage record preserved as context only."
        if mid in selected_ids:
            new = response_by_id[mid]
            status = new["status"]
            details = [new.get("specification_reference"), new.get("observable_behavior"), new.get("trigger"), new.get("expected_result")]
            if status == "eligible" and any(not isinstance(value, str) or not value.strip() for value in details):
                status = "deferred"
                new_rationale = "Structured response omitted required C1 specification, public behavior, trigger, or expected result; deferred under the validation rules."
            else:
                new_rationale = new["rationale"].strip()
            row.update({
                "status": status,
                "rationale": new_rationale,
                "specification_reference": new.get("specification_reference") if status == "eligible" else None,
                "observable_behavior": new.get("observable_behavior") if status == "eligible" else None,
                "trigger": new.get("trigger") if status == "eligible" else None,
                "expected_result": new.get("expected_result") if status == "eligible" else None,
                "selected_for_generation": status == "eligible",
                "selection_rationale": "Wave-4 C1-only semantic triage of a newly sampled survivor family representative." if status == "eligible" else "Not eligible after wave-4 C1-only semantic triage.",
                "behavior_family_id": next((x["family_id"] for x in selection["family_members"] if x["representative_mutant_id"] == mid), row.get("behavior_family_id")),
            })
        decisions.append(row)
    selected_for_generation_ids = [row["mutant_id"] for row in decisions if row.get("selected_for_generation")]
    return {
        "schema_version": "rq1-mutant-triage/v2",
        "task_id": task,
        "trajectory_id": source["trajectory_id"],
        "checkpoint_id": "C1",
        "mutation_record_set_sha256": source["mutation_record_set_sha256"],
        "reviewed_at_utc": datetime.now(timezone.utc).isoformat(),
        "review_basis": "New selected representatives were judged only against the sanitized C1 specification, C1 source, and legal base tests; prior triage decisions were retained but not used to infer expected behavior. No hidden/future data or regression outcomes.",
        "study_budget_sha256": study_sha,
        "triage_prompt_version": "rq1_mg50_next_family_c1_triage_wave4_v1",
        "triage_prompt_sha256": task_meta["prompt_sha256"],
        "triage_input_manifest_sha256": task_meta["input_manifest_sha256"],
        "family_selection": {
            "policy_id": "rq1-survivor-family-selection/v1",
            "selection_manifest_sha256": selection["selection_manifest_sha256"],
            "selected_representative_ids": selection["selected_representative_ids"],
            "per_task_family_cap": 16,
            "survivor_count": selection["survivor_count"],
            "family_count": selection["family_count"],
            "selected_family_count": selection["selected_family_count"],
        },
        "llm_triage": call,
        "decisions": decisions,
        "decision_counts": dict(sorted(Counter(row["status"] for row in decisions).items())),
        "selected_for_generation_count": len(selected_for_generation_ids),
        "selected_for_generation_ids": selected_for_generation_ids,
        "supplemental_wave": {"wave": 4, "selection_manifest_sha256": selection["selection_manifest_sha256"], "selected_new_family_count": selection["selected_family_count"], "previously_target_verified_mutants_excluded": True},
    }


def run_triage(tasks_filter: set[str] | None = None) -> dict[str, Any]:
    manifest = read_json(MG / "wave4_family_triage_manifest.json")
    study = read_json(STUDY_PATH)
    study_sha = sha(STUDY_PATH)
    lock = read_json(STUDY_PATH.with_name(f"{STUDY_PATH.stem}.lock.json"))
    if lock.get("sha256") != study_sha or lock.get("experiment_id") != study.get("experiment_id"):
        raise ValueError("wave-4 study-budget lock mismatch")
    task_ids = sorted(manifest["tasks"])
    selected_tasks = [task for task in task_ids if tasks_filter is None or task in tasks_filter]
    unknown = sorted((tasks_filter or set()) - set(task_ids))
    if unknown:
        raise ValueError(f"unknown wave-4 triage tasks: {unknown}")
    call_records = []
    codex = family_triage.find_codex()
    for index, task in enumerate(selected_tasks, 1):
        task_dir = TRIAGE_OUT / task
        run_path = task_dir / "triage_call.json"
        response_path = task_dir / "triage_response.json"
        if run_path.is_file():
            call = read_json(run_path)
        else:
            selected = read_json(task_dir / "selected_representatives.json")
            expected_ids = [row["mutant_id"] for row in selected]
            stage_dir = task_dir / "isolated_stage"
            stage_dir.mkdir(parents=True, exist_ok=True)
            cmd = [
                codex, "exec", "--ephemeral", "-c", 'model_reasoning_effort="medium"',
                "--model", "gpt-6-luna", "--sandbox", "read-only", "--skip-git-repo-check",
                "--cd", str(stage_dir), "--output-schema", str(family_triage.RESPONSE_SCHEMA),
                "--output-last-message", str(response_path), "--json", "-",
            ]
            started = datetime.now(timezone.utc).isoformat()
            try:
                with tempfile.TemporaryDirectory(prefix=f"mg50w4-{task}-", dir=TMP_ROOT) as cwd:
                    result = subprocess.run(cmd, input=(task_dir / "triage_prompt.md").read_text(encoding="utf-8"), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=930, check=False)
                stdout, stderr, exit_code = result.stdout, result.stderr, result.returncode
            except subprocess.TimeoutExpired as error:
                stdout = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
                stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
                exit_code = None
            events_path = task_dir / "codex_events.jsonl"
            stderr_path = task_dir / "codex_stderr.log"
            events_path.write_text(stdout, encoding="utf-8")
            stderr_path.write_text(stderr, encoding="utf-8")
            response_valid = response_path.is_file() and family_triage.validate_response(response_path, expected_ids) is not None
            call = {
                "task_id": task,
                "status": "response_valid" if response_valid else "response_invalid_or_unavailable",
                "calls": 1,
                "started_at_utc": started,
                "finished_at_utc": datetime.now(timezone.utc).isoformat(),
                "exit_code": exit_code,
                "study_budget_sha256": study_sha,
                "selected_representatives_sha256": sha(task_dir / "selected_representatives.json"),
                "selection_manifest_sha256": read_json(task_dir / "family_selection.json")["selection_manifest_sha256"],
                "prompt_sha256": sha(task_dir / "triage_prompt.md"),
                "input_manifest_sha256": sha(task_dir / "triage_input_manifest.json"),
                "response_sha256": sha(response_path) if response_path.is_file() else None,
                "response_valid": response_valid,
                "token_usage": family_triage.find_usage(stdout),
                "events_path": events_path.name,
                "stderr_path": stderr_path.name,
            }
            write_json(run_path, call)
        if call.get("response_valid") and response_path.is_file():
            response = read_json(response_path)
            triage = build_wave4_triage(task, response, call, study_sha)
            write_json(task_dir / "mutant_triage.json", triage)
        call_records.append(call)
        all_calls = [read_json(TRIAGE_OUT / item / "triage_call.json") for item in task_ids if (TRIAGE_OUT / item / "triage_call.json").is_file()]
        manifest["triage_status"] = "in_progress"
        manifest["completed_call_count"] = sum(row.get("status") == "response_valid" for row in all_calls)
        manifest["call_records"] = all_calls
        write_json(MG / "wave4_family_triage_manifest.json", manifest)
        print(json.dumps({"index": index, "task_id": task, "status": call.get("status"), "eligible_hints": read_json(task_dir / "mutant_triage.json").get("selected_for_generation_count") if (task_dir / "mutant_triage.json").is_file() else 0, "token_usage": call.get("token_usage")}, ensure_ascii=True), flush=True)
    all_calls = [read_json(TRIAGE_OUT / item / "triage_call.json") for item in task_ids if (TRIAGE_OUT / item / "triage_call.json").is_file()]
    manifest["triage_status"] = "complete" if len(all_calls) == len(task_ids) and all(row.get("status") == "response_valid" for row in all_calls) else "in_progress" if all(row.get("status") == "response_valid" for row in all_calls) else "completed_with_unavailable_or_invalid_responses"
    manifest["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
    manifest["completed_call_count"] = sum(row.get("status") == "response_valid" for row in all_calls)
    manifest["call_records"] = all_calls
    write_json(MG / "wave4_family_triage_manifest.json", manifest)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("prepare", "triage", "all"), default="all")
    parser.add_argument("--task", action="append", help="Limit the triage calls to these already prepared tasks")
    args = parser.parse_args()
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    if args.phase in {"prepare", "all"}:
        manifest = prepare()
        print(json.dumps({"prepared_task_count": manifest["task_count"], "study_budget_sha256": manifest["study_budget_sha256"], "tasks": sorted(manifest["tasks"])}, ensure_ascii=True, indent=2), flush=True)
    if args.phase in {"triage", "all"}:
        manifest = run_triage(set(args.task) if args.task else None)
        print(json.dumps({"triage_status": manifest["triage_status"], "task_count": manifest["task_count"], "completed_call_count": manifest.get("completed_call_count")}, ensure_ascii=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
