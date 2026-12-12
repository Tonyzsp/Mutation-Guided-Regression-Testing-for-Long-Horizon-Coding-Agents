"""Materialize compatibility manifests for final three-suite longitudinal runs."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
FINAL_ROOT = ROOT / "artifacts" / "results" / "rq1_equal_test_count_50_20261127"
FINAL_MANIFEST = FINAL_ROOT / "final_three_suite_evaluation_manifest_v2.json"
RESULT_ROOT = ROOT / "artifacts" / "results" / "rq1_full_36x1"
MG_ROOT = ROOT / "artifacts" / "mg50_final"
VANILLA_ROOT = FINAL_ROOT / "vanilla_50"
SUFFIXES = {
    "mutation_guided": "mutation_guided_final50_20261127_v3",
    "vanilla_llm": "vanilla_llm_final50_20261127_v3",
}

sys.path.insert(0, str(ROOT / "scripts"))
from validate_and_freeze_tests import filesystem_path, hash_tree  # noqa: E402


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(filesystem_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def test_functions(path: Path) -> list[str]:
    with open(filesystem_path(path), "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=str(path))
    names = [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    if len(names) != 1:
        raise ValueError(f"{path}: expected exactly one top-level test function, got {len(names)}")
    return names


def walk_files(root: Path) -> list[tuple[str, Path]]:
    root_ext = filesystem_path(root)
    rows = []
    for current, directories, names in os.walk(root_ext):
        directories.sort()
        for name in sorted(names):
            absolute = os.path.join(current, name)
            relative = os.path.relpath(absolute, root_ext).replace(os.sep, "/")
            rows.append((relative, Path(absolute)))
    return rows


def materialize_method(method: str, suite_root: Path, cohort: dict[str, Any]) -> list[dict[str, Any]]:
    suffix = SUFFIXES[method]
    records = []
    for task in sorted(cohort["task_suites"]):
        source = suite_root / task / "C1"
        target = RESULT_ROOT / task / "C1" / suffix
        if target.exists():
            raise FileExistsError(f"refusing to overwrite adapter suite: {target}")
        target.mkdir(parents=True)
        frozen_root = target / "frozen_suite"
        source_base = source / "base_tests"
        source_generated = source / "generated_tests"
        base_dest = frozen_root / "base_tests"
        generated_dest = frozen_root / "generated_tests"
        shutil.copytree(filesystem_path(source_base), filesystem_path(base_dest))
        generated_dest.mkdir(parents=True)

        base_names = {path.name.casefold() for _, path in walk_files(base_dest)}
        generated_entries = []
        validation_rows = []
        for relative, source_path in walk_files(source_generated):
            if Path(relative).name.casefold() in base_names:
                raise ValueError(f"{task}/{method}: generated test collides with a base-test filename: {relative}")
            destination = generated_dest / Path(relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(filesystem_path(source_path), filesystem_path(destination))
            functions = test_functions(destination)
            generated_path = f"frozen_suite/generated_tests/{Path(relative).as_posix()}"
            generated_entries.append(generated_path)
            validation_rows.append(
                {
                    "candidate_path": f"generated_tests/{Path(relative).as_posix()}",
                    "status": "retained",
                    "content_sha256": sha256_file(destination),
                    "collection_ids": [
                        f"base_tests/{Path(relative).name}::{name}" for name in functions
                    ],
                }
            )

        expected = cohort["task_suites"][task]["methods"]["MG-50" if method == "mutation_guided" else "Vanilla-50"]
        actual_hash = hash_tree(frozen_root)
        if actual_hash != expected["suite_sha256"]:
            raise ValueError(f"{task}/{method}: copied final suite hash mismatch {actual_hash} != {expected['suite_sha256']}")
        if len(generated_entries) != expected["added_test_count"]:
            raise ValueError(f"{task}/{method}: generated test count differs from final manifest")

        frozen = {
            "schema_version": "1.0",
            "task_id": task,
            "source_checkpoint": "C1",
            "method": method,
            "suite_path": "frozen_suite",
            "base_suite_path": "frozen_suite/base_tests",
            "generated_test_paths": generated_entries,
            "validation_log_path": "validation.jsonl",
            "suite_sha256": actual_hash,
            "final_method": "MG-50" if method == "mutation_guided" else "Vanilla-50",
            "final_evaluation_manifest_sha256": sha256_file(FINAL_MANIFEST),
        }
        with open(filesystem_path(target / "frozen_test_suite.json"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(frozen, indent=2, ensure_ascii=False) + "\n")
        with open(filesystem_path(target / "validation.jsonl"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write("".join(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n" for row in validation_rows))
        records.append(
            {
                "task_id": task,
                "method": method,
                "suffix": suffix,
                "suite_sha256": actual_hash,
                "added_test_count": len(generated_entries),
                "adapter_dir": target.relative_to(RESULT_ROOT).as_posix(),
            }
        )
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=RESULT_ROOT / "final_three_suite_longitudinal_inputs_v3.json")
    args = parser.parse_args()
    if not FINAL_MANIFEST.is_file():
        raise FileNotFoundError(FINAL_MANIFEST)
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite input audit: {args.output}")
    cohort = read_json(FINAL_MANIFEST)
    if cohort.get("status") != "freeze_verified_metrics_not_yet_evaluated":
        raise ValueError("final suite manifest status is not ready for evaluation")

    all_records = []
    all_records.extend(materialize_method("vanilla_llm", VANILLA_ROOT, cohort))
    all_records.extend(materialize_method("mutation_guided", MG_ROOT, cohort))
    manifest = {
        "format": "rq1-final-three-suite-longitudinal-inputs/v2",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "final_evaluation_manifest": FINAL_MANIFEST.relative_to(ROOT).as_posix(),
        "final_evaluation_manifest_sha256": sha256_file(FINAL_MANIFEST),
        "task_count": 36,
        "methods": ["original", "vanilla_llm", "mutation_guided"],
        "adapter_suffixes": SUFFIXES,
        "adapter_count": len(all_records),
        "task_suites": all_records,
        "purpose": "compatibility copies for the existing longitudinal runner; source frozen suite roots remain unchanged",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote longitudinal suite adapters: {args.output}")
    print(f"Task adapters: {len(all_records)}; expected 72")
    print("Vanilla suffix:", SUFFIXES["vanilla_llm"])
    print("MG suffix:", SUFFIXES["mutation_guided"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
