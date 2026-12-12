from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127/mg_50"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_mg50_generation_wave5 as wave5  # noqa: E402
wave4 = wave5.wave4

wave4.wave3.TRIAGE_ROOT = OUT / "triage_wave6"
wave4.wave3.GENERATION_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave6_generation_budget.json"
wave4.wave3.STUDY_BUDGET = ROOT / "config/mg50_equal_test_count/mg50_wave6_study_budget.json"
wave4.wave3.PROMPT_TEMPLATE = ROOT / "prompts/mg50_equal_test_count/mg50_mutation_guided_gap_wave6.md"
wave4.wave3.RUN_ROOT = OUT / "generation_calls_v7"
wave4.wave3.SLOT = "06"
base = wave4.base


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def prior_candidates(task: str) -> list[dict[str, str]]:
    stages = [
        (OUT / "generation_calls_v2" / task / "01", OUT / "revalidation_exact_diff_v2" / task / "01", "wave 1"),
        (OUT / "generation_calls_v3" / task / "02", OUT / "revalidation_exact_diff_wave2" / task / "02", "wave 2"),
        (OUT / "generation_calls_v4" / task / "03", ROOT / "artifacts/results/mg50w3v" / task / "03", "wave 3"),
        (OUT / "generation_calls_v5" / task / "04", ROOT / "artifacts/results/mg50w4v" / task / "04", "wave 4"),
        (OUT / "generation_calls_v6" / task / "05", ROOT / "artifacts/results/mg50w5v" / task / "05", "wave 5"),
    ]
    result = []
    for generation_dir, validation_dir, label in stages:
        response = generation_dir / "candidate_response.json"
        if not response.is_file():
            continue
        status_by_path = {}
        validation = validation_dir / "validation.jsonl"
        if validation.is_file():
            for line in validation.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    item = json.loads(line)
                    status_by_path[item.get("candidate_path", "")] = item
        for candidate in read_json(response).get("tests", []):
            row = status_by_path.get(candidate.get("relative_path", ""), {})
            result.append({
                "source": label,
                "path": candidate.get("relative_path", ""),
                "status": row.get("status", "not_retained"),
                "review": row.get("correctness_review", {}).get("verdict", ""),
                "reason": row.get("rejection_reason", ""),
                "basis": candidate.get("specification_basis", ""),
                "targets": ", ".join(candidate.get("target_mutant_ids", [])),
                "content": candidate.get("content", ""),
            })
    return result


def opportunity_brief(task: str, package_root: Path) -> str:
    base.WAVE2 = True
    text = base.opportunity_brief(task, package_root)
    text += "\n## Full contents of prior C1 candidate tests (avoid repeating behaviors)\n"
    for row in prior_candidates(task):
        text += (
            f"\n### {row['source']}: {row['path']} [{row['status']}; review={row['review']}]\n"
            f"Prior C1 disposition: {row['reason']}\nSpecification basis: {row['basis']}\n"
            f"Prior target IDs (hint only): {row['targets']}\n```python\n{row['content']}\n```\n"
        )
    text += "\n## Current MG-39 retained C1 test code\n"
    for path in sorted((OUT / "frozen_suite" / task / "C1/generated_tests").glob("*.py")):
        text += f"\n### {path.name}\n```python\n{path.read_text(encoding='utf-8')}\n```\n"
    text += "\nPrior results are C1-only and appear only to avoid duplicates. The C1 specification is the sole behavior oracle; use no later checkpoint or regression outcome.\n"
    return text


wave4.prior_candidates = prior_candidates
wave4.opportunity_brief = opportunity_brief


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--task", action="append")
    args = parser.parse_args()
    base.WAVE2 = True
    base.TRIAGE_ROOT = wave4.wave3.TRIAGE_ROOT
    base.GENERATION_BUDGET = wave4.wave3.GENERATION_BUDGET
    base.STUDY_BUDGET = wave4.wave3.STUDY_BUDGET
    base.PROMPT_TEMPLATE = wave4.wave3.PROMPT_TEMPLATE
    base.ACTIVE_STUDY_SHA = base.sha256_file(wave4.wave3.STUDY_BUDGET)
    candidate_tasks = sorted(path.name for path in wave4.wave3.TRIAGE_ROOT.iterdir() if (path / "mutant_triage.json").is_file())
    eligible, skipped = [], []
    for task in candidate_tasks:
        try:
            count = base.task_inputs(task)[3]
            if count:
                eligible.append(task)
            else:
                skipped.append({"task_id": task, "reason": "No eligible fresh C1 hints after wave-6 triage."})
        except Exception as error:
            skipped.append({"task_id": task, "reason": f"{type(error).__name__}: {error}"})
    if args.task:
        unknown = sorted(set(args.task) - set(eligible))
        if unknown:
            raise SystemExit(f"requested tasks are not generation-eligible: {unknown}")
        eligible = [task for task in eligible if task in set(args.task)]
    if args.preflight_only:
        print(json.dumps({"eligible_tasks": eligible, "hint_counts": {task: base.task_inputs(task)[3] for task in eligible}, "skipped": skipped}, ensure_ascii=True, indent=2))
        return 0

    records = []
    for index, task in enumerate(eligible, 1):
        print(f"[wave 6 generation {index}/{len(eligible)}] {task}", flush=True)
        record = wave4.wave3.run_task(task)
        record["wave"] = 6
        wave4.wave3.write_json(wave4.wave3.RUN_ROOT / task / wave4.wave3.SLOT / "batch_invocation.json", record)
        records.append(record)
        print(json.dumps({"task_id": task, "status": record.get("status"), "candidates": record.get("candidate_files_emitted"), "tokens_in": record.get("input_tokens"), "tokens_out": record.get("output_tokens")}, ensure_ascii=True), flush=True)
    summary = {
        "format": "rq1-equal-test-count-mg-generation-summary/v1",
        "wave": 6,
        "scope": "Focused C1-only MG top-up using fresh survivor-family hints for tasks with wave-4 or wave-5 C1-retained tests; one call/task, up to eight candidates.",
        "study_budget_path": str(wave4.wave3.STUDY_BUDGET.relative_to(ROOT).as_posix()),
        "study_budget_sha256": base.sha256_file(wave4.wave3.STUDY_BUDGET),
        "generation_budget_path": str(wave4.wave3.GENERATION_BUDGET.relative_to(ROOT).as_posix()),
        "prompt_template_sha256": base.sha256_file(wave4.wave3.PROMPT_TEMPLATE),
        "eligible_task_count": len(eligible),
        "skipped": skipped,
        "records": records,
        "model_calls": sum(int(row.get("model_calls", 0)) for row in records),
        "candidate_files_emitted": sum(int(row.get("candidate_files_emitted", 0)) for row in records),
        "input_tokens": sum(int(row.get("input_tokens") or 0) for row in records),
        "output_tokens": sum(int(row.get("output_tokens") or 0) for row in records),
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    wave4.wave3.write_json(OUT / "generation_summary_wave6.json", summary)
    print(json.dumps({key: summary[key] for key in ("eligible_task_count", "model_calls", "candidate_files_emitted", "input_tokens", "output_tokens")}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
