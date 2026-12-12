from __future__ import annotations

import csv
import hashlib
import json
import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from validate_checkpoint_package import sha256_tree as package_tree_hash
from validate_and_freeze_tests import filesystem_path, hash_tree as frozen_tree_hash

SOURCE = ROOT / "tmp/rq1_vanilla65_source_20261127"
OUT = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127/vanilla_50"
BASE_AUDIT = ROOT / "artifacts/results/rq1_full_36x1/c1_base_audit_current_sanitized_20261116/c1_base_suite_audit.json"
COHORT_AUDIT = SOURCE / "audits/c1_vanilla_cohort_audit_formal_v1_20261117.json"
SEED = 20261127
TARGET = 50


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def tree_hash(path: Path) -> str:
    return frozen_tree_hash(path)


def proportional_quotas(counts: dict[str, int], target: int, rng: random.Random) -> dict[str, int]:
    positive = {k: v for k, v in counts.items() if v > 0}
    if target < len(positive) or target > sum(positive.values()):
        raise ValueError("target cannot preserve every non-empty task stratum")
    quotas = {k: 1 for k in positive}
    remaining = target - len(positive)
    tie = {k: rng.random() for k in positive}
    while remaining:
        capacity = {k: counts[k] - quotas[k] for k in positive}
        available = sum(capacity.values())
        if available < remaining:
            raise ValueError("sampling capacity exhausted")
        exact = {k: remaining * capacity[k] / available for k in positive}
        floor_add = {k: min(capacity[k], int(exact[k])) for k in positive}
        allocated = sum(floor_add.values())
        for k, n in floor_add.items():
            quotas[k] += n
        remaining -= allocated
        if not remaining:
            break
        eligible = [k for k in positive if quotas[k] < counts[k]]
        eligible.sort(key=lambda k: (-(exact[k] - int(exact[k])), tie[k], k))
        for k in eligible:
            if not remaining:
                break
            quotas[k] += 1
            remaining -= 1
    return quotas


def main() -> None:
    audit = json.loads(COHORT_AUDIT.read_text(encoding="utf-8"))
    base = json.loads(BASE_AUDIT.read_text(encoding="utf-8"))
    if audit.get("status") != "complete" or audit.get("task_count") != 36:
        raise ValueError("Vanilla source cohort audit is not complete for 36 tasks")
    if audit.get("candidate_count") != 89 or audit.get("retained_count") != 65:
        raise ValueError("Vanilla v5 source cohort count differs from the frozen handoff")
    if audit.get("final_base_audit_sha256") != sha256_file(BASE_AUDIT):
        raise ValueError("Vanilla cohort C1 base audit hash differs from local")
    base_by_task = {r["task_id"]: r for r in base["records"] if r["checkpoint_id"] == "C1"}
    records = {r["task_id"]: r for r in audit["records"]}
    if set(records) != set(base_by_task) or len(records) != 36:
        raise ValueError("Vanilla and local C1 task sets differ")
    suites: dict[str, dict] = {}
    counts: dict[str, int] = {}
    for task, record in sorted(records.items()):
        if record.get("status") != "complete" or record.get("checkpoint_id") != "C1":
            raise ValueError(f"{task}: source task audit is not complete C1")
        if record.get("baseline_audit_sha256") != sha256_file(BASE_AUDIT):
            raise ValueError(f"{task}: task-specific baseline audit hash differs")
        if record.get("base_tests_sha256") != base_by_task[task].get("base_tests_sha256"):
            raise ValueError(f"{task}: C1 base-tests hash differs")
        unit = SOURCE / "suites" / task
        frozen = json.loads((unit / "frozen_test_suite.json").read_text(encoding="utf-8"))
        suite_root = unit / frozen["suite_path"]
        if tree_hash(suite_root) != frozen["suite_sha256"]:
            raise ValueError(f"{task}: frozen source suite hash mismatch")
        base_root = unit / frozen["base_suite_path"]
        if package_tree_hash(base_root) != record["base_tests_sha256"]:
            raise ValueError(f"{task}: extracted base-test tree hash mismatch")
        paths = frozen.get("generated_test_paths", [])
        if len(paths) != record["retained_count"]:
            raise ValueError(f"{task}: retained count differs from manifest")
        if any(not (unit / p).is_file() for p in paths):
            raise ValueError(f"{task}: a retained test file is missing")
        suites[task] = {"unit": unit, "frozen": frozen, "paths": paths, "record": record}
        counts[task] = len(paths)
    if sum(counts.values()) != 65 or sum(n > 0 for n in counts.values()) != 26:
        raise ValueError("Vanilla v5 distribution does not match the audited 65/26 cohort")

    rng = random.Random(SEED)
    quotas = proportional_quotas(counts, TARGET, rng)
    selected: dict[str, list[str]] = {}
    for task in sorted(suites):
        task_paths = sorted(suites[task]["paths"])
        rng.shuffle(task_paths)
        selected[task] = task_paths[:quotas.get(task, 0)]
    if sum(map(len, selected.values())) != TARGET:
        raise AssertionError("selected test count is not exactly 50")

    if OUT.exists():
        raise FileExistsError(f"refusing to overwrite {OUT}")
    OUT.mkdir(parents=True)
    task_rows = []
    for task in sorted(suites):
        source = suites[task]["unit"]
        frozen = suites[task]["frozen"]
        task_out = OUT / task / "C1"
        base_src = source / frozen["base_suite_path"]
        shutil.copytree(filesystem_path(base_src), filesystem_path(task_out / "base_tests"))
        (task_out / "generated_tests").mkdir(parents=True)
        file_records = []
        for rel in selected[task]:
            src = source / rel
            dst = task_out / "generated_tests" / Path(rel).name
            shutil.copy2(filesystem_path(src), filesystem_path(dst))
            file_records.append({
                "source_path": rel,
                "frozen_path": f"generated_tests/{dst.name}",
                "sha256": sha256_file(dst),
            })
        suite_manifest = {
            "format": "rq1-equal-test-count-suite/v1",
            "method": "vanilla_llm",
            "task_id": task,
            "source_checkpoint": "C1",
            "status": "selection_complete_validation_pending",
            "validation_status": "not_run_docker_engine_unavailable",
            "source_vanilla_cohort": "vanilla_formal_v5_20261116",
            "source_suite_sha256": frozen["suite_sha256"],
            "source_base_tests_sha256": suites[task]["record"]["base_tests_sha256"],
            "selected_generated_test_count": len(file_records),
            "selection_seed": SEED,
            "selected_tests": file_records,
            "suite_sha256": tree_hash(task_out),
        }
        (task_out / "suite_manifest.json").write_text(json.dumps(suite_manifest, indent=2) + "\n", encoding="utf-8")
        task_rows.append({
            "task_id": task,
            "original_vanilla65_tests": counts[task],
            "vanilla50_added_tests": len(file_records),
            "original_official_base_test_files": len([p for p in (task_out / "base_tests").rglob("*") if p.is_file()]),
            "selection_seed": SEED,
            "validation_status": "pending",
        })

    cohort = {
        "format": "rq1-equal-test-count-cohort/v1",
        "status": "selection_complete_validation_pending",
        "target_added_tests": TARGET,
        "selected_added_tests": sum(map(len, selected.values())),
        "task_count": 36,
        "source_vanilla": {
            "cohort": "vanilla_formal_v5_20261116",
            "candidates": 89,
            "retained_tests": 65,
            "tasks_with_additions": 26,
            "source_cohort_audit_sha256": sha256_file(COHORT_AUDIT),
            "source_vanilla_archive_sha256": "ada03519d7470a20bce1fbcc5ff10c8d1e33a663067984091cdc1f3557fbbc31",
        },
        "base_audit_sha256": sha256_file(BASE_AUDIT),
        "sampling": {
            "algorithm": "task-stratified random sampling without replacement; guarantee one test from every non-empty task, then allocate remaining seats proportional to each task's remaining test capacity using largest remainder; deterministic tie-breaking from the same PRNG",
            "seed": SEED,
            "target": TARGET,
            "selected": TARGET,
            "validation_status": "not_run",
            "future_checkpoint_information_used": False,
            "regression_outcomes_used": False,
        },
        "task_quotas": quotas,
        "suite_sha256_by_task": {
            task: json.loads((OUT / task / "C1/suite_manifest.json").read_text(encoding="utf-8"))["suite_sha256"]
            for task in sorted(suites)
        },
    }
    (OUT / "cohort_manifest.json").write_text(json.dumps(cohort, indent=2) + "\n", encoding="utf-8")
    with (OUT / "task_test_distribution.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(task_rows[0]))
        writer.writeheader()
        writer.writerows(task_rows)
    lines = []
    for file in sorted(p for p in OUT.rglob("*") if p.is_file() and p.name != "SHA256SUMS.txt"):
        lines.append(f"{sha256_file(file)}  {file.relative_to(OUT).as_posix()}")
    (OUT / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": cohort["status"],
        "selected_tests": cohort["selected_added_tests"],
        "tasks_with_selected_tests": sum(n > 0 for n in quotas.values()),
        "task_quotas": quotas,
        "output": str(OUT),
        "note": "C1 execution validation remains pending; this is not yet the frozen Vanilla-50 suite.",
    }, indent=2))


if __name__ == "__main__":
    main()
