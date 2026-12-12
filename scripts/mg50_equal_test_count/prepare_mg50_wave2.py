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
SOURCE_GENERATION = ROOT / "config/mg50_equal_test_count/mg50_expansion_generation_budget.json"
SOURCE_TRIAGE = ROOT / "artifacts/results/rq1_recovery_v2/mutant_triage"
STUDY = BASE / "mg50_wave2_study_budget.json"
GENERATION = BASE / "mg50_wave2_generation_budget.json"
TRIAGE = MG / "triage_wave2"
PRIOR_STUDY_SHA = json.loads(SOURCE_STUDY.with_name(f"{SOURCE_STUDY.stem}.lock.json").read_text(encoding="utf-8"))["sha256"]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


study = json.loads(SOURCE_STUDY.read_text(encoding="utf-8"))
study["experiment_id"] = "rq1_equal_test_count_mg50_supplemental_wave2_20261127"
study["scope"] = (
    "Supplemental C1-only MG-50 generation wave 2. One new independent call per eligible task, with cumulative limits of at most two generation calls and eight candidate files per task across waves 1 and 2. No equal-generation-budget claim."
)
study["generation"]["max_calls_per_method_task"] = 1
study["generation"]["max_candidates_per_method_task"] = 4
study["generation"]["requested_output_tokens_per_call"] = 4096
study["generation"]["requested_output_tokens_per_method_task"] = 4096
study["candidate_review"]["calls_per_method_task_max"] = 2
study["candidate_review"]["max_total_calls"] = 72
study["candidate_review"]["retry_policy"] = "One blind review call per generation wave and task; do not repeat an attempted review. Malformed or failed review retains no candidates."
study["wave_policy"] = {
    "wave": 2,
    "prior_wave": "artifacts/results/rq1_equal_test_count_50_20261127/mg_50/generation_summary.json",
    "cumulative_generation_call_cap_per_task": 2,
    "cumulative_candidate_file_cap_per_task": 8,
    "cfgpipe_policy": "Exclude from wave 2 because the wave-1 CLI process was launched but its response could not be captured; do not retry an uncertain model attempt.",
    "only_c1_information": True,
    "later_checkpoint_information_used": False,
}
write_json(STUDY, study)
study_sha = digest(STUDY.read_bytes())
write_json(STUDY.with_name(f"{STUDY.stem}.lock.json"), {
    "format": "rq1-equal-test-count-study-budget-lock/v1",
    "experiment_id": study["experiment_id"],
    "budget_path": STUDY.relative_to(ROOT).as_posix(),
    "sha256": study_sha,
    "change_policy": "New wave-2 addendum; wave-1 locked budget and artifacts remain unchanged.",
})

generation = json.loads(SOURCE_GENERATION.read_text(encoding="utf-8"))
generation["budget_id"] = "rq1-mg50-c1-expansion-wave2-gpt6-luna-medium-1call-4096out-4candidates-20261127"
generation["scope"] = study["scope"]
generation["prompt_template_version"] = "c1_mg50_diversity_v2"
generation["budget"]["max_calls"] = 1
generation["budget"]["max_candidates"] = 4
generation["budget"]["per_call_output_tokens"] = 4096
generation["budget"]["max_output_tokens"] = 4096
generation["budget"]["attempt_policy"] = "One supplemental wave-2 call per task in a new isolated directory; cumulative cap is two generation calls/eight candidate files per task across the two waves. No retry after a model request."
write_json(GENERATION, generation)

TRIAGE.mkdir(parents=True, exist_ok=True)
rows = []
for source_dir in sorted(SOURCE_TRIAGE.iterdir()):
    source = source_dir / "mutant_triage.json"
    sidecar = source_dir / "family_selection.json"
    if not source.is_file() or not sidecar.is_file():
        continue
    triage = json.loads(source.read_text(encoding="utf-8"))
    source_sha = digest(source.read_bytes())
    prior_budget_sha = triage.get("study_budget_sha256")
    if prior_budget_sha != PRIOR_STUDY_SHA:
        raise ValueError(f"{source_dir.name}: source triage budget hash does not match wave-1 lock")
    triage["study_budget_sha256"] = study_sha
    triage["supplemental_wave"] = {
        "wave": 2,
        "source_triage_path": source.relative_to(ROOT).as_posix(),
        "source_triage_sha256": source_sha,
        "source_study_budget_sha256": prior_budget_sha,
        "wave2_study_budget_sha256": study_sha,
        "decisions_changed": False,
    }
    destination_dir = TRIAGE / source_dir.name
    write_json(destination_dir / "mutant_triage.json", triage)
    shutil.copy2(sidecar, destination_dir / "family_selection.json")
    rows.append({
        "task_id": source_dir.name,
        "source_triage_path": source.relative_to(ROOT).as_posix(),
        "source_triage_sha256": source_sha,
        "wave2_triage_path": (destination_dir / "mutant_triage.json").relative_to(ROOT).as_posix(),
        "wave2_triage_sha256": digest((destination_dir / "mutant_triage.json").read_bytes()),
        "eligible_count": sum(row.get("status") == "eligible" and row.get("selected_for_generation", True) for row in triage.get("decisions", [])),
    })
manifest = {
    "format": "rq1-equal-test-count-wave2-triage-copy-manifest/v1",
    "wave": 2,
    "created_at_utc": datetime.now(timezone.utc).isoformat(),
    "source_study_budget_sha256": json.loads(SOURCE_STUDY.with_name(f"{SOURCE_STUDY.stem}.lock.json").read_text(encoding="utf-8"))["sha256"],
    "wave2_study_budget_sha256": study_sha,
    "triage_decisions_changed": False,
    "task_count": len(rows),
    "tasks": rows,
}
write_json(MG / "wave2_triage_copy_manifest.json", manifest)
print(json.dumps({"study_budget_sha256": study_sha, "generation_budget_sha256": digest(GENERATION.read_bytes()), "triage_task_count": len(rows), "triage_copy_manifest": "mg_50/wave2_triage_copy_manifest.json"}, ensure_ascii=True))
