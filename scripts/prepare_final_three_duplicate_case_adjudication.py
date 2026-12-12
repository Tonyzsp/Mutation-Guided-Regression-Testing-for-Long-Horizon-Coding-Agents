"""Prepare one blind, canonical review case for each duplicate base-test verdict conflict."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
METRICS_DIR = ROOT / "artifacts" / "results" / "rq1_equal_test_count_50_20261127" / "final_three_suite_metrics_20261128"
SOURCE_ADJUDICATION = ROOT / "artifacts" / "results" / "rq1_full_36x1" / "eval_final_three_20261127" / "final_three_blinded_adjudication"
OUTPUT = ROOT / "artifacts" / "results" / "rq1_full_36x1" / "eval_final_three_20261127" / "final_three_duplicate_base_adjudication_supplement_20261128"


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    if OUTPUT.exists():
        raise FileExistsError(f"refusing to overwrite supplemental review batch: {OUTPUT}")
    adjudicated = read_json(METRICS_DIR / "adjudicated_cases.json")["cases"]
    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for case in adjudicated:
        if not case.get("methods_detected") or any(
            case.get("origin_by_method", {}).get(method) != "base" for method in case["methods_detected"]
        ):
            continue
        key = (case["task_id"], case["target_checkpoint"], case["test_nodeid"], case["test_sha256"])
        grouped[key].append(case)

    conflicts = []
    for key, rows in grouped.items():
        verdicts = {row["effective_verdict"] for row in rows}
        if len(rows) > 1 and len(verdicts) > 1:
            conflicts.append((key, rows))
    conflicts.sort(key=lambda item: item[0])

    OUTPUT.mkdir(parents=True)
    cases_dir = OUTPUT / "cases"
    cases_dir.mkdir()
    source_fields = (
        "frozen_test_source",
        "source_specification",
        "target_specification",
        "workspace_diff",
        "checkpoint_evidence",
        "source_agent_run_manifest",
        "target_agent_run_manifest",
    )
    private_rows = []
    for index, (key, rows) in enumerate(conflicts, start=1):
        task, checkpoint, nodeid, test_hash = key
        source_rows = []
        for row in rows:
            case_path = SOURCE_ADJUDICATION / "cases" / f"{row['case_id']}.json"
            if sha256(case_path) != next(
                item["case_sha256"]
                for item in read_json(SOURCE_ADJUDICATION / "private_case_mapping.json")
                if item["case_id"] == row["case_id"]
            ):
                raise ValueError(f"source case hash mismatch: {row['case_id']}")
            source_rows.append((row, read_json(case_path)))
        reference = source_rows[0][1]
        for _row, source_case in source_rows[1:]:
            for field in source_fields:
                if source_case.get(field) != reference.get(field):
                    raise ValueError(f"conflict group differs in canonical evidence field {field}: {key}")
        # Select by content hash, which is independent of private method labels.
        canonical_row, canonical_case = min(source_rows, key=lambda item: item[0]["case_sha256"])
        case_id = f"case-{index:04d}"
        canonical_case["case_id"] = case_id
        if any(key in canonical_case for key in ("methods_detected", "method", "suite_sha256")):
            raise ValueError(f"method-specific metadata leaked into canonical case {case_id}")
        case_path = cases_dir / f"{case_id}.json"
        write_json(case_path, canonical_case)

        verdicts_by_method: dict[str, set[str]] = defaultdict(set)
        observation_ids = set()
        suite_hashes = set()
        for row, _source_case in source_rows:
            for method in row["methods_detected"]:
                verdicts_by_method[method].add(row["effective_verdict"])
            original_map = read_json(SOURCE_ADJUDICATION / "private_case_mapping.json")
            source_map = next(item for item in original_map if item["case_id"] == row["case_id"])
            observation_ids.update(source_map["observation_ids"])
            suite_hashes.update(source_map["suite_sha256"])
        private_rows.append({
            "case_id": case_id,
            "task_id": task,
            "target_checkpoint": checkpoint,
            "test_nodeid": nodeid,
            "test_sha256": test_hash,
            "canonical_source_case_id": canonical_row["case_id"],
            "source_case_ids": sorted(row["case_id"] for row, _ in source_rows),
            "prior_effective_verdicts_by_method": {
                method: sorted(values) for method, values in sorted(verdicts_by_method.items())
            },
            "observation_ids": sorted(observation_ids),
            "suite_sha256": sorted(suite_hashes),
            "case_sha256": sha256(case_path),
        })

    source_mapping = read_json(SOURCE_ADJUDICATION / "private_case_mapping.json")
    summary = {
        "format": "rq1-final-three-duplicate-base-adjudication-input/v1",
        "status": "ready_for_blinded_re_review",
        "case_count": len(private_rows),
        "source_case_count": sum(len(row["source_case_ids"]) for row in private_rows),
        "review_scope": "same task, target checkpoint, official base test node ID, and test source hash with conflicting previous effective LLM verdicts",
        "canonical_case_selection": "lowest source case SHA-256 within each conflict group; source, specs, diff, checkpoint evidence, and agent manifests were verified identical",
        "method_labels_in_case_payload": False,
        "source_adjudication_mapping_sha256": sha256(SOURCE_ADJUDICATION / "private_case_mapping.json"),
        "source_case_count_total": len(source_mapping),
        "cases_directory": "cases",
        "private_mapping_path": "private_case_mapping.json",
    }
    write_json(OUTPUT / "private_case_mapping.json", private_rows)
    write_json(OUTPUT / "summary.json", summary)
    (OUTPUT / "README.md").write_text(
        "# Duplicate base-evidence adjudication supplement\n\n"
        f"This batch contains {len(private_rows)} blinded cases. Each case represents one shared official base-test failure "
        "that received conflicting effective judgments in the previous method-blinded review. The case payloads contain no method labels. "
        "`private_case_mapping.json` retains the prior case IDs, outcomes, and method mapping for post-review reconciliation. "
        "Existing adjudication files were not modified.\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
