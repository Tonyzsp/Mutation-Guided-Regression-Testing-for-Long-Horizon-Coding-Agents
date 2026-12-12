from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_mg50_generation_batch as base  # noqa: E402

OUT = base.OUT
TRIAGE_ROOT = OUT / "triage_wave2"
GENERATION_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave2_generation_budget.json"
STUDY_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave2_study_budget.json"
PROMPT_TEMPLATE = ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_v5.md"
RUN_ROOT = OUT / "generation_calls_v3"
SLOT = "02"
EXCLUDED_TASKS = {
    "cfgpipe": "Wave 1 CLI process was launched but its response could not be captured; do not retry an uncertain attempt.",
}


def read_json(path: Path) -> Any:
    return base.read_json(path)


def write_json(path: Path, value: Any) -> None:
    base.write_json(path, value)


def write_text(path: Path, value: str) -> None:
    base.write_text(path, value)


def run_task(task: str) -> dict[str, Any]:
    package_root, records_path, triage_path, eligible_count = base.task_inputs(task)
    output = RUN_ROOT / task / SLOT
    output.mkdir(parents=True, exist_ok=True)
    brief = output / "opportunity_brief.md"
    write_text(brief, base.opportunity_brief(task, package_root))
    started = datetime.now(timezone.utc).isoformat()
    command = [
        sys.executable, str(base.GENERATOR),
        "--package", str(package_root),
        "--mutant-records", str(records_path),
        "--mutant-triage", str(triage_path),
        "--output-dir", str(output),
        "--budget-config", str(GENERATION_BUDGET),
        "--study-budget-config", str(STUDY_BUDGET),
        "--prompt-template", str(PROMPT_TEMPLATE),
        "--opportunity-brief", str(brief),
        "--timeout-seconds", "900",
    ]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    write_text(output / "batch_invocation.stdout.log", result.stdout)
    write_text(output / "batch_invocation.stderr.log", result.stderr)
    run_path = output / "generation_run.json"
    run = read_json(run_path) if run_path.is_file() else None
    actual = (run or {}).get("actual_usage", {})
    calls = int(actual.get("calls", 0))
    candidate_count = int((run or {}).get("candidate_count", 0))
    attempts_path = output / "generation_attempts.jsonl"
    record = {
        "format": "rq1-equal-test-count-mg-generation-call/v1",
        "wave": 2,
        "task_id": task,
        "checkpoint_id": "C1",
        "status": "response_captured" if run and run.get("codex_exit_code") == 0 else "model_attempt_failed" if calls else "preflight_failed_no_model_call",
        "eligible_hint_count": eligible_count,
        "model_calls": calls,
        "cli_attempts": int((run or {}).get("cli_attempts", 0)),
        "candidate_files_emitted": candidate_count,
        "input_tokens": actual.get("input_tokens"),
        "output_tokens": actual.get("output_tokens"),
        "generation_budget_id": read_json(GENERATION_BUDGET)["budget_id"],
        "study_budget_id": read_json(STUDY_BUDGET)["experiment_id"],
        "study_budget_sha256": base.sha256_file(STUDY_BUDGET),
        "mutant_records_path": str(records_path.relative_to(ROOT).as_posix()),
        "mutant_records_sha256": base.sha256_file(records_path),
        "mutant_triage_path": str(triage_path.relative_to(ROOT).as_posix()),
        "mutant_triage_sha256": base.sha256_file(triage_path),
        "package_json_sha256": base.sha256_file(package_root / "package.json"),
        "opportunity_brief_sha256": base.sha256_file(brief),
        "run_record_path": "generation_run.json" if run else None,
        "generation_output_dir": str(output.relative_to(ROOT).as_posix()),
        "generation_attempts_path": "generation_attempts.jsonl" if attempts_path.is_file() else None,
        "exit_code": result.returncode,
        "started_at_utc": started,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "stdout_tail": result.stdout[-1200:],
        "stderr_tail": result.stderr[-1200:],
    }
    write_json(output / "batch_invocation.json", record)
    print(json.dumps({"task_id": task, "status": record["status"], "calls": calls, "candidates": candidate_count, "tokens_in": record["input_tokens"], "tokens_out": record["output_tokens"], "eligible": eligible_count}, ensure_ascii=True), flush=True)
    return record


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--task", action="append", help="Limit to task IDs; may be repeated")
    args = parser.parse_args()
    base.WAVE2 = True
    base.TRIAGE_ROOT = TRIAGE_ROOT
    base.GENERATION_BUDGET = GENERATION_BUDGET
    base.STUDY_BUDGET = STUDY_BUDGET
    base.PROMPT_TEMPLATE = PROMPT_TEMPLATE
    base.ACTIVE_STUDY_SHA = base.sha256_file(STUDY_BUDGET)

    selected: list[str] = []
    skipped: list[dict[str, str]] = []
    for triage_dir in sorted(TRIAGE_ROOT.iterdir()):
        task = triage_dir.name
        if not (triage_dir / "mutant_triage.json").is_file():
            continue
        try:
            *_, eligible = base.task_inputs(task)
        except Exception as error:
            skipped.append({"task_id": task, "reason": f"{type(error).__name__}: {error}"})
            continue
        if task in EXCLUDED_TASKS:
            skipped.append({"task_id": task, "reason": EXCLUDED_TASKS[task]})
        elif eligible:
            selected.append(task)
        else:
            skipped.append({"task_id": task, "reason": "No eligible C1 survivor hints; no generation call by protocol."})
    if args.task:
        unknown = sorted(set(args.task) - set(selected))
        if unknown:
            raise SystemExit(f"requested tasks are not eligible for wave-2 generation: {unknown}")
        selected = [task for task in selected if task in set(args.task)]
    if args.preflight_only:
        print(json.dumps({"eligible_tasks": selected, "eligible_task_count": len(selected), "skipped": skipped}, indent=2, ensure_ascii=True))
        return 0

    records: list[dict[str, Any]] = []
    for index, task in enumerate(selected, 1):
        print(f"[{index}/{len(selected)}] {task}", flush=True)
        output = RUN_ROOT / task / SLOT
        existing_record = output / "batch_invocation.json"
        if existing_record.is_file():
            prior = read_json(existing_record)
            if prior.get("status") != "preflight_failed_no_model_call" or int(prior.get("model_calls", 0)) > 0:
                records.append(prior)
                print(json.dumps({"task_id": task, "status": prior.get("status"), "calls": prior.get("model_calls"), "candidates": prior.get("candidate_files_emitted"), "resumed": True}, ensure_ascii=True), flush=True)
                continue
            attempts = output / "generation_attempts.jsonl"
            rows = [json.loads(line) for line in attempts.read_text(encoding="utf-8").splitlines() if line.strip()] if attempts.is_file() else []
            if any(row.get("model_request_sent") is not False and row.get("budget_call_counted") is not False for row in rows):
                record = {**prior, "status": "possible_model_call_response_lost_budget_consumed_no_retry", "model_calls": 1, "note": "Attempt status is ambiguous; conservatively consume the wave-2 call slot and do not retry."}
                write_json(existing_record, record)
                records.append(record)
                continue
        try:
            records.append(run_task(task))
        except Exception as error:
            record = {"task_id": task, "wave": 2, "status": "preflight_error_no_model_call", "model_calls": 0, "error": f"{type(error).__name__}: {error}"}
            write_json(output / "batch_invocation.json", record)
            records.append(record)
            print(json.dumps(record, ensure_ascii=True), flush=True)

    summary = {
        "format": "rq1-equal-test-count-mg-generation-summary/v1",
        "wave": 2,
        "scope": "Supplemental C1-only MG-50 generation; cumulative cap two calls/eight candidate files per task across two waves; no later-checkpoint inputs.",
        "eligible_task_count": len(selected),
        "task_count_with_record": len(records),
        "calls_attempted": sum(int(row.get("model_calls", 0)) for row in records),
        "candidate_files_emitted": sum(int(row.get("candidate_files_emitted", 0)) for row in records),
        "input_tokens": sum(int(row.get("input_tokens") or 0) for row in records),
        "output_tokens": sum(int(row.get("output_tokens") or 0) for row in records),
        "skipped_tasks": skipped,
        "records": records,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(OUT / "generation_summary_wave2.json", summary)
    print(json.dumps({key: summary[key] for key in ("eligible_task_count", "calls_attempted", "candidate_files_emitted", "input_tokens", "output_tokens")}, indent=2))
    return 0 if len(records) == len(selected) else 1


if __name__ == "__main__":
    raise SystemExit(main())
