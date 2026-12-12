from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127/mg_50"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_mg50_generation_wave3 as wave3  # noqa: E402

base = wave3.base
wave3.TRIAGE_ROOT = OUT / "triage_wave4"
wave3.GENERATION_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave4_generation_budget.json"
wave3.STUDY_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave4_study_budget.json"
wave3.PROMPT_TEMPLATE = ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_v7.md"
wave3.RUN_ROOT = OUT / "generation_calls_v5"
wave3.SLOT = "04"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def prior_candidates(task: str) -> list[dict[str, str]]:
    stages = [
        (OUT / "generation_calls_v2" / task / "01", OUT / "revalidation_exact_diff_v2" / task / "01", "wave 1"),
        (OUT / "generation_calls_v3" / task / "02", OUT / "revalidation_exact_diff_wave2" / task / "02", "wave 2"),
        (OUT / "generation_calls_v4" / task / "03", ROOT / "artifacts/results/mg50w3v" / task / "03", "wave 3"),
    ]
    result = []
    for generation_dir, validation_dir, label in stages:
        response_path = generation_dir / "candidate_response.json"
        if not response_path.is_file():
            continue
        status_by_path = {}
        validation = validation_dir / "validation.jsonl"
        if validation.is_file():
            for line in validation.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    item = json.loads(line)
                    status_by_path[item.get("candidate_path", "")] = item
        for candidate in read_json(response_path).get("tests", []):
            row = status_by_path.get(candidate.get("relative_path", ""), {})
            review = row.get("correctness_review", {})
            result.append({
                "source": label,
                "path": candidate.get("relative_path", ""),
                "status": row.get("status", "not_retained"),
                "review": review.get("verdict", ""),
                "reason": row.get("rejection_reason", ""),
                "basis": candidate.get("specification_basis", ""),
                "targets": ", ".join(candidate.get("target_mutant_ids", [])),
                "content": candidate.get("content", ""),
            })
    return result


def opportunity_brief(task: str, package_root: Path) -> str:
    base.WAVE2 = True
    text = base.opportunity_brief(task, package_root)
    text += "\n## Full contents of all prior C1-only candidate tests (avoid repeating these behaviors)\n"
    rows = prior_candidates(task)
    if rows:
        for row in rows:
            text += (
                f"\n### {row['source']}: {row['path']} [{row['status']}; review={row['review']}]\n"
                f"Prior C1 disposition: {row['reason']}\n"
                f"Specification basis: {row['basis']}\n"
                f"Prior target IDs (hint only): {row['targets']}\n"
                f"```python\n{row['content']}\n```\n"
            )
    else:
        text += "\nNo prior candidate tests are archived for this task.\n"
    text += "\n## Current MG-39 retained C1 tests\n"
    retained = sorted((OUT / "frozen_suite" / task / "C1/generated_tests").glob("*.py"))
    for path in retained:
        text += f"\n### {path.name}\n```python\n{path.read_text(encoding='utf-8')}\n```\n"
    text += (
        "\nAll preceding content is from C1-only test generation and validation. Use it only to avoid duplicates; "
        "the C1 specification remains the sole behavior oracle. Do not use later checkpoints or regression outcomes.\n"
    )
    return text


wave3.prior_candidates = prior_candidates
wave3.opportunity_brief = opportunity_brief


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--task", action="append")
    args = parser.parse_args()
    base.WAVE2 = True
    base.TRIAGE_ROOT = wave3.TRIAGE_ROOT
    base.GENERATION_BUDGET = wave3.GENERATION_BUDGET
    base.STUDY_BUDGET = wave3.STUDY_BUDGET
    base.PROMPT_TEMPLATE = wave3.PROMPT_TEMPLATE
    base.ACTIVE_STUDY_SHA = base.sha256_file(wave3.STUDY_BUDGET)
    candidate_tasks = sorted(path.name for path in wave3.TRIAGE_ROOT.iterdir() if (path / "mutant_triage.json").is_file())
    selected, skipped = [], []
    for task in candidate_tasks:
        try:
            _, _, _, eligible = base.task_inputs(task)
            if eligible:
                selected.append(task)
            else:
                skipped.append({"task_id": task, "reason": "No eligible next-family C1 hints after triage."})
        except Exception as error:
            skipped.append({"task_id": task, "reason": f"{type(error).__name__}: {error}"})
    if args.task:
        unknown = sorted(set(args.task) - set(selected))
        if unknown:
            raise SystemExit(f"requested tasks are not generation-eligible: {unknown}")
        selected = [task for task in selected if task in set(args.task)]
    if args.preflight_only:
        print(json.dumps({"eligible_tasks": selected, "eligible_task_count": len(selected), "hint_counts": {task: base.task_inputs(task)[3] for task in selected}, "skipped": skipped}, indent=2, ensure_ascii=True))
        return 0

    records = []
    for index, task in enumerate(selected, 1):
        print(f"[wave 4 generation {index}/{len(selected)}] {task}", flush=True)
        try:
            record = wave3.run_task(task)
            record["wave"] = 4
            wave3.write_json(wave3.RUN_ROOT / task / wave3.SLOT / "batch_invocation.json", record)
        except Exception as error:
            record = {"wave": 4, "task_id": task, "status": "preflight_error_no_confirmed_model_call", "model_calls": 0, "error": f"{type(error).__name__}: {error}"}
            wave3.write_json(wave3.RUN_ROOT / task / wave3.SLOT / "batch_invocation.json", record)
        records.append(record)
        print(json.dumps({"task_id": task, "status": record.get("status"), "calls": record.get("model_calls"), "candidates": record.get("candidate_files_emitted"), "tokens_in": record.get("input_tokens"), "tokens_out": record.get("output_tokens"), "eligible": record.get("eligible_hint_count")}, ensure_ascii=True), flush=True)
    summary = {
        "format": "rq1-equal-test-count-mg-generation-summary/v1",
        "wave": 4,
        "scope": "C1-only MG generation from a new stratified sample of previously deferred survivor families; at most one call and eight candidate files per task.",
        "study_budget_path": str(wave3.STUDY_BUDGET.relative_to(ROOT).as_posix()),
        "study_budget_sha256": base.sha256_file(wave3.STUDY_BUDGET),
        "generation_budget_path": str(wave3.GENERATION_BUDGET.relative_to(ROOT).as_posix()),
        "prompt_template_sha256": base.sha256_file(wave3.PROMPT_TEMPLATE),
        "eligible_task_count": len(selected),
        "skipped": skipped,
        "records": records,
        "model_calls": sum(int(row.get("model_calls", 0)) for row in records),
        "candidate_files_emitted": sum(int(row.get("candidate_files_emitted", 0)) for row in records),
        "input_tokens": sum(int(row.get("input_tokens") or 0) for row in records),
        "output_tokens": sum(int(row.get("output_tokens") or 0) for row in records),
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    wave3.write_json(OUT / "generation_summary_wave4.json", summary)
    print(json.dumps({key: summary[key] for key in ("eligible_task_count", "model_calls", "candidate_files_emitted", "input_tokens", "output_tokens")}, ensure_ascii=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
