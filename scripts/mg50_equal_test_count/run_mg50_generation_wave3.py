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
TRIAGE_ROOT = OUT / "triage_wave3"
GENERATION_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave3_generation_budget.json"
STUDY_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave3_study_budget.json"
PROMPT_TEMPLATE = ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_v6.md"
RUN_ROOT = OUT / "generation_calls_v4"
SLOT = "03"
EXCLUDED_TASKS = {"cfgpipe": "Previously attempted call had uncaptured response; do not retry."}


def read_json(path: Path) -> Any:
    return base.read_json(path)


def write_json(path: Path, value: Any) -> None:
    base.write_json(path, value)


def write_text(path: Path, value: str) -> None:
    base.write_text(path, value)


def prior_candidates(task: str) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    stages = [
        (OUT / "generation_calls_v2" / task / "01", OUT / "revalidation_exact_diff_v2" / task / "01", "wave 1"),
        (OUT / "generation_calls_v3" / task / "02", OUT / "revalidation_exact_diff_wave2" / task / "02", "wave 2"),
    ]
    for generation_dir, validation_dir, label in stages:
        response = generation_dir / "candidate_response.json"
        if not response.is_file():
            continue
        status_by_path: dict[str, dict[str, Any]] = {}
        validation = validation_dir / "validation.jsonl"
        if validation.is_file():
            for line in validation.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    status_by_path[row.get("candidate_path", "")] = row
        for candidate in read_json(response).get("tests", []):
            relative = candidate.get("relative_path", "")
            prior = status_by_path.get(relative, {})
            review = prior.get("correctness_review", {})
            result.append({
                "source": label,
                "path": relative,
                "status": prior.get("status", "candidate_not_retained_or_not_validated"),
                "specification_basis": candidate.get("specification_basis", ""),
                "target_mutant_ids": ", ".join(candidate.get("target_mutant_ids", [])),
                "review_verdict": review.get("verdict", ""),
                "content": candidate.get("content", ""),
            })
    return result


def opportunity_brief(task: str, package_root: Path) -> str:
    # Preserve the audited wave-1 brief, then append wave-2 candidates and the
    # contents of every test currently retained in the MG-39 composite suite.
    base.WAVE2 = True
    text = base.opportunity_brief(task, package_root)
    wave2 = [row for row in prior_candidates(task) if row["source"] == "wave 2"]
    if wave2:
        text += "\n## Prior wave-2 C1 candidates (for duplication avoidance only)\n"
        for row in wave2:
            text += (
                f"\n### {row['path']} [{row['status']}; correctness={row['review_verdict']}]\n"
                f"C1 specification basis: {row['specification_basis']}\n"
                f"Prior target hint IDs (not correctness oracles): {row['target_mutant_ids']}\n"
                f"```python\n{row['content']}\n```\n"
            )
    text += "\n## Complete current MG-39 retained C1 test code (avoid duplicating any behavior)\n"
    suite_dir = OUT / "frozen_suite" / task / "C1" / "generated_tests"
    files = sorted(suite_dir.glob("*.py"))
    if files:
        for path in files:
            text += f"\n### {path.name}\n```python\n{path.read_text(encoding='utf-8')}\n```\n"
    else:
        text += "\nNo MG-generated test is currently retained for this task.\n"
    text += (
        "\nPrior candidate contents and validation statuses are included only to prevent duplicates. "
        "Use the current C1 specification as the only behavior oracle; do not use any later-checkpoint information.\n"
    )
    return text


def run_task(task: str) -> dict[str, Any]:
    package_root, records_path, triage_path, eligible_count = base.task_inputs(task)
    output = RUN_ROOT / task / SLOT
    preflight_retry = False
    if output.exists() and any(output.iterdir()):
        attempts_path = output / "generation_attempts.jsonl"
        attempts = [json.loads(line) for line in attempts_path.read_text(encoding="utf-8").splitlines() if line.strip()] if attempts_path.is_file() else []
        prior_invocation = output / "batch_invocation.json"
        prior_run = output / "generation_run.json"
        preflight_retry = bool(
            attempts
            and not prior_run.is_file()
            and not (output / "candidate_response.json").is_file()
            and all(row.get("model_request_sent") is False and row.get("budget_call_counted") is False for row in attempts)
        )
        if not preflight_retry:
            if prior_invocation.is_file():
                return read_json(prior_invocation)
            return {
                "format": "rq1-equal-test-count-mg-generation-call/v1",
                "wave": 3,
                "task_id": task,
                "status": "existing_output_no_retry",
                "model_calls": 0,
                "eligible_hint_count": eligible_count,
                "generation_output_dir": str(output.relative_to(ROOT).as_posix()),
            }
        if prior_invocation.is_file() and not (output / "batch_invocation_preflight_only.json").exists():
            prior_invocation.replace(output / "batch_invocation_preflight_only.json")
    output.mkdir(parents=True, exist_ok=True)
    brief = output / "opportunity_brief.md"
    write_text(brief, opportunity_brief(task, package_root))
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
    try:
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=960)
        stdout, stderr, exit_code = result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
        stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
        exit_code = None
    write_text(output / "batch_invocation.stdout.log", stdout)
    write_text(output / "batch_invocation.stderr.log", stderr)
    run_path = output / "generation_run.json"
    run = read_json(run_path) if run_path.is_file() else None
    actual = (run or {}).get("actual_usage", {})
    calls = int(actual.get("calls", 0))
    candidate_count = int((run or {}).get("candidate_count", 0))
    attempts_path = output / "generation_attempts.jsonl"
    record = {
        "format": "rq1-equal-test-count-mg-generation-call/v1",
        "wave": 3,
        "task_id": task,
        "checkpoint_id": "C1",
        "status": "response_captured" if run and run.get("codex_exit_code") == 0 else "model_attempt_failed" if calls else "preflight_failed_or_response_uncaptured",
        "preflight_only_recovery": preflight_retry,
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
        "exit_code": exit_code,
        "started_at_utc": started,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "stdout_tail": stdout[-1200:],
        "stderr_tail": stderr[-1200:],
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

    task_rows = read_json(OUT / "wave3_triage_copy_manifest.json")["tasks"]
    selected = [row["task_id"] for row in task_rows if row["eligible_fresh_hint_count"] and not row["generation_excluded"]]
    if args.task:
        unknown = sorted(set(args.task) - set(selected))
        if unknown:
            raise SystemExit(f"requested tasks are not eligible for wave-3 generation: {unknown}")
        selected = [task for task in selected if task in set(args.task)]
    checked, skipped = [], []
    for task in selected:
        try:
            _, _, _, eligible = base.task_inputs(task)
            if eligible:
                checked.append(task)
            else:
                skipped.append({"task_id": task, "reason": "No eligible fresh C1 survivor hints."})
        except Exception as error:
            skipped.append({"task_id": task, "reason": f"{type(error).__name__}: {error}"})
    if args.preflight_only:
        print(json.dumps({"eligible_tasks": checked, "eligible_task_count": len(checked), "skipped": skipped}, indent=2, ensure_ascii=True))
        return 0 if checked else 1

    records = []
    for index, task in enumerate(checked, 1):
        print(f"[wave 3 {index}/{len(checked)}] {task}", flush=True)
        try:
            records.append(run_task(task))
        except Exception as error:
            output = RUN_ROOT / task / SLOT
            output.mkdir(parents=True, exist_ok=True)
            record = {"wave": 3, "task_id": task, "status": "preflight_error_no_confirmed_model_call", "model_calls": 0, "error": f"{type(error).__name__}: {error}"}
            write_json(output / "batch_invocation.json", record)
            records.append(record)
            print(json.dumps(record, ensure_ascii=True), flush=True)
    summary = {
        "format": "rq1-equal-test-count-mg-generation-summary/v1",
        "wave": 3,
        "scope": "C1-only MG-50 expansion; at most one generation call and four candidate files per eligible task; no retries after a request may have been sent.",
        "study_budget_path": str(STUDY_BUDGET.relative_to(ROOT).as_posix()),
        "study_budget_sha256": base.sha256_file(STUDY_BUDGET),
        "generation_budget_path": str(GENERATION_BUDGET.relative_to(ROOT).as_posix()),
        "prompt_template_sha256": base.sha256_file(PROMPT_TEMPLATE),
        "eligible_task_count": len(checked),
        "skipped": skipped,
        "records": records,
        "model_calls": sum(int(row.get("model_calls", 0)) for row in records),
        "candidate_files_emitted": sum(int(row.get("candidate_files_emitted", 0)) for row in records),
        "input_tokens": sum(int(row.get("input_tokens") or 0) for row in records),
        "output_tokens": sum(int(row.get("output_tokens") or 0) for row in records),
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(OUT / "generation_summary_wave3.json", summary)
    print(json.dumps({key: summary[key] for key in ("eligible_task_count", "model_calls", "candidate_files_emitted", "input_tokens", "output_tokens")}, ensure_ascii=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
