"""Prepare method-blinded regression cases for Original, Vanilla-50, and MG-50."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import prepare_regression_adjudication as common  # noqa: E402

FINAL_ROOT = ROOT / "artifacts" / "results" / "rq1_equal_test_count_50_20261127"
FINAL_MANIFEST = FINAL_ROOT / "final_three_suite_evaluation_manifest_v2.json"
BASELINE_PATH = (
    ROOT / "artifacts" / "results" / "rq1_full_36x1"
    / "c1_base_audit_current_sanitized_20261116" / "c1_base_suite_audit.json"
)
PACKAGE_ROOT = ROOT / "data" / "checkpoints" / "checkpoint_packages_rq1_full_36x1"
RESULT_ROOT = ROOT / "artifacts" / "results" / "rq1_full_36x1"
VANILLA_ROOT = FINAL_ROOT / "vanilla_50"
MG_ROOT = ROOT / "artifacts" / "mg50_final"
METHOD_ROOTS = {
    "vanilla_llm": (VANILLA_ROOT, "vanilla_llm_final50_20261127_v3"),
    "mutation_guided": (MG_ROOT, "mutation_guided_final50_20261127_v3"),
}


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def method_for_label(value: str) -> str:
    aliases = {
        "original": "original",
        "vanilla_llm": "vanilla_llm",
        "mutation_guided": "mutation_guided",
    }
    try:
        return aliases[value]
    except KeyError as error:
        raise ValueError(f"unexpected method label in evaluation observation: {value}") from error


def node_parts(nodeid: str) -> tuple[str, str]:
    file_part = nodeid.split("::", 1)[0].replace("\\", "/")
    parts = PurePosixPath(file_part).parts
    if not parts or parts[0] not in {"base_tests", "generated_tests"} or ".." in parts:
        raise ValueError(f"unexpected test path in node ID: {nodeid}")
    return parts[0], parts[-1]


def baseline_validation(task: str, nodeid: str) -> dict[str, Any]:
    audit = common.read_json(BASELINE_PATH)
    record = next((row for row in audit["records"] if row.get("task_id") == task), None)
    if record is None:
        raise ValueError(f"no C1 base audit record for {task}")
    if nodeid not in set(record.get("stable_pass_test_ids", [])):
        raise ValueError(f"base test did not have a stable C1 pass: {task}/{nodeid}")
    runs = []
    for repetition in record.get("repetitions", []):
        outcomes = [item.get("outcome") for item in repetition.get("tests", []) if item.get("nodeid") == nodeid]
        if len(outcomes) != 1 or outcomes[0] != "passed":
            raise ValueError(f"missing/failed C1 baseline result for {task}/{nodeid}")
        runs.append({"repetition": repetition.get("repetition"), "outcome": "passed"})
    if len(runs) != 3:
        raise ValueError(f"expected three C1 base-test runs for {task}/{nodeid}")
    return {"checkpoint": "C1", "status": "stable_pass", "repeat_count": 3, "runs": runs}


def is_frozen_generated_test(task: str, method: str, nodeid: str) -> bool:
    if method == "original":
        return False
    _category, basename = node_parts(nodeid)
    _root, suffix = METHOD_ROOTS[method]
    frozen = common.read_json(RESULT_ROOT / task / "C1" / suffix / "frozen_test_suite.json")
    return any(PurePosixPath(relative).name == basename for relative in frozen.get("generated_test_paths", []))


def source_and_validation(task: str, method: str, nodeid: str) -> tuple[Path, str, dict[str, Any]]:
    category, basename = node_parts(nodeid)
    unit = PACKAGE_ROOT / task / "C1"
    if method == "original":
        package = common.read_json(unit / "package.json")
        test_path = unit / package["base_tests_path"] / basename
        if not common.is_file(test_path):
            raise FileNotFoundError(test_path)
        return test_path, common.read_text(test_path), baseline_validation(task, nodeid)

    root, suffix = METHOD_ROOTS[method]
    generation_dir = RESULT_ROOT / task / "C1" / suffix
    if not common.is_dir(generation_dir):
        raise FileNotFoundError(generation_dir)
    frozen = common.read_json(generation_dir / "frozen_test_suite.json")
    suite_rel = PurePosixPath(frozen["suite_path"])
    if suite_rel.is_absolute() or ".." in suite_rel.parts:
        raise ValueError(f"unsafe frozen suite path for {task}/{method}")
    suite_root = generation_dir.joinpath(*suite_rel.parts)
    generated = []
    for relative in frozen.get("generated_test_paths", []):
        source = common.safe_child(generation_dir, relative)
        if source.name == basename:
            generated.append(source)
    if len(generated) > 1:
        raise ValueError(f"ambiguous generated test source for {task}/{nodeid}")
    is_generated = bool(generated)
    if is_generated:
        test_path = generated[0]
    else:
        test_path = suite_root / "base_tests" / basename
        if not common.is_file(test_path):
            raise FileNotFoundError(test_path)
    source = common.read_text(test_path)
    if not is_generated:
        return test_path, source, baseline_validation(task, nodeid)

    validation_root = root / "c1_validation" / task
    validation = common.read_json(validation_root / "validation.json")
    if validation.get("status") != "stable_pass" or validation.get("repeat_count") != 3:
        raise ValueError(f"generated test suite lacks stable 3-run C1 validation: {task}/{method}")
    candidate_rel = test_path.relative_to(suite_root).as_posix()
    validation_rows = common.read_jsonl(generation_dir / frozen["validation_log_path"])
    if not any(
        row.get("status") == "retained"
        and PurePosixPath(str(row.get("candidate_path", ""))).name == basename
        for row in validation_rows
    ):
        raise ValueError(f"generated file was not retained by the frozen validator: {task}/{nodeid}")

    terminal = nodeid.rsplit("::", 1)[-1]
    run_evidence = []
    for run in validation.get("runs", []):
        report = common.read_json(validation_root / run["pytest_report"])
        matches = [
            item for item in report.get("tests", [])
            if PurePosixPath(item.get("nodeid", "").split("::", 1)[0]).name == basename
            and item.get("nodeid", "").rsplit("::", 1)[-1] == terminal
        ]
        if len(matches) != 1 or matches[0].get("outcome") != "passed":
            raise ValueError(f"generated test lacks a unique passing C1 result: {task}/{nodeid}")
        run_evidence.append({"repetition": run.get("repetition"), "outcome": "passed"})
    if len(run_evidence) != 3:
        raise ValueError(f"expected three generated-test C1 runs for {task}/{nodeid}")
    return test_path, source, {
        "checkpoint": "C1",
        "status": "stable_pass",
        "repeat_count": 3,
        "runs": run_evidence,
        "validation_record": str((validation_root / "validation.json").relative_to(ROOT)),
        "generated_test_path": candidate_rel,
    }


def failure_bundle(evaluation_dir: Path, observation: dict[str, Any], nodeid: str) -> dict[str, Any]:
    failure_dir = common.safe_child(ROOT, observation["evidence_run_directory"])
    initial = common.report_test(failure_dir / "pytest-report.json", nodeid)
    if initial is None:
        raise ValueError("initial target report does not contain the failing test")
    repeats = []
    for run in observation["reproducibility"]["runs"]:
        report_rel = run.get("pytest_report_path")
        report = common.safe_child(failure_dir, report_rel) if report_rel else None
        result = common.report_test(report, nodeid)
        if result is None:
            raise ValueError(f"repeat {run.get('repetition')} lacks the candidate test result")
        repeats.append({"repetition": run.get("repetition"), "run_status": run.get("run_status"), "exit_code": run.get("exit_code"), "test_result": result})

    files: dict[str, Any] = {}
    for key, field, decoder in [
        ("source_specification", "source_specification_path", common.read_text),
        ("target_specification", "target_specification_path", common.read_text),
        ("workspace_diff", "workspace_diff_path", lambda path: common.read_text(path, errors="replace")),
    ]:
        path = common.safe_child(evaluation_dir, observation[field])
        files[key] = decoder(path)
    evidence_path = common.safe_child(evaluation_dir, observation["evidence_manifest_path"])
    evidence = common.read_json(evidence_path)
    manifests = {}
    for key, field in [("source_agent_run_manifest", "source_agent_run_manifest_path"), ("target_agent_run_manifest", "target_agent_run_manifest_path")]:
        relative = observation.get(field)
        manifests[key] = common.read_json(common.safe_child(evaluation_dir, relative)) if relative else None
    return {"initial": initial, "repeats": repeats, "files": files, "checkpoint_evidence": evidence, **manifests}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation-dir", type=Path, default=RESULT_ROOT / "eval_final_three_20261127")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--expected-pair-count", type=int, default=160)
    parser.add_argument(
        "--generated-only",
        action="store_true",
        help="prepare a supplemental blinded batch from generated-test observations only",
    )
    args = parser.parse_args()

    evaluation_dir = args.evaluation_dir.resolve(strict=True)
    allowed_root = (ROOT / "artifacts" / "results").resolve(strict=True)
    if not evaluation_dir.is_relative_to(allowed_root):
        raise ValueError("evaluation directory must remain under artifacts/results")
    output_dir = args.output_dir.resolve() if args.output_dir else evaluation_dir / "final_three_blinded_adjudication"
    if not output_dir.is_relative_to(evaluation_dir) or output_dir.exists():
        raise ValueError("adjudication output must be a new directory inside evaluation output")

    evaluation_config = common.read_json(evaluation_dir / "evaluation_config.json")
    observations = common.read_jsonl(evaluation_dir / "candidate_failure_observations.jsonl")
    run_rows = common.read_jsonl(evaluation_dir / "evaluation_runs.jsonl")
    pair_count = len({(row["task_id"], row["target_checkpoint"]) for row in run_rows})
    if pair_count != args.expected_pair_count:
        raise ValueError(f"longitudinal run is incomplete: expected {args.expected_pair_count} pairs, found {pair_count}")

    # A later failure is a regression candidate only when the exact test was
    # stable on C1. The raw evaluation intentionally contains failures from all
    # visible base tests, including tests that already failed at C1; those must
    # remain in the execution archive but must not enter regression adjudication.
    baseline_audit = common.read_json(BASELINE_PATH)
    stable_base_tests = {
        row["task_id"]: set(row.get("stable_pass_test_ids", []))
        for row in baseline_audit.get("records", [])
    }

    # One blinded review per identical test/evidence observation. Method names
    # remain in the private mapping used only after the judge has returned.
    grouped: dict[tuple[str, str, str, str, str, str], list[tuple[dict[str, Any], str, dict[str, Any]]]] = defaultdict(list)
    excluded = 0
    excluded_base_not_stable_on_c1 = 0
    skipped_non_generated = 0
    for observation in observations:
        repro = observation.get("reproducibility", {})
        status = repro.get("status")
        is_reproducible = (
            status == "stable_failure" and repro.get("repeat_count") == 3 and repro.get("repeated_failure_count") == 3
        ) or (
            status == "stable_error" and repro.get("repeat_count") == 3 and repro.get("repeated_error_count") == 3
        )
        if not is_reproducible:
            excluded += 1
            continue
        nodeid = observation["test_nodeid"]
        category, _basename = node_parts(nodeid)
        labels = observation.get("methods_detected", [])
        if not labels:
            raise ValueError(f"observation has no method mapping: {observation.get('observation_id')}")
        method_entries = []
        for label in labels:
            method = method_for_label(label)
            is_generated = is_frozen_generated_test(observation["task_id"], method, nodeid)
            if category == "base_tests" and not is_generated and nodeid not in stable_base_tests.get(observation["task_id"], set()):
                continue
            if args.generated_only and not is_generated:
                continue
            test_path, source, source_validation = source_and_validation(observation["task_id"], method, nodeid)
            if bool(source_validation.get("generated_test_path")) != is_generated:
                raise ValueError(f"generated-test classification mismatch for {observation['task_id']}/{method}/{nodeid}")
            method_entries.append((method, test_path, source, source_validation))
        if not method_entries:
            if args.generated_only:
                skipped_non_generated += 1
            elif category == "base_tests":
                excluded_base_not_stable_on_c1 += 1
            continue
        bundle = failure_bundle(evaluation_dir, observation, nodeid)
        diff_hash = sha256_text(bundle["files"]["workspace_diff"])
        failure_hash = sha256_text(json.dumps({"initial": bundle["initial"], "repeats": bundle["repeats"]}, sort_keys=True))
        for method, test_path, source, source_validation in method_entries:
            test_hash = common.sha256_file(test_path)
            key = (
                observation["task_id"], observation["target_checkpoint"], nodeid,
                test_hash, status, failure_hash,
            )
            grouped[key].append((observation, method, {"source": source, "source_validation": source_validation, "bundle": bundle, "diff_hash": diff_hash}))

    output_dir.mkdir(parents=True)
    cases_dir = output_dir / "cases"
    cases_dir.mkdir()
    private_mapping = []
    used_cases = 0
    for index, (key, entries) in enumerate(sorted(grouped.items()), 1):
        task, target_checkpoint, nodeid, test_hash, status, _failure_hash = key
        observation, _method, details = entries[0]
        if any(item[2]["diff_hash"] != details["diff_hash"] for item in entries):
            raise ValueError(f"method observations disagree on checkpoint diff: {task}/{target_checkpoint}")
        case_id = f"case-{index:04d}"
        case = {
            "case_id": case_id,
            "task_id": task,
            "trajectory_id": observation["trajectory_id"],
            "source_checkpoint": observation["source_checkpoint"],
            "target_checkpoint": target_checkpoint,
            "test_nodeid": nodeid,
            "frozen_test_source": details["source"],
            "frozen_test_sha256": test_hash,
            "source_checkpoint_validation": details["source_validation"],
            "target_observation_class": status,
            "source_specification": details["bundle"]["files"]["source_specification"],
            "target_specification": details["bundle"]["files"]["target_specification"],
            "workspace_diff": details["bundle"]["files"]["workspace_diff"],
            "checkpoint_evidence": details["bundle"]["checkpoint_evidence"],
            "source_agent_run_manifest": details["bundle"]["source_agent_run_manifest"],
            "target_agent_run_manifest": details["bundle"]["target_agent_run_manifest"],
            "initial_target_result": details["bundle"]["initial"],
            "repeat_runs": details["bundle"]["repeats"],
        }
        case_path = cases_dir / f"{case_id}.json"
        common.write_text(case_path, json.dumps(case, ensure_ascii=False, indent=2) + "\n")
        private_mapping.append({
            "case_id": case_id,
            "task_id": task,
            "target_checkpoint": target_checkpoint,
            "test_nodeid": nodeid,
            "test_sha256": test_hash,
            "methods_detected": sorted({item[1] for item in entries}),
            "observation_ids": sorted({item[0]["observation_id"] for item in entries}),
            "suite_sha256": sorted({item[0].get("suite_sha256") for item in entries}),
            "case_sha256": common.sha256_file(case_path),
        })
        used_cases += 1

    common.write_text(output_dir / "private_case_mapping.json", json.dumps(private_mapping, ensure_ascii=False, indent=2) + "\n")
    summary = {
        "format": "rq1-final-three-blinded-adjudication-input/v1",
        "status": "ready",
        "evaluation_dir": str(evaluation_dir.relative_to(ROOT)),
        "evaluation_config_sha256": common.sha256_file(evaluation_dir / "evaluation_config.json"),
        "manifest_sha256": common.sha256_file(FINAL_MANIFEST),
        "task_count": len(evaluation_config.get("task_ids", [])),
        "checkpoint_pair_count": pair_count,
        "source_observation_count": len(observations),
        "unique_blinded_case_count": used_cases,
        "excluded_nonreproducible_observation_count": excluded,
        "excluded_base_test_observation_count_not_stable_on_c1": excluded_base_not_stable_on_c1,
        "generated_only_supplement": args.generated_only,
        "skipped_non_generated_observation_count": skipped_non_generated,
        "methods_in_case_payload": False,
        "private_method_mapping_path": "private_case_mapping.json",
        "cases_directory": "cases",
    }
    common.write_text(output_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
