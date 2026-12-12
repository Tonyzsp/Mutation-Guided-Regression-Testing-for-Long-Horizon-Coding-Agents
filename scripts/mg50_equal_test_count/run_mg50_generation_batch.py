from __future__ import annotations

import hashlib
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127/mg_50"
PACKAGE_ROOT = ROOT / "data/checkpoints/checkpoint_packages_rq1_full_36x1"
TRIAGE_ROOT = ROOT / "artifacts/results/rq1_recovery_v2/mutant_triage"
RECOVERY_ROOT = ROOT / "artifacts/results/rq1_recovery_v2"
V1_ROOT = ROOT / "artifacts/results/rq1_full_36x1"
GENERATOR = ROOT / "scripts/run_mutation_guided_generation.py"
GENERATION_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_expansion_generation_budget.json"
STUDY_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_expansion_study_budget.json"
PROMPT_TEMPLATE = ROOT / "prompts/mutation_guided_gap_v4.md"
MAX_CANDIDATES = 4
ACTIVE_STUDY_SHA = "2c5f8ee41d372c6459c2a30145af3be79533938b048e198ab2e74e604ca51c37"
WAVE2 = False

sys.path.insert(0, str(ROOT / "scripts"))
from validate_and_freeze_tests import filesystem_path  # noqa: E402


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(filesystem_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path: Path) -> Any:
    with open(filesystem_path(path), "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(filesystem_path(path), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(value)


def find_mutant_records(task: str, expected_sha: str) -> Path:
    # Prefer the path already consumed by a recovery-v2 generation slot.
    for manifest_path in sorted((RECOVERY_ROOT / task / "C1/mutation_guided").glob("**/input_manifest.json")):
        manifest = read_json(manifest_path)
        path = Path(manifest.get("mutation_record_set_path", ""))
        if manifest.get("mutation_record_set_sha256") == expected_sha and os.path.isfile(filesystem_path(path)) and sha256_file(path) == expected_sha:
            return path.resolve(strict=True)
    # Tasks whose prior generation had no invocation still have a family sidecar.
    for path in (V1_ROOT / task / "C1").glob("*/mutant_records.jsonl"):
        if sha256_file(path) == expected_sha:
            summary_path = path.with_name("mutation_summary.json")
            summary = read_json(summary_path)
            if summary.get("complete") is True and summary.get("records_path") == path.name:
                return path.resolve(strict=True)
    raise FileNotFoundError(f"{task}: no complete C1 mutant record set matches recovery triage hash {expected_sha}")


def existing_c1_mg_tests(task: str) -> list[dict[str, str]]:
    manifest = read_json(OUT / task / "C1/suite_manifest.json")
    rows = [
        {
            "test_file": Path(row["frozen_path"]).name,
            "target_mutant_ids": ", ".join(row.get("target_mutant_ids", [])),
            "status": "retained_seed",
            "specification_basis": row.get("specification_basis", ""),
        }
        for row in manifest.get("selected_tests", [])
    ]
    if WAVE2:
        response_path = OUT / "generation_calls_v2" / task / "01/candidate_response.json"
        validation_path = OUT / "revalidation_exact_diff_v2" / task / "01/validation.jsonl"
        status_by_path: dict[str, dict[str, Any]] = {}
        if validation_path.is_file():
            for line in validation_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    item = json.loads(line)
                    status_by_path[item.get("candidate_path", "")] = item
        if response_path.is_file():
            for candidate in read_json(response_path).get("tests", []):
                prior = status_by_path.get(candidate.get("relative_path", ""), {})
                rows.append({
                    "test_file": Path(candidate["relative_path"]).name,
                    "target_mutant_ids": ", ".join(candidate.get("target_mutant_ids", [])),
                    "status": prior.get("status", "prior_candidate_not_retained"),
                    "specification_basis": candidate.get("specification_basis", ""),
                    "rejection_reason": prior.get("rejection_reason") or "",
                })
    return rows


def opportunity_brief(task: str, package_root: Path) -> str:
    package = read_json(package_root / "package.json")
    with open(filesystem_path(package_root / package["specification_path"]), "r", encoding="utf-8") as handle:
        spec = handle.read()
    headings = [line.strip() for line in spec.splitlines() if line.lstrip().startswith("#")]
    existing = existing_c1_mg_tests(task)
    base = package_root / package["base_tests_path"]
    base_files = sorted(name for name in os.listdir(filesystem_path(base)) if name.endswith(".py"))
    lines = [
        "# C1-only MG-50 expansion guidance",
        "",
        "Use only the C1 specification, source, legal base tests, and eligible C1 survivor hints already included in this prompt.",
        "Do not use any later checkpoint, future test, hidden test, or regression outcome.",
        "Each emitted file must contain one pytest test with a deterministic public-behavior oracle directly supported by the C1 specification.",
        "Avoid duplicating the already retained MG behaviors below. Prefer a different specification requirement and/or survivor family when the supplied evidence supports it.",
        "Return no candidate for a hint if only an internal implementation detail or unsupported expected value would distinguish it.",
        "",
        "## C1 specification headings",
        *(f"- {heading}" for heading in headings[:80]),
        "",
        "## Legal C1 base-test files (also provided in full in the generation context)",
        *(f"- {name}" for name in base_files),
        "",
        "## Existing seed tests and prior C1 MG candidate outcomes",
    ]
    if existing:
        lines.extend(
            f"- {row['test_file']} [{row.get('status', 'retained_seed')}] (targets: {row['target_mutant_ids']}; C1 basis: {row.get('specification_basis', '')}; prior rejection: {row.get('rejection_reason', '')})"
            for row in existing
        )
    else:
        lines.append("- None")
    lines.append("")
    lines.append("Do not repeat any listed behavior, whether its prior test was retained or rejected. Prior validation outcomes exist only to avoid duplication, not as a behavior oracle. Use the C1 specification to identify non-duplicative required behavior not checked by the complete legal base suite or retained seed tests. Tie each new candidate to supplied eligible target mutant IDs that its input can actually expose.")
    return "\n".join(lines) + "\n"


def task_inputs(task: str) -> tuple[Path, Path, Path, int]:
    package_root = (PACKAGE_ROOT / task / "C1").resolve(strict=True)
    triage_path = (TRIAGE_ROOT / task / "mutant_triage.json").resolve(strict=True)
    triage = read_json(triage_path)
    if triage.get("study_budget_sha256") != ACTIVE_STUDY_SHA:
        raise ValueError(f"{task}: triage is not linked to the active locked study budget")
    family = triage.get("family_selection", {})
    record_sha = triage.get("mutation_record_set_sha256")
    if not record_sha:
        record_sha = family.get("mutation_record_set_sha256")
    record_path = find_mutant_records(task, record_sha)
    if sha256_file(record_path) != record_sha:
        raise ValueError(f"{task}: mutant record set hash does not match triage")
    eligible_count = sum(item.get("status") == "eligible" and item.get("selected_for_generation", True) for item in triage.get("decisions", []))
    return package_root, record_path, triage_path, eligible_count


def run_task(task: str) -> dict[str, Any]:
    package_root, records_path, triage_path, eligible_count = task_inputs(task)
    call_root = OUT / "generation_calls" / task / "call_01"
    # Keep the CLI output path short enough for Windows MAX_PATH. Codex writes
    # per-attempt files directly and does not use the extended-length helper.
    output = OUT / "generation_calls_v2" / task / "01"
    prior_preflight = call_root / "batch_invocation.json"
    if prior_preflight.is_file():
        prior = read_json(prior_preflight)
        if int(prior.get("model_calls", 0)) == 0:
            prior["status"] = "preflight_failed_no_model_call"
            prior["resolved_by"] = "model_invocation_after_preflight_fix"
            write_json(prior_preflight, prior)
    output.mkdir(parents=True, exist_ok=True)
    brief = output / "opportunity_brief.md"
    write_text(brief, opportunity_brief(task, package_root))
    start = datetime.now(timezone.utc).isoformat()
    command = [
        sys.executable, str(GENERATOR),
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
    actual = run.get("actual_usage", {}) if run else {}
    candidate_count = int(run.get("candidate_count", 0)) if run else 0
    calls = int(actual.get("calls", run.get("cli_attempts", 0))) if run else 0
    record = {
        "format": "rq1-equal-test-count-mg-generation-call/v1",
        "task_id": task,
        "checkpoint_id": "C1",
        "status": (
            "response_captured" if run and run.get("codex_exit_code") == 0
            else "model_attempt_failed" if calls > 0
            else "preflight_failed_no_model_call"
        ),
        "eligible_hint_count": eligible_count,
        "model_calls": calls,
        "cli_attempts": int(run.get("cli_attempts", calls)) if run else 0,
        "candidate_files_emitted": candidate_count,
        "input_tokens": actual.get("input_tokens"),
        "output_tokens": actual.get("output_tokens"),
        "generation_budget_id": read_json(GENERATION_BUDGET)["budget_id"],
        "study_budget_sha256": ACTIVE_STUDY_SHA,
        "mutant_records_path": str(records_path.relative_to(ROOT).as_posix()),
        "mutant_records_sha256": sha256_file(records_path),
        "mutant_triage_path": str(triage_path.relative_to(ROOT).as_posix()),
        "mutant_triage_sha256": sha256_file(triage_path),
        "package_json_sha256": sha256_file(package_root / "package.json"),
        "opportunity_brief_sha256": sha256_file(brief),
        "run_record_path": "generation_run.json" if run else None,
        "generation_output_dir": str(output.relative_to(ROOT).as_posix()),
        "preflight_record_path": str((call_root / "batch_invocation.json").relative_to(ROOT).as_posix()),
        "generation_attempts_path": "generation_attempts.jsonl" if (output / "generation_attempts.jsonl").is_file() else None,
        "stdout_path": "batch_invocation.stdout.log",
        "stderr_path": "batch_invocation.stderr.log",
        "exit_code": result.returncode,
        "started_at_utc": start,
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
    parser.add_argument("--task", action="append", help="Limit the batch to these task IDs; may be repeated")
    args = parser.parse_args()
    tasks = sorted(path.name for path in TRIAGE_ROOT.iterdir() if path.is_dir() and (path / "mutant_triage.json").is_file())
    selected = []
    skipped = []
    for task in tasks:
        try:
            *_, eligible = task_inputs(task)
        except Exception as error:
            skipped.append({"task_id": task, "reason": f"{type(error).__name__}: {error}"})
            continue
        if eligible:
            selected.append(task)
        else:
            skipped.append({"task_id": task, "reason": "No eligible C1 survivor hints; no generation call by protocol."})
    if args.task:
        unknown = sorted(set(args.task) - set(selected))
        if unknown:
            raise SystemExit(f"requested tasks are not eligible for generation: {unknown}")
        selected = [task for task in selected if task in set(args.task)]
    if args.preflight_only:
        print(json.dumps({"eligible_tasks": selected, "eligible_task_count": len(selected), "skipped": skipped}, indent=2, ensure_ascii=True))
        return 0
    records = []
    for index, task in enumerate(selected, 1):
        print(f"[{index}/{len(selected)}] {task}", flush=True)
        try:
            existing_call = OUT / "generation_calls_v2" / task / "01" / "batch_invocation.json"
            if existing_call.is_file():
                record = read_json(existing_call)
                if record.get("status") != "preflight_failed_no_model_call" or int(record.get("model_calls", 0)) > 0:
                    records.append(record)
                    print(json.dumps({"task_id": task, "status": record.get("status"), "calls": record.get("model_calls"), "candidates": record.get("candidate_files_emitted"), "resumed": True}, ensure_ascii=True), flush=True)
                    continue
                # A failed local preflight did not consume the one generation
                # call. Keep its attempt log and allow the next launch to use
                # the next attempt index in this isolated output directory.
                print(json.dumps({"task_id": task, "status": "retrying_preflight_only_failure", "calls": 0}, ensure_ascii=True), flush=True)
            if not existing_call.is_file() and task == "cfgpipe":
                prior_attempts = OUT / "generation_calls" / task / "call_01" / "model_invocation_after_preflight_fix" / "generation_attempts.jsonl"
                attempt_rows = [json.loads(line) for line in prior_attempts.read_text(encoding="utf-8").splitlines() if line.strip()] if prior_attempts.is_file() else []
                if any(row.get("status") == "started" for row in attempt_rows):
                    record = {
                        "format": "rq1-equal-test-count-mg-generation-call/v1",
                        "task_id": task,
                        "checkpoint_id": "C1",
                        "status": "possible_model_call_response_lost_budget_consumed_no_retry",
                        "model_calls": 1,
                        "candidate_files_emitted": 0,
                        "input_tokens": None,
                        "output_tokens": None,
                        "note": "CLI process was launched, but the Windows-long-path error prevented persistence of its event stream and response. Conservatively consume the one-call slot; do not retry.",
                        "prior_attempt_path": str(prior_attempts.relative_to(ROOT).as_posix()),
                    }
                    write_json(OUT / "generation_calls_v2" / task / "01" / "batch_invocation.json", record)
                    records.append(record)
                    print(json.dumps({"task_id": task, "status": record["status"], "calls": 1, "resumed": True}, ensure_ascii=True), flush=True)
                    continue
                records.append(run_task(task))
            else:
                records.append(run_task(task))
        except Exception as error:
            row = {"task_id": task, "status": "preflight_error_no_call", "model_calls": 0, "error": f"{type(error).__name__}: {error}"}
            write_json(OUT / "generation_calls_v2" / task / "01" / "batch_invocation.json", row)
            records.append(row)
            print(json.dumps(row, ensure_ascii=True), flush=True)
    summary = {
        "format": "rq1-equal-test-count-mg-generation-summary/v1",
        "scope": "C1-only MG-50 expansion; no later-checkpoint inputs",
        "eligible_task_count": len(selected),
        "task_count_with_record": len(records),
        "calls_attempted": sum(int(row.get("model_calls", 0)) for row in records),
        "candidate_files_emitted": sum(int(row.get("candidate_files_emitted", 0)) for row in records),
        "input_tokens": sum(int(row.get("input_tokens") or 0) for row in records),
        "output_tokens": sum(int(row.get("output_tokens") or 0) for row in records),
        "skipped_or_preflight_error_tasks": skipped,
        "records": records,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(OUT / "generation_summary.json", summary)
    print(json.dumps({key: summary[key] for key in ("eligible_task_count", "calls_attempted", "candidate_files_emitted", "input_tokens", "output_tokens")}, indent=2))
    return 0 if len(records) == len(selected) else 1


if __name__ == "__main__":
    raise SystemExit(main())
