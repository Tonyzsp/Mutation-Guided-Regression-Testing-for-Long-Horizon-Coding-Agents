"""Run mutation-score evaluation for the frozen Vanilla-50 or MG-50 suite.

The historical survivor evaluator is reused as the execution engine, but this
adapter constructs an immutable input ZIP from the requested final suite and
uses a separate output directory. It never regenerates tests or mutants.
"""

from __future__ import annotations

import argparse
import ast
import gzip
import importlib.util
import io
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
COHORT_ROOT = ROOT / "artifacts" / "results" / "rq1_equal_test_count_50_20261127"
FINAL_MANIFEST = COHORT_ROOT / "final_three_suite_evaluation_manifest.json"
MG_ROOT = ROOT / "artifacts" / "mg50_final"
VANILLA_ROOT = COHORT_ROOT / "vanilla_50"
ENGINE = (
    ROOT
    / "artifacts"
    / "results"
    / "rq1_full_36x1"
    / "mg_final_mutation_score_v1_20261123"
    / "evaluate_final_mg_mutation_score.py"
)
MUTATION_AUDIT = (
    ROOT
    / "artifacts"
    / "results"
    / "rq1_full_36x1"
    / "mutmut_cohort_audit_sanitized_linked_20261117.json"
)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_bytes(content: bytes) -> str:
    import hashlib

    return hashlib.sha256(content).hexdigest()


def sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def test_function_names(content: bytes, label: str) -> list[str]:
    tree = ast.parse(content.decode("utf-8"), filename=label)
    names = [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    if len(names) != 1:
        raise ValueError(f"{label}: expected exactly one top-level test function, found {len(names)}")
    return names


def runtime_manifest_for(task: str, source_revision: str, base_hash: str) -> Path:
    package_dir = ROOT / "data" / "checkpoints" / "checkpoint_packages_rq1_full_36x1" / task / "C1"
    expected_image = read_json(FINAL_MANIFEST)["comparison"]["docker_image_id"]
    mutation_audit = read_json(MUTATION_AUDIT)
    audit_row = next(row for row in mutation_audit["records"] if row["task_id"] == task)
    source_hashes = audit_row["source_sha256"]
    matches: list[Path] = []
    for path in (ROOT / "tmp" / "checkpoint-runtime" / task).glob("C1-*/runtime_manifest.json"):
        try:
            manifest = read_json(path)
        except (OSError, json.JSONDecodeError):
            continue
        source_package = Path(str(manifest.get("source_package", "")))
        if (
            manifest.get("task_id") == task
            and manifest.get("checkpoint_id") == "C1"
            and manifest.get("workspace_revision") == source_revision
            and manifest.get("base_tests_sha256") == base_hash
            and manifest.get("docker_image_id") == expected_image
            and source_package.resolve() == package_dir.resolve()
            and list(manifest.get("test_command_argv", []))[-1:] == ["base_tests"]
            and all(sha256_file(path.parent / relative) == digest for relative, digest in source_hashes.items())
        ):
            matches.append(path)
    if not matches:
        raise FileNotFoundError(f"{task}: no C1 runtime manifest matches source/base/image provenance")
    return max(matches, key=lambda path: path.stat().st_mtime_ns)


def build_suite_zip(method: str, output: Path) -> tuple[Path, str]:
    final = read_json(FINAL_MANIFEST)
    method_row = next(row for row in final["methods"] if row["method"] == method)
    if method_row["added_test_count"] != 50:
        raise ValueError(f"{method}: final cohort is not a 50-test suite")
    cohort = final["task_suites"]
    suite_root = MG_ROOT if method == "MG-50" else VANILLA_ROOT
    if output.exists():
        raise FileExistsError(f"refusing to overwrite suite input archive: {output}")
    if not MUTATION_AUDIT.is_file():
        raise FileNotFoundError(MUTATION_AUDIT)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    if temporary.exists():
        raise FileExistsError(f"refusing to reuse incomplete suite archive: {temporary}")

    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for task in sorted(cohort):
            unit = suite_root / task / "C1"
            suite_manifest = read_json(unit / "suite_manifest.json")
            expected = cohort[task]["methods"][method]
            if suite_manifest.get("suite_sha256") != expected["suite_sha256"]:
                raise ValueError(f"{task}/{method}: suite manifest differs from final locked hash")
            prefix = (
                "rq1_mutation_guided_frozen_suite_v1/payload/artifacts/results/"
                f"rq1_recovery_v2/{task}/C1/mutation_guided_composite_v2/"
            )
            runtime_path = runtime_manifest_for(
                task,
                cohort[task]["source_revision_sha256"],
                cohort[task]["official_base_tests_sha256"],
            )
            generated_paths = []
            validation_rows = []
            files: list[tuple[str, bytes]] = []
            for top in ("base_tests", "generated_tests"):
                root = unit / top
                root_extended = module_filesystem_path(root)
                for current, directories, names in os.walk(root_extended):
                    directories.sort()
                    for name in sorted(names):
                        absolute = os.path.join(current, name)
                        relative = os.path.relpath(absolute, root_extended).replace(os.sep, "/")
                        files.append((f"{top}/{relative}", Path(absolute).read_bytes()))
            for relative, content in files:
                archive.writestr(prefix + "frozen_suite/" + relative, content)
                if relative.startswith("generated_tests/"):
                    filename = Path(relative).name
                    function_names = test_function_names(content, filename)
                    generated_paths.append("frozen_suite/" + relative)
                    validation_rows.append(
                        {
                            "candidate_path": relative,
                            "status": "retained",
                            "content_sha256": sha256_bytes(content.replace(b"\r\n", b"\n")),
                            "collection_ids": [f"base_tests/{filename}::{name}" for name in function_names],
                        }
                    )
            suite_meta = {
                "task_id": task,
                "source_checkpoint": "C1",
                "method": "mutation_guided" if method == "MG-50" else "vanilla_llm",
                "suite_sha256": expected["suite_sha256"],
                "generated_test_paths": generated_paths,
                "metadata": {
                    "base_tests_sha256": cohort[task]["official_base_tests_sha256"],
                    "runtime_manifest_path": str(runtime_path.resolve()),
                    "final_method": method,
                },
            }
            archive.writestr(prefix + "frozen_test_suite.json", json.dumps(suite_meta, sort_keys=True))
            archive.writestr(
                prefix + "validation.jsonl",
                "".join(json.dumps(row, sort_keys=True) + "\n" for row in validation_rows),
            )

    temporary.replace(output)

    import hashlib

    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    return output, digest


def module_filesystem_path(path: Path) -> str:
    absolute = os.path.abspath(os.fspath(path))
    if os.name == "nt" and not absolute.startswith("\\\\?\\"):
        return "\\\\?\\" + absolute
    return absolute


def load_engine(output: Path, archive: Path) -> Any:
    spec = importlib.util.spec_from_file_location("rq1_final_suite_mutation_engine", ENGINE)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load survivor evaluation engine: {ENGINE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.OUT = output
    # Keep Docker bind-mount staging paths short enough for Windows MAX_PATH.
    module.WORK_ROOT = ROOT / "tmp" / "rq1m" / output.name
    module.SUITE_ZIP = archive

    # The result file for long task names can cross the legacy Windows path
    # limit even when the Docker staging path is short. Keep the evaluator's
    # task-results I/O on extended-length paths; this is limited to its own
    # task_results subtree and leaves all other filesystem behavior intact.
    path_class = type(output)
    results_root = os.path.abspath(os.fspath(output / "task_results")).casefold()

    def extended_if_task_result(value: Any) -> Any:
        if isinstance(value, (str, os.PathLike)):
            absolute = os.path.abspath(os.fspath(value))
            folded = absolute.casefold()
            if folded == results_root or folded.startswith(results_root + os.sep):
                if not absolute.startswith("\\\\?\\"):
                    return "\\\\?\\" + absolute
        return value

    original_path_open = path_class.open
    original_path_exists = path_class.exists
    original_path_is_file = path_class.is_file
    original_path_touch = path_class.touch
    original_path_unlink = path_class.unlink
    original_path_replace = path_class.replace

    def extended_path_open(path: Path, *args: Any, **kwargs: Any) -> Any:
        if os.name == "nt":
            extended = extended_if_task_result(path)
            if extended is not path:
                return io.open(extended, *args, **kwargs)
        return original_path_open(path, *args, **kwargs)

    def extended_path_exists(path: Path) -> bool:
        if os.name == "nt":
            extended = extended_if_task_result(path)
            if extended is not path:
                return os.path.exists(extended)
        return original_path_exists(path)

    def extended_path_is_file(path: Path) -> bool:
        if os.name == "nt":
            extended = extended_if_task_result(path)
            if extended is not path:
                return os.path.isfile(extended)
        return original_path_is_file(path)

    def extended_path_touch(path: Path, mode: int = 0o666, exist_ok: bool = True) -> None:
        if os.name == "nt":
            extended = extended_if_task_result(path)
            if extended is not path:
                fd = os.open(extended, os.O_CREAT | os.O_APPEND | os.O_WRONLY, mode)
                os.close(fd)
                return
        return original_path_touch(path, mode=mode, exist_ok=exist_ok)

    def extended_path_unlink(path: Path, missing_ok: bool = False) -> None:
        if os.name == "nt":
            extended = extended_if_task_result(path)
            if extended is not path:
                try:
                    os.unlink(extended)
                except FileNotFoundError:
                    if not missing_ok:
                        raise
                return
        return original_path_unlink(path, missing_ok=missing_ok)

    def extended_path_replace(path: Path, target: Path) -> Path:
        if os.name == "nt":
            source_extended = extended_if_task_result(path)
            target_extended = extended_if_task_result(target)
            if source_extended is not path or target_extended is not target:
                os.replace(source_extended, target_extended)
                return target
        return original_path_replace(path, target)

    path_class.open = extended_path_open
    path_class.exists = extended_path_exists
    path_class.is_file = extended_path_is_file
    path_class.touch = extended_path_touch
    path_class.unlink = extended_path_unlink
    path_class.replace = extended_path_replace

    original_gzip_open = module.gzip.open

    def extended_gzip_open(filename: Any, *args: Any, **kwargs: Any) -> Any:
        if os.name == "nt":
            filename = extended_if_task_result(filename)
        return original_gzip_open(filename, *args, **kwargs)

    module.gzip.open = extended_gzip_open

    original_compress_task_results = module.compress_task_results

    def resilient_compress_task_results(path: Path) -> None:
        try:
            original_compress_task_results(path)
        except PermissionError as error:
            compressed = path.with_suffix(path.suffix + ".gz")
            raw_extended = extended_if_task_result(path)
            compressed_extended = extended_if_task_result(compressed)
            if os.name != "nt" or not (
                os.path.exists(raw_extended)
                and os.path.exists(compressed_extended)
                and os.path.getsize(compressed_extended) > 0
                and os.stat(compressed_extended).st_mtime_ns >= os.stat(raw_extended).st_mtime_ns
            ):
                raise
            # The gzip replacement completed; OneDrive only denied deleting
            # the uncompressed source. Keep both files and use the verified,
            # newer gzip result as the canonical task log.
            with (module.OUT / "evaluator.log").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "event": "compressed_results_kept_source_due_to_lock",
                    "task_id": path.stem,
                    "compressed_path": str(compressed),
                    "error": f"{type(error).__name__}: {error}",
                }, ensure_ascii=False) + "\n")

    module.compress_task_results = resilient_compress_task_results

    original_load_existing_rows = module.load_existing_rows

    def extended_load_existing_rows(path: Path) -> dict[str, dict[str, Any]]:
        if os.name != "nt" or extended_if_task_result(path) is path:
            return original_load_existing_rows(path)
        compressed = path.with_suffix(path.suffix + ".gz")
        if os.path.exists(extended_if_task_result(compressed)):
            path = compressed
        extended = extended_if_task_result(path)
        if not os.path.exists(extended):
            return {}
        opener = module.gzip.open if path.suffix == ".gz" else io.open
        rows: dict[str, dict[str, Any]] = {}
        with opener(extended, "rt", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    row = json.loads(line)
                    rows[str(row["mutant_id"])] = row
        return rows

    module.load_existing_rows = extended_load_existing_rows

    def long_path(path: Path) -> str:
        value = os.path.abspath(os.fspath(path))
        if os.name == "nt" and not value.startswith("\\\\?\\"):
            return "\\\\?\\" + value
        return value

    def safe_archive_attempt_rows(task: str, rows: list[dict[str, Any]], label: str) -> None:
        if not rows:
            return
        archive_path = module.OUT / "attempts" / label / f"{task}.jsonl.gz"
        archive_path_long = long_path(archive_path)
        os.makedirs(long_path(archive_path.parent), exist_ok=True)
        archived_rows: list[dict[str, Any]] = []
        if os.path.exists(archive_path_long):
            with gzip.open(archive_path_long, "rt", encoding="utf-8") as handle:
                archived_rows = [json.loads(line) for line in handle if line.strip()]
        archived_ids = {str(row["mutant_id"]) for row in archived_rows}
        with gzip.open(archive_path_long, "wt", encoding="utf-8", newline="\n") as handle:
            for row in archived_rows:
                handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            for row in rows:
                if str(row["mutant_id"]) not in archived_ids:
                    handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
                    archived_ids.add(str(row["mutant_id"]))

    module.archive_attempt_rows = safe_archive_attempt_rows

    # OneDrive-backed workspaces can transiently drop a just-created result
    # directory while a long Docker task is running. The historical engine
    # already resumes by exact mutant ID, so retry the task after restoring the
    # append target instead of turning a filesystem race into an aborted run.
    original_evaluate_task = module.evaluate_task
    retry_apply_status_normalization = {"enabled": False}
    original_normalized_loader = module.load_existing_rows

    def load_rows_with_retry_alias(path: Path) -> dict[str, dict[str, Any]]:
        rows = original_normalized_loader(path)
        if retry_apply_status_normalization["enabled"]:
            for row in rows.values():
                # The historical retry filter used an older spelling than
                # the mutmut apply status actually written by this evaluator.
                if row.get("status") == "inconclusive_mutmut_apply_error":
                    row["status"] = "inconclusive_mutation_apply_error"
        return rows

    module.load_existing_rows = load_rows_with_retry_alias

    def resilient_evaluate_task(*args: Any, **kwargs: Any) -> dict[str, Any]:
        task = str(args[0] if args else kwargs.get("task", ""))
        result_path = module.OUT / "task_results" / f"{task}.jsonl"
        retry_apply = bool(args[5] if len(args) > 5 else kwargs.get("retry_apply_errors", False))
        retry_apply_status_normalization["enabled"] = retry_apply
        try:
            for attempt in range(1, 4):
                try:
                    return original_evaluate_task(*args, **kwargs)
                except FileNotFoundError as error:
                    if "task_results" not in str(error):
                        raise
                    result_path.parent.mkdir(parents=True, exist_ok=True)
                    if not result_path.exists() and not result_path.with_suffix(".jsonl.gz").exists():
                        result_path.touch()
                    with (module.OUT / "evaluator.log").open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps({
                            "event": "task_result_path_recovered",
                            "task_id": task,
                            "attempt": attempt,
                            "error": f"{type(error).__name__}: {error}",
                        }, ensure_ascii=False) + "\n")
                    if attempt == 3:
                        raise
            raise RuntimeError(f"{task}: result-path recovery exhausted")
        finally:
            retry_apply_status_normalization["enabled"] = False

    module.evaluate_task = resilient_evaluate_task
    return module


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", choices=("Vanilla-50", "MG-50"), required=True)
    parser.add_argument("--run-id", default="source_verified_v2", help="New isolated result namespace; never overwrites prior attempts")
    parser.add_argument("--preflight-only", action="store_true", help="Verify suite, inventory, cache, source, and Docker provenance")
    parser.add_argument("--task", action="append", help="Run only the selected task(s); repeatable")
    parser.add_argument("--limit-mutants", type=int, help="Run a bounded smoke/resume slice per selected task")
    parser.add_argument("--finalize-only", action="store_true")
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--retry-infrastructure", action="store_true", help="Retry only previously inconclusive infrastructure/setup outcomes")
    parser.add_argument("--retry-apply-errors", action="store_true", help="Retry only previously inconclusive mutmut apply-context outcomes")
    args = parser.parse_args()
    if not args.run_id.replace("_", "").replace("-", "").isalnum():
        raise ValueError("run-id may contain only letters, digits, underscores, and hyphens")

    method_key = "vanilla_50" if args.method == "Vanilla-50" else "mg_50"
    output = COHORT_ROOT / "mutation_score_final_three" / f"{method_key}_{args.run_id}"
    output.mkdir(parents=True, exist_ok=True)
    archive = output / "inputs" / f"{method_key}_final_suite.zip"
    if not archive.exists():
        archive, archive_sha = build_suite_zip(args.method, archive)
    else:
        import hashlib

        archive_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    module = load_engine(output, archive)
    identity = {
        "format": "rq1-final-three-suite-mutation-score-input/v1",
        "final_method": args.method,
        "final_suite_manifest": FINAL_MANIFEST.relative_to(ROOT).as_posix(),
        "final_suite_manifest_sha256": sha256_bytes(FINAL_MANIFEST.read_bytes()),
        "suite_archive": archive.relative_to(ROOT).as_posix(),
        "suite_archive_sha256": archive_sha,
        "outcome_source": "frozen original C1 survivor inventory; no mutants or tests regenerated",
    }
    identity_path = output / "final_method_identity.json"
    if identity_path.exists():
        current = read_json(identity_path)
        if current != identity:
            raise ValueError(f"existing output is bound to a different final suite: {identity_path}")
    else:
        identity_path.write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")

    if args.preflight_only:
        manifest, survivors, task_inputs = module.preflight()
        (output / "preflight_final_suite.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({
            "status": "preflight_passed",
            "method": args.method,
            "survivors": sum(len(rows) for rows in survivors.values()),
            "added_tests": sum(len(row["generated_tests"]) for row in task_inputs.values()),
            "tasks_with_additions": sum(bool(row["generated_tests"]) for row in task_inputs.values()),
            "suite_archive_sha256": archive_sha,
            "docker": manifest["docker"],
        }, indent=2), flush=True)
        return 0

    runner_args: list[str] = []
    for task in args.task or []:
        runner_args.extend(["--task", task])
    if args.limit_mutants is not None:
        runner_args.extend(["--limit-mutants", str(args.limit_mutants)])
    if args.finalize_only:
        runner_args.append("--finalize-only")
    if args.no_resume:
        runner_args.append("--no-resume")
    if args.retry_infrastructure:
        runner_args.append("--retry-infrastructure")
    if args.retry_apply_errors:
        runner_args.append("--retry-apply-errors")
    sys.argv = [str(ENGINE), *runner_args]
    return module.main()


if __name__ == "__main__":
    raise SystemExit(main())
