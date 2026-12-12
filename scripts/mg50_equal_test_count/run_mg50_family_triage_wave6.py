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
SURVIVOR_MANIFEST = ROOT / "artifacts/results/rq1_full_36x1/survivor_only_input_v1/manifest.json"
TRIAGE_OUT = MG / "triage_wave6"
STUDY_PATH = ROOT / "config/mg50_equal_test_count/mg50_wave6_study_budget.json"
GENERATION_PATH = ROOT / "config/mg50_equal_test_count/mg50_wave6_generation_budget.json"
GENERATION_PROMPT = ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_wave6.md"
TMP_ROOT = ROOT / "tmp/mg50_wave6_triage"
TASKS = ["circuit_eval", "database_migration", "dynamic_buffer", "migrate_configs", "mvvault"]

sys.path.insert(0, str(ROOT / "scripts"))
import run_mutant_family_triage as family_triage  # noqa: E402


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


def target_verified_ids() -> set[str]:
    ids: set[str] = set()
    for path in (MG / "frozen_suite").glob("*/C1/suite_manifest.json"):
        for row in read_json(path).get("selected_tests", []):
            ids.update(row.get("target_mutant_ids", []))
    validation_root = ROOT / "artifacts/results/mg50w4v"
    for path in validation_root.glob("*/04/validation.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("status") == "retained":
                    ids.update(item.get("mutant_id") for item in row.get("target_mutant_results", []) if item.get("mutant_id"))
    wave5_root = ROOT / "artifacts/results/mg50w5v"
    for path in wave5_root.glob("*/05/validation.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("status") == "retained":
                    ids.update(item.get("mutant_id") for item in row.get("target_mutant_results", []) if item.get("mutant_id"))
    return ids


def build_study() -> tuple[dict[str, Any], str]:
    study = read_json(ROOT / "config/mg50_equal_test_count/mg50_wave5_study_budget.json")
    study["experiment_id"] = "rq1_equal_test_count_mg50_supplemental_wave6_20261127"
    study["scope"] = (
        "C1-only MG-50 top-up wave 6 for five tasks with strict C1-retained tests in wave 4 or 5. "
        "Select the next survivor-family representatives after the original, wave-4, and wave-5 family samples, "
        "excluding all target-verified mutants in the MG-49 candidate suite. One triage and generation call per task, "
        "up to eight candidates. Preserve method-blind review and all three-run C1/target-mutant gates."
    )
    study["mutant_hint_selection"]["triage"].update({
        "max_calls_per_task": 1,
        "max_technical_retries_per_task": 0,
        "max_total_calls": len(TASKS),
        "max_requested_output_tokens_total": len(TASKS) * 4096,
        "requested_output_tokens_per_call": 4096,
        "timeout_seconds_per_attempt": 900,
        "malformed_or_unavailable_result": "Mark selected families deferred; do not retry or pass them to Guided generation.",
    })
    study["generation"].update({"max_calls_per_method_task": 1, "max_candidates_per_method_task": 8, "requested_output_tokens_per_call": 8192, "requested_output_tokens_per_method_task": 8192})
    study["candidate_review"].update({"calls_per_method_task_max": 1, "candidates_per_review_call_max": 8, "max_total_calls": len(TASKS), "requested_output_tokens_per_call": 2048, "retry_policy": "One blind C1 review call per task; do not repeat an attempted review."})
    study["wave_policy"] = {
        "wave": 6,
        "task_scope": TASKS,
        "task_selection_basis": "Tasks with tests retained by fixed C1 validation gates in wave 4 or 5; no later-checkpoint outcomes used.",
        "triage_selection": "Next stratified family representatives after the original, wave-4, and wave-5 family samples; exclude target-verified IDs from the MG-49 candidate suite.",
        "max_triage_calls": len(TASKS),
        "max_generation_calls": len(TASKS),
        "per_task_triage_calls": 1,
        "per_task_generation_calls": 1,
        "per_task_candidate_file_cap": 8,
        "only_c1_information": True,
        "later_checkpoint_information_used": False,
        "regression_outcomes_used": False,
    }
    if any(p.exists() for p in (STUDY_PATH, GENERATION_PATH, TRIAGE_OUT)):
        raise FileExistsError("wave-6 outputs already exist; inspect rather than overwrite")
    write_json(STUDY_PATH, study)
    study_sha = sha(STUDY_PATH)
    write_json(STUDY_PATH.with_name(f"{STUDY_PATH.stem}.lock.json"), {
        "format": "rq1-equal-test-count-study-budget-lock/v1",
        "experiment_id": study["experiment_id"],
        "budget_path": STUDY_PATH.relative_to(ROOT).as_posix(),
        "sha256": study_sha,
        "change_policy": "New limited wave-6 budget; prior MG suite, waves 1-5 and their logs remain immutable.",
    })
    generation = read_json(ROOT / "config/mg50_equal_test_count/mg50_wave5_generation_budget.json")
    generation["budget_id"] = "rq1-mg50-c1-wave6-gpt6-luna-medium-1call-8192out-8candidates-20261127"
    generation["scope"] = study["scope"]
    generation["prompt_template_version"] = "c1_mg50_next_family_wave6"
    generation["budget"].update({"max_calls": 1, "max_candidates": 8, "per_call_output_tokens": 8192, "max_output_tokens": 8192, "repair_calls": 0, "attempt_policy": "One generation call per focused task using fresh C1 survivor-family hints; no retries after a request may have been sent."})
    generation["validation"].update({"repeat_runs": 3, "target_repeat_runs": 3})
    write_json(GENERATION_PATH, generation)
    prompt = (ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_v8.md").read_text(encoding="utf-8")
    prompt = prompt.replace("Supplemental Wave 4", "Supplemental Wave 6")
    prompt += (
        "\n\n## Wave-6 guidance\n"
        "The hints in this call come from a new, next-round family sample and exclude target mutants already verified "
        "in the C1 candidate suite. Prior C1 candidate code and C1-only dispositions are provided to avoid duplication. "
        "You may generate separate tests for independent specified public behaviors, up to the locked cap. Do not force "
        "an assertion when the specification does not support it.\n"
    )
    GENERATION_PROMPT.write_text(prompt, encoding="utf-8", newline="\n")
    return study, study_sha


def prepare() -> dict[str, Any]:
    if not SURVIVOR_MANIFEST.is_file():
        raise FileNotFoundError(SURVIVOR_MANIFEST)
    study, study_sha = build_study()
    survivor_manifest = read_json(SURVIVOR_MANIFEST)
    all_targets = target_verified_ids()
    TRIAGE_OUT.mkdir(parents=True)
    task_manifest = {}
    original_selector = family_triage.round_robin_representatives
    for task in TASKS:
        source_path = SOURCE_TRIAGE / task / "mutant_triage.json"
        family_path = SOURCE_TRIAGE / task / "family_selection.json"
        if not source_path.is_file() or not family_path.is_file():
            raise FileNotFoundError(f"{task}: original C1 family triage source missing")
        if task not in survivor_manifest.get("tasks", {}):
            raise ValueError(f"{task}: not in the locked survivor-only input manifest")
        task_row, package, records_path, survivors, package_root, _ = family_triage.load_task_inputs(survivor_manifest, task)
        previous_selection = read_json(family_path)
        wave4_selection_path = MG / "triage_wave4" / task / "family_selection.json"
        if not wave4_selection_path.is_file():
            raise FileNotFoundError(f"{task}: wave-4 selected-family manifest missing")
        wave4_ids = set(read_json(wave4_selection_path)["selected_representative_ids"])
        wave5_selection_path = MG / "triage_wave5" / task / "family_selection.json"
        wave5_ids = set(read_json(wave5_selection_path)["selected_representative_ids"]) if wave5_selection_path.is_file() else set()
        original_ids = set(previous_selection["selected_representative_ids"])
        def exclude_prior(families: list[dict[str, Any]], cap: int, original=original_ids, wave4=wave4_ids, wave5=wave5_ids, verified=all_targets):
            rows = [row for row in families if row["representative_mutant_id"] not in original and row["representative_mutant_id"] not in wave4 and row["representative_mutant_id"] not in wave5 and row["representative_mutant_id"] not in verified]
            return original_selector(rows, cap)
        family_triage.round_robin_representatives = exclude_prior
        try:
            selection = family_triage.build_selection(task, task_row, package, records_path, survivors, package_root, 16)
        finally:
            family_triage.round_robin_representatives = original_selector
        selection["family_selection_rule"] = "Next stratified representatives after the original, wave-4, and wave-5 samples; exclude target-verified IDs from MG-49."
        payload = dict(selection)
        for key in ("selection_manifest_sha256", "selected_representatives", "package_hashes"):
            payload.pop(key, None)
        selection["selection_manifest_sha256"] = family_triage.sha256_bytes(family_triage.stable_json_bytes(payload))
        if not selection["selected_representative_ids"]:
            continue
        out = TRIAGE_OUT / task
        out.mkdir(parents=True, exist_ok=False)
        write_json(out / "family_selection.json", selection)
        selected_path = out / "selected_representatives.json"
        write_json(selected_path, selection["selected_representatives"])
        prompt, input_manifest = family_triage.make_prompt(task, package, package_root, selected_path, study)
        (out / "triage_prompt.md").write_text(prompt, encoding="utf-8", newline="\n")
        write_json(out / "triage_input_manifest.json", input_manifest)
        task_manifest[task] = {
            "task_id": task,
            "source_triage_path": source_path.relative_to(ROOT).as_posix(),
            "source_triage_sha256": sha(source_path),
            "source_mutant_records_path": str(records_path.relative_to(ROOT).as_posix()),
            "source_mutant_records_sha256": sha(records_path),
            "wave4_selected_family_ids": sorted(wave4_ids),
            "wave5_selected_family_ids": sorted(wave5_ids),
            "selected_representative_ids": selection["selected_representative_ids"],
            "selection_manifest_sha256": selection["selection_manifest_sha256"],
            "prompt_sha256": sha(out / "triage_prompt.md"),
            "input_manifest_sha256": sha(out / "triage_input_manifest.json"),
        }
    if set(task_manifest) != set(TASKS):
        raise ValueError(f"wave-6 did not prepare all focused tasks: {sorted(set(TASKS) - set(task_manifest))}")
    manifest = {
        "format": "rq1-equal-test-count-wave6-family-triage-inputs/v1",
        "wave": 6,
        "study_budget_path": STUDY_PATH.relative_to(ROOT).as_posix(),
        "study_budget_sha256": study_sha,
        "generation_budget_path": GENERATION_PATH.relative_to(ROOT).as_posix(),
        "generation_prompt_path": GENERATION_PROMPT.relative_to(ROOT).as_posix(),
        "current_candidate_suite_added_test_count": 49,
        "current_target_verified_unique_mutant_count": len(all_targets),
        "task_selection_basis": "C1-only retained status in wave 4 or wave 5; no later-checkpoint information used.",
        "only_c1_information": True,
        "later_checkpoint_information_used": False,
        "regression_outcomes_used": False,
        "task_count": len(task_manifest),
        "tasks": task_manifest,
        "triage_status": "prepared_pending_llm_calls",
    }
    write_json(MG / "wave6_family_triage_manifest.json", manifest)
    return manifest


def finalize_triage(task: str, response: dict[str, Any], call: dict[str, Any], study_sha: str) -> dict[str, Any]:
    manifest = read_json(MG / "wave6_family_triage_manifest.json")
    task_meta = manifest["tasks"][task]
    old = read_json(ROOT / task_meta["source_triage_path"])
    selection = read_json(TRIAGE_OUT / task / "family_selection.json")
    response_by_id = {row["mutant_id"]: row for row in response["decisions"]}
    selected = set(selection["selected_representative_ids"])
    family_by_rep = {row["representative_mutant_id"]: row["family_id"] for row in selection["family_members"]}
    decisions = []
    for decision in old["decisions"]:
        row = copy.deepcopy(decision)
        row["selected_for_generation"] = False
        row["selection_rationale"] = "Not selected for focused wave-6 family triage; prior C1 decision preserved only as history."
        if row["mutant_id"] in selected:
            judged = response_by_id[row["mutant_id"]]
            status = judged["status"]
            values = [judged.get(key) for key in ("specification_reference", "observable_behavior", "trigger", "expected_result")]
            rationale = judged["rationale"].strip()
            if status == "eligible" and any(not isinstance(value, str) or not value.strip() for value in values):
                status = "deferred"
                rationale = "Required C1 specification/public behavior/trigger/oracle fields were incomplete; deferred by the validator."
            row.update({
                "status": status,
                "rationale": rationale,
                "specification_reference": judged.get("specification_reference") if status == "eligible" else None,
                "observable_behavior": judged.get("observable_behavior") if status == "eligible" else None,
                "trigger": judged.get("trigger") if status == "eligible" else None,
                "expected_result": judged.get("expected_result") if status == "eligible" else None,
                "selected_for_generation": status == "eligible",
                "selection_rationale": "Wave-6 C1-only semantic triage of a fresh family representative." if status == "eligible" else "Not eligible after wave-6 C1-only triage.",
                "behavior_family_id": family_by_rep.get(row["mutant_id"], row.get("behavior_family_id")),
            })
        decisions.append(row)
    ids = [row["mutant_id"] for row in decisions if row.get("selected_for_generation")]
    return {
        "schema_version": "rq1-mutant-triage/v2",
        "task_id": task,
        "trajectory_id": old["trajectory_id"],
        "checkpoint_id": "C1",
        "mutation_record_set_sha256": old["mutation_record_set_sha256"],
        "reviewed_at_utc": datetime.now(timezone.utc).isoformat(),
        "review_basis": "Wave-6 selected representatives were assessed solely against the sanitized C1 specification, source and legal base tests. No hidden/future information or later regression outcomes.",
        "study_budget_sha256": study_sha,
        "triage_prompt_version": "rq1_mg50_next_family_c1_triage_wave6_v1",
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
        "selected_for_generation_count": len(ids),
        "selected_for_generation_ids": ids,
        "supplemental_wave": {"wave": 6, "previous_target_verified_mutants_excluded": True, "fresh_family_sample": True},
    }


def run_triage(task_filter: set[str] | None = None) -> dict[str, Any]:
    manifest = read_json(MG / "wave6_family_triage_manifest.json")
    study_sha = sha(STUDY_PATH)
    lock = read_json(STUDY_PATH.with_name(f"{STUDY_PATH.stem}.lock.json"))
    if lock.get("sha256") != study_sha:
        raise ValueError("wave-6 study-budget lock mismatch")
    tasks = [task for task in TASKS if task_filter is None or task in task_filter]
    if task_filter and task_filter - set(TASKS):
        raise ValueError(f"unknown wave-6 tasks: {sorted(task_filter - set(TASKS))}")
    codex = family_triage.find_codex()
    for index, task in enumerate(tasks, 1):
        task_dir = TRIAGE_OUT / task
        run_path = task_dir / "triage_call.json"
        response_path = task_dir / "triage_response.json"
        if not run_path.is_file():
            expected_ids = [row["mutant_id"] for row in read_json(task_dir / "selected_representatives.json")]
            stage = task_dir / "isolated_stage"
            stage.mkdir(parents=True, exist_ok=True)
            command = [codex, "exec", "--ephemeral", "-c", 'model_reasoning_effort="medium"', "--model", "gpt-6-luna", "--sandbox", "read-only", "--skip-git-repo-check", "--cd", str(stage), "--output-schema", str(family_triage.RESPONSE_SCHEMA), "--output-last-message", str(response_path), "--json", "-"]
            started = datetime.now(timezone.utc).isoformat()
            try:
                with tempfile.TemporaryDirectory(prefix=f"mg50w5-{task}-", dir=TMP_ROOT) as cwd:
                    result = subprocess.run(command, input=(task_dir / "triage_prompt.md").read_text(encoding="utf-8"), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=930, check=False)
                stdout, stderr, exit_code = result.stdout, result.stderr, result.returncode
            except subprocess.TimeoutExpired as error:
                stdout = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
                stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
                exit_code = None
            (task_dir / "codex_events.jsonl").write_text(stdout, encoding="utf-8")
            (task_dir / "codex_stderr.log").write_text(stderr, encoding="utf-8")
            valid = response_path.is_file() and family_triage.validate_response(response_path, expected_ids) is not None
            call = {
                "task_id": task,
                "status": "response_valid" if valid else "response_invalid_or_unavailable",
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
                "response_valid": valid,
                "token_usage": family_triage.find_usage(stdout),
            }
            write_json(run_path, call)
        call = read_json(run_path)
        if call.get("response_valid"):
            triage = finalize_triage(task, read_json(response_path), call, study_sha)
            write_json(task_dir / "mutant_triage.json", triage)
        manifest["completed_call_count"] = sum((TRIAGE_OUT / item / "triage_call.json").is_file() for item in TASKS)
        manifest["call_records"] = [read_json(TRIAGE_OUT / item / "triage_call.json") for item in TASKS if (TRIAGE_OUT / item / "triage_call.json").is_file()]
        manifest["triage_status"] = "in_progress"
        write_json(MG / "wave6_family_triage_manifest.json", manifest)
        print(json.dumps({"index": index, "task_id": task, "status": call.get("status"), "eligible_hints": read_json(task_dir / "mutant_triage.json").get("selected_for_generation_count") if (task_dir / "mutant_triage.json").is_file() else 0, "token_usage": call.get("token_usage")}, ensure_ascii=True), flush=True)
    calls = [read_json(TRIAGE_OUT / task / "triage_call.json") for task in TASKS if (TRIAGE_OUT / task / "triage_call.json").is_file()]
    manifest["triage_status"] = "complete" if len(calls) == len(TASKS) and all(row.get("status") == "response_valid" for row in calls) else "completed_with_invalid_or_unavailable_responses" if len(calls) == len(TASKS) else "in_progress"
    manifest["completed_call_count"] = len(calls)
    manifest["call_records"] = calls
    manifest["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
    write_json(MG / "wave6_family_triage_manifest.json", manifest)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("prepare", "triage", "all"), default="all")
    parser.add_argument("--task", action="append")
    args = parser.parse_args()
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    if args.phase in {"prepare", "all"}:
        manifest = prepare()
        print(json.dumps({"prepared_task_count": manifest["task_count"], "tasks": sorted(manifest["tasks"]), "budget_sha256": manifest["study_budget_sha256"]}, ensure_ascii=True, indent=2))
    if args.phase in {"triage", "all"}:
        manifest = run_triage(set(args.task) if args.task else None)
        print(json.dumps({"triage_status": manifest["triage_status"], "completed_call_count": manifest.get("completed_call_count")}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
