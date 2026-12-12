from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127"
MG = BASE / "mg_50"
TASKS = ["circuit_eval", "database_migration", "dynamic_buffer", "migrate_configs", "mvvault"]
MANIFEST = MG / "wave5_family_triage_manifest.json"


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


data = json.loads(MANIFEST.read_text(encoding="utf-8"))
for task in TASKS:
    source = ROOT / "artifacts/results/rq1_recovery_v2/mutant_triage" / task / "mutant_triage.json"
    row = data["tasks"][task]
    row["source_triage_path"] = source.relative_to(ROOT).as_posix()
    row["source_triage_sha256"] = sha(source)
    row["source_mutant_records_sha256"] = json.loads(source.read_text(encoding="utf-8"))["mutation_record_set_sha256"]
data["manifest_repaired_at_utc"] = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
data["manifest_repair_note"] = "Added original triage provenance paths required by wave-5 triage finalization; no model call or response was altered."
MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
print(json.dumps({"manifest": MANIFEST.relative_to(ROOT).as_posix(), "tasks": TASKS, "call_already_captured": (MG / "triage_wave5/circuit_eval/triage_call.json").is_file(), "response_sha256": sha(MG / "triage_wave5/circuit_eval/triage_response.json")}, ensure_ascii=True, indent=2))
