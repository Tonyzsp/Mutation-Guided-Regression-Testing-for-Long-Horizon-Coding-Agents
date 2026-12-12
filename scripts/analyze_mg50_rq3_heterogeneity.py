#!/usr/bin/env python3
"""Read-only RQ3 heterogeneity analysis for the frozen MG-50 C1 artifacts."""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "artifacts/results/rq1_equal_test_count_50_20261127"
METRICS = BASE / "final_three_suite_metrics_20261128"
PAPER = BASE / "final_paper_analysis_20261128"
GEN = BASE / "mg50_generation_effectiveness_20261128"
MG_ROOT = ROOT / "artifacts/mg50_final"
OUT = BASE / "mg50_rq3_heterogeneity_20261128"
FAMILY_LABELS = {
    "inferred_ast_literal": "AST literal edit",
    "inferred_ast_name_or_shape_edit": "AST name/shape edit",
    "inferred_ast_operator": "AST operator edit",
    "inferred_unparsed_ast_edit": "Unparsed AST edit",
    "inferred_other_or_unresolved": "Other/unresolved inferred edit",
}
DOMAIN_LABELS = {
    "configuration_and_infrastructure": "Configuration and infrastructure",
    "data_processing_and_query": "Data processing and query",
    "developer_and_test_tooling": "Developer and test tooling",
    "eve_industry_and_logistics": "EVE industry and logistics",
    "files_documents_and_personal_tools": "Files, documents, and personal tools",
    "web_and_network_services": "Web and network services",
}

sys.path.insert(0, str(ROOT / "scripts"))
import run_mutant_family_triage as family_classifier  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def edit_family(diff: str) -> str:
    old, new = family_classifier.extract_changed_lines(diff)
    kind = family_classifier.inferred_edit_kind(
        family_classifier.parse_changed_ast(old),
        family_classifier.parse_changed_ast(new), old, new,
    )
    if kind.startswith("inferred_ast_literal"):
        return "inferred_ast_literal"
    if kind.startswith("inferred_ast_operator"):
        return "inferred_ast_operator"
    if kind.startswith(("inferred_ast_node", "inferred_ast_name_or_shape")):
        return "inferred_ast_name_or_shape_edit"
    if kind.startswith("inferred_unparsed"):
        return "inferred_unparsed_ast_edit"
    return "inferred_other_or_unresolved"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    taxonomy_path = ROOT / "config/rq3_task_domain_taxonomy_v1.json"
    taxonomy_doc = read_json(taxonomy_path)
    domains: dict[str, list[str]] = taxonomy_doc["domains"]
    task_domain = {task: domain for domain, tasks in domains.items() for task in tasks}
    assert len(task_domain) == 36 and len(set(task_domain)) == 36

    evaluation_manifest_path = BASE / "final_three_suite_evaluation_manifest_v2.json"
    evaluation_manifest = read_json(evaluation_manifest_path)
    candidate_path = GEN / "candidate_first_failure_ledger.csv"
    candidate_rows = read_csv(candidate_path)
    generation_stats_path = GEN / "statistics.json"
    generation_stats = read_json(generation_stats_path)
    eligible_tasks = set(generation_stats["eligible_hint_task_rate"]["eligible_task_ids"])
    all_tasks = set(task_domain)

    # Verify the final MG-50 package and infer target families from frozen C1 mutant diffs.
    mutant_inventory: dict[str, dict[str, dict]] = {}
    inventory_hashes: dict[str, str] = {}
    testlinks: dict[tuple[str, str], dict] = {}
    family_tests: dict[str, set[tuple[str, str]]] = defaultdict(set)
    family_tasks: dict[str, set[str]] = defaultdict(set)
    selected_tests_by_task: Counter[str] = Counter()
    suite_hashes: dict[str, str] = {}

    for task_dir in sorted(p for p in MG_ROOT.iterdir() if p.is_dir()):
        task = task_dir.name
        manifest_path = task_dir / "C1/suite_manifest.json"
        if not manifest_path.is_file():
            continue
        manifest = read_json(manifest_path)
        expected_hash = evaluation_manifest["task_suites"][task]["methods"]["MG-50"]["suite_sha256"]
        if manifest.get("suite_sha256") != expected_hash:
            raise ValueError(f"suite hash mismatch for {task}")
        suite_hashes[str(manifest_path.relative_to(ROOT))] = sha256(manifest_path)

        c1_root = ROOT / "artifacts/results/rq1_full_36x1" / task / "C1"
        inventory_files = set(c1_root.rglob("*mutant*records.jsonl")) | set(c1_root.rglob("raw_mutant_records.jsonl"))
        records: dict[str, dict] = {}
        for inventory_path in sorted(inventory_files):
            inventory_hashes[str(inventory_path.relative_to(ROOT))] = sha256(inventory_path)
            for line in inventory_path.read_text(encoding="utf-8-sig").splitlines():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get("mutant_id") and item.get("diff") is not None:
                    records[item["mutant_id"]] = item
        mutant_inventory[task] = records

        selected = manifest.get("selected_tests", [])
        selected_tests_by_task[task] = len(selected)
        for item in selected:
            relative = Path(item["path"])
            test_path = task_dir / "C1" / relative
            if not test_path.is_file() or sha256(test_path) != item.get("sha256"):
                raise ValueError(f"test file hash mismatch: {task}/{relative}")
            filename = relative.name
            ids = set(item.get("target_mutant_ids", [])) | set(item.get("historical_target_mutant_ids", []))
            ids.update(x.get("mutant_id") for x in item.get("target_mutant_results", []) if x.get("mutant_id"))
            families = set()
            for mutant_id in ids:
                record = records.get(mutant_id)
                if not record:
                    raise ValueError(f"missing frozen mutant diff: {task}/{mutant_id}")
                families.add(edit_family(record["diff"]))
            testlinks[(task, filename)] = {
                "target_mutant_ids": sorted(ids),
                "families": sorted(families),
                "source_stage": item.get("source_stage", "unknown"),
            }
            for family in families:
                family_tests[family].add((task, filename))
                family_tasks[family].add(task)

    if set(selected_tests_by_task) != all_tasks:
        raise ValueError("MG manifests do not cover all 36 taxonomy tasks")
    if sum(selected_tests_by_task.values()) != 50 or sum(n > 0 for n in selected_tests_by_task.values()) != 23:
        raise ValueError("MG suite manifests do not verify 50 tests on 23 tasks")

    target_data_path = METRICS / "generation_and_target_checks.json"
    target_data = read_json(target_data_path)["mg_target_mutant_checks"]
    check_pairs = target_data["successful_check_pairs"]
    if len(check_pairs) != 69 or len({(x["task_id"], x["test_nodeid"], x["mutant_id"]) for x in check_pairs}) != 69:
        raise ValueError("target check pairs are not the expected 69 unique verified checks")
    family_checks: Counter[str] = Counter()
    family_mutants: dict[str, set[tuple[str, str]]] = defaultdict(set)
    mutant_families: dict[tuple[str, str], str] = {}
    for check in check_pairs:
        task, mutant_id = check["task_id"], check["mutant_id"]
        record = mutant_inventory[task].get(mutant_id)
        if not record:
            raise ValueError(f"target check has no frozen C1 mutant diff: {task}/{mutant_id}")
        family = edit_family(record["diff"])
        family_checks[family] += 1
        family_mutants[family].add((task, mutant_id))
        mutant_families[(task, mutant_id)] = family

    # Candidate records are files, retained tests are manifest entries, failures use first-failure only.
    candidate_hashes = [row["candidate_sha256"] for row in candidate_rows]
    if len(candidate_rows) != 174 or len(set(candidate_hashes)) != 174:
        raise ValueError("candidate ledger is not 174 unique candidate files")
    retained_rows = [row for row in candidate_rows if row["retained_in_final_mg50"].lower() == "true"]
    if len(retained_rows) != 50:
        raise ValueError("candidate ledger does not identify exactly 50 retained MG files")

    first_failures = ("semantic_review", "pytest_collection", "c1_baseline_validation", "target_mutant_verification")
    domain_candidates: Counter[str] = Counter()
    domain_failures: dict[str, Counter[str]] = defaultdict(Counter)
    domain_candidate_tasks: dict[str, set[str]] = defaultdict(set)
    domain_retained_tasks: dict[str, set[str]] = defaultdict(set)
    for row in candidate_rows:
        task = row["task_id"]
        domain = task_domain[task]
        domain_candidates[domain] += 1
        domain_candidate_tasks[domain].add(task)
        if row["retained_in_final_mg50"].lower() == "true":
            domain_retained_tasks[domain].add(task)
        else:
            stage = row["first_failure_stage"]
            if stage not in first_failures:
                raise ValueError(f"unrecognized first-failure stage: {stage}")
            domain_failures[domain][stage] += 1

    # Read only MG-generated-test linkage fields from the canonical deduplicated event ledger.
    event_ledger_path = METRICS / "manual_review_reconciled_event_clusters_20261128.json"
    event_ledger = read_json(event_ledger_path)
    if event_ledger.get("status") != "manual_reviewed" or event_ledger.get("event_count") != 152:
        raise ValueError("canonical event ledger is not the expected manually reviewed 152-event ledger")
    event_family_sets: dict[str, set[str]] = defaultdict(set)
    domain_event_sets: dict[str, set[str]] = defaultdict(set)
    event_lineage = []
    for event in event_ledger["events"]:
        if event.get("mg_50_generated_test_hit") is not True:
            continue
        event_id = event["event_id"]
        task = event["task_id"]
        linked_files = set()
        linked_nodeids = set()
        for nodeid in event.get("mg_50_test_nodeids", []):
            filename = PurePosixPath(nodeid.split("::", 1)[0]).name
            if (task, filename) in testlinks:
                linked_files.add(filename)
                linked_nodeids.add(nodeid)
        if not linked_files:
            raise ValueError(f"MG-generated event has no frozen test-file lineage: {event_id}")
        all_nodeids = set(event.get("mg_50_test_nodeids", []))
        other_nodeids = sorted(all_nodeids - linked_nodeids)
        families = {family for filename in linked_files for family in testlinks[(task, filename)]["families"]}
        if not families:
            raise ValueError(f"MG-generated event has no inferred family lineage: {event_id}")
        for family in families:
            event_family_sets[family].add(event_id)
        domain_event_sets[task_domain[task]].add(event_id)
        event_lineage.append({
            "event_id": event_id,
            "task_id": task,
            "domain": task_domain[task],
            "supporting_mg_generated_test_files": ";".join(sorted(linked_files)),
            "mg_generated_test_nodeid_count": len(linked_nodeids),
            "other_suite_nodeid_count": len(other_nodeids),
            "other_suite_nodeids": ";".join(other_nodeids),
            "inferred_edit_families": ";".join(sorted(families)),
            "deduplication_unit": "event_id",
        })
    event_ids = [row["event_id"] for row in event_lineage]
    if len(event_ids) != 24 or len(set(event_ids)) != 24:
        raise ValueError("expected 24 distinct confirmed episodes linked to an MG-generated test")
    family_overlap = {
        event_id: sorted(family for family, ids in event_family_sets.items() if event_id in ids)
        for event_id in set.union(*event_family_sets.values())
        if sum(event_id in ids for ids in event_family_sets.values()) > 1
    }
    multi_test_events = [row["event_id"] for row in event_lineage if ";" in row["supporting_mg_generated_test_files"]]
    events_with_other_nodes = [
        {"event_id": row["event_id"], "other_suite_nodeid_count": row["other_suite_nodeid_count"]}
        for row in event_lineage if row["other_suite_nodeid_count"]
    ]

    family_names = sorted(set(family_tests) | set(family_mutants) | set(family_checks) | set(event_family_sets))
    family_rows = []
    for family in family_names:
        family_rows.append({
            "inferred_edit_family": family,
            "retained_test_count": len(family_tests[family]),
            "distinct_verified_target_mutants": len(family_mutants[family]),
            "successful_target_mutant_checks": family_checks[family],
            "distinct_confirmed_episodes_linked_to_mg_tests": len(event_family_sets[family]),
            "event_ids": ";".join(sorted(event_family_sets[family])),
        })
    if sum(row["retained_test_count"] for row in family_rows) != 50:
        raise ValueError("family-linked retained tests do not partition the 50-test MG suite")
    if sum(row["distinct_verified_target_mutants"] for row in family_rows) != 64:
        raise ValueError("family-linked distinct target mutants do not sum to 64")
    if sum(row["successful_target_mutant_checks"] for row in family_rows) != 69:
        raise ValueError("family target checks do not sum to 69")

    domain_rows = []
    for domain, tasks in domains.items():
        no_guidance = sorted(set(tasks) - eligible_tasks)
        domain_rows.append({
            "task_domain": domain,
            "total_tasks": len(tasks),
            "generated_candidate_files": domain_candidates[domain],
            "retained_tests": sum(selected_tests_by_task[t] for t in tasks),
            "distinct_confirmed_episodes_linked_to_mg_tests": len(domain_event_sets[domain]),
            "first_failure_semantic_review": domain_failures[domain]["semantic_review"],
            "first_failure_pytest_collection": domain_failures[domain]["pytest_collection"],
            "first_failure_c1_baseline": domain_failures[domain]["c1_baseline_validation"],
            "first_failure_target_mutant": domain_failures[domain]["target_mutant_verification"],
            "tasks_without_eligible_guidance": ";".join(no_guidance),
        })
    assert sum(row["total_tasks"] for row in domain_rows) == 36
    assert sum(row["generated_candidate_files"] for row in domain_rows) == 174
    assert sum(row["retained_tests"] for row in domain_rows) == 50
    assert sum(row["distinct_confirmed_episodes_linked_to_mg_tests"] for row in domain_rows) == 24

    no_candidate_tasks = sorted(all_tasks - {row["task_id"] for row in candidate_rows})
    eligible_without_candidates = sorted(eligible_tasks - {row["task_id"] for row in candidate_rows})
    zero_retained_with_candidates = []
    for task in sorted({row["task_id"] for row in candidate_rows}):
        if selected_tests_by_task[task] == 0:
            stages = Counter(row["first_failure_stage"] for row in candidate_rows if row["task_id"] == task)
            zero_retained_with_candidates.append({"task_id": task, "domain": task_domain[task], "candidates": sum(stages.values()), "first_failures": dict(stages)})

    sources = [
        taxonomy_path,
        evaluation_manifest_path,
        candidate_path,
        generation_stats_path,
        target_data_path,
        event_ledger_path,
        Path(family_classifier.__file__).resolve(),
    ]
    source_hashes = {str(path.relative_to(ROOT)): sha256(path) for path in sources}
    summary = {
        "format": "mg50-rq3-heterogeneity/v1",
        "scope": "MG-50 C1 frozen artifacts only; no experiments rerun and no cross-method comparisons.",
        "units": {
            "candidate": "unique generated candidate test file by SHA-256",
            "retained_test": "selected pytest file in a verified MG-50 C1 suite manifest",
            "target_check": "unique verified (task, frozen test node ID, surviving mutant ID) triple; three C1 baseline passes and three exact-mutant kills",
            "distinct_target_mutant": "unique (task, mutant ID) among successful target checks",
            "regression_episode": "unique event_id in the manually reconciled final event ledger with MG-generated-test hit",
            "first_failure": "first recorded failure stage per nonretained candidate; exactly one primary reason per candidate",
        },
        "totals": {"tasks": 36, "generated_candidates": 174, "retained_tests": 50, "retained_tasks": 23,
                   "successful_target_checks": 69, "distinct_verified_target_mutants": 64,
                   "mg_generated_test_linked_confirmed_episodes": 24},
        "event_attribution": {"events_linked_to_multiple_generated_test_files": multi_test_events,
                              "cross_family_event_overlap": family_overlap,
                              "events_with_additional_other_suite_nodeids": events_with_other_nodes,
                              "all_24_events_linked_to_exactly_one_generated_test_file": len(multi_test_events) == 0},
        "candidate_supply": {"eligible_guidance_tasks": len(eligible_tasks), "tasks_without_eligible_guidance": sorted(all_tasks - eligible_tasks),
                             "tasks_with_no_candidate_files": no_candidate_tasks,
                             "eligible_tasks_with_no_candidate_files": eligible_without_candidates,
                             "zero_retained_tasks_with_candidates": zero_retained_with_candidates},
        "taxonomy_note": taxonomy_doc["taxonomy_status"] + "; " + taxonomy_doc["source"],
        "native_mutmut_operators": "not used; family labels are inferred AST edit categories from frozen mutant diffs",
        "source_sha256": source_hashes,
        "suite_manifest_sha256": suite_hashes,
        "mutant_inventory_sha256": inventory_hashes,
    }

    write_csv(OUT / "rq3_mg50_mutation_family_summary.csv", family_rows, [
        "inferred_edit_family", "retained_test_count", "distinct_verified_target_mutants",
        "successful_target_mutant_checks", "distinct_confirmed_episodes_linked_to_mg_tests", "event_ids",
    ])
    write_csv(OUT / "rq3_mg50_task_domain_summary.csv", domain_rows, [
        "task_domain", "total_tasks", "generated_candidate_files", "retained_tests",
        "distinct_confirmed_episodes_linked_to_mg_tests", "first_failure_semantic_review",
        "first_failure_pytest_collection", "first_failure_c1_baseline", "first_failure_target_mutant",
        "tasks_without_eligible_guidance",
    ])
    write_csv(OUT / "rq3_mg50_event_lineage.csv", event_lineage, [
        "event_id", "task_id", "domain", "supporting_mg_generated_test_files", "mg_generated_test_nodeid_count",
        "other_suite_nodeid_count", "other_suite_nodeids", "inferred_edit_families", "deduplication_unit",
    ])

    report = [
        "# MG-50 RQ3: Heterogeneity",
        "",
        "## Scope and counting",
        "",
        "This analysis uses only frozen MG-50 C1 artifacts. It reads no comparison-method results and reruns no experiments. Candidate counts are unique candidate files; retained tests are files selected by the frozen MG-50 suite manifests. Target checks count unique (task, test node ID, mutant ID) triples, and distinct target mutants count unique task–mutant IDs. A regression episode is a unique event ID in the manually reconciled event ledger with an MG-generated-test hit.",
        "",
        "The family labels are inferred AST edit categories from frozen mutant diffs, not native mutmut operators. Task domains are exploratory manual primary-function labels derived from sanitized C1 specifications, not official benchmark metadata. Family-level rejection counts are unavailable because rejected candidate records do not carry a complete mutation-family label; first-failure reasons are therefore reported by domain/task only.",
        "",
        "## Table 1. MG-50 by inferred mutation edit family",
        "",
        "| Inferred AST edit family | Retained tests | Distinct verified target mutants | Successful target checks | Distinct confirmed episodes linked to MG tests |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in family_rows:
        report.append(f"| {FAMILY_LABELS.get(row['inferred_edit_family'], row['inferred_edit_family'])} | {row['retained_test_count']} | {row['distinct_verified_target_mutants']} | {row['successful_target_mutant_checks']} | {row['distinct_confirmed_episodes_linked_to_mg_tests']} |")
    report += [
        "",
        "## Table 2. MG-50 by task domain",
        "",
        "First-failure columns count rejected candidate files by their earliest recorded failure; retained candidates are excluded. The counts are semantic / pytest collection / C1 baseline / target-mutant verification.",
        "",
        "| Task domain | Tasks | Generated candidates | Retained tests | Distinct confirmed episodes linked to MG tests | First failures: semantic / collect / C1 / target | No eligible guidance |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for row in domain_rows:
        failures = "/".join(str(row[key]) for key in ("first_failure_semantic_review", "first_failure_pytest_collection", "first_failure_c1_baseline", "first_failure_target_mutant"))
        report.append(f"| {DOMAIN_LABELS.get(row['task_domain'], row['task_domain'])} | {row['total_tasks']} | {row['generated_candidate_files']} | {row['retained_tests']} | {row['distinct_confirmed_episodes_linked_to_mg_tests']} | {failures} | {row['tasks_without_eligible_guidance'] or '—'} |")
    report += [
        "",
        "## Candidate outcomes and attribution",
        "",
        f"The 174 emitted candidate files comprise 50 retained tests and 124 nonretained candidates. First failures were semantic review 80, pytest collection 2, C1 baseline validation 15, and target-mutant verification 27; the categories are mutually exclusive under the first-failure rule. The one task without eligible guidance was `eve_route_planner`; all 35 tasks with eligible guidance had at least one emitted candidate. Thus the frozen records identify no eligible-hint task with zero candidate files as an insufficient-generation case.",
        "",
        "Twelve tasks had emitted candidates but no retained test: `dynamic_config_service_api`, `env_manager`, `eve_market_tools`, `execution_server`, `forge`, `layered_config_synthesizer`, `metric_transform_lang`, `pwd_manager`, `recli`, `sith`, `textdrop`, and `xjq`. Their candidates have first-failure records; the task-level breakdown is in `rq3_mg50_heterogeneity_summary.json`. The event ledger links 24 distinct confirmed episodes to MG-generated tests. Each episode maps to exactly one frozen generated test file and one inferred edit family; repeated links from a test file to multiple distinct episodes are counted by event ID, not by test or checkpoint. No cross-family event overlap was found. UNION-0118 and UNION-0120 also list additional suite test nodes in the event ledger; these are not additional episodes and are retained in the event-lineage CSV to make attribution overlap auditable.",
        "",
        "## IEEE-style interpretation",
        "",
        "Among the 50 retained MG-50 tests, inferred AST literal edits account for 45 tests and 20 of the 24 confirmed episodes linked to MG-generated tests; inferred AST operator edits account for three tests and four episodes. The remaining two families each contribute one retained test and no linked episode in this ledger. Across the manually assigned task domains, candidate and retention counts vary, while linked episodes are concentrated in developer/test tooling, personal/file tools, web/network services, and data processing. Candidate first failures occur most often at semantic review (80/124), followed by target-mutant verification (27/124), C1 validation (15/124), and collection (2/124). These are descriptive distributions only; the observed counts do not establish that any edit family or domain caused higher regression detection.",
        "",
        "## Exact data sources",
        "",
        f"- Candidate first-failure ledger: `{candidate_path.relative_to(ROOT)}` (SHA-256 `{source_hashes[str(candidate_path.relative_to(ROOT))]}`).",
        f"- Eligible-hint task inventory: `{generation_stats_path.relative_to(ROOT)}` (SHA-256 `{source_hashes[str(generation_stats_path.relative_to(ROOT))]}`).",
        f"- MG suite manifests and C1 mutant diffs: 36 manifests under `artifacts/mg50_final/<task>/C1/suite_manifest.json`; each suite hash was checked against `{evaluation_manifest_path.relative_to(ROOT)}` (SHA-256 `{source_hashes[str(evaluation_manifest_path.relative_to(ROOT))]}`), and each selected test file hash was verified. Per-file and mutant-inventory hashes are recorded in `rq3_mg50_heterogeneity_summary.json`.",
        f"- Successful target check pairs: `{target_data_path.relative_to(ROOT)}` (SHA-256 `{source_hashes[str(target_data_path.relative_to(ROOT))]}`).",
        f"- Final deduplicated event ledger: `{event_ledger_path.relative_to(ROOT)}` (SHA-256 `{source_hashes[str(event_ledger_path.relative_to(ROOT))]}`).",
        f"- Domain taxonomy: `{taxonomy_path.relative_to(ROOT)}` (SHA-256 `{source_hashes[str(taxonomy_path.relative_to(ROOT))]}`).",
        f"- Mutation-family classifier: `{Path(family_classifier.__file__).resolve().relative_to(ROOT)}` (SHA-256 `{source_hashes[str(Path(family_classifier.__file__).resolve().relative_to(ROOT))]}`); family labels were recomputed from the C1 mutant diffs in the inventory hashes in `rq3_mg50_heterogeneity_summary.json`.",
        "",
    ]
    (OUT / "rq3_mg50_heterogeneity_report.md").write_text("\n".join(report), encoding="utf-8")
    (OUT / "rq3_mg50_heterogeneity_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    output_hashes = {path.name: sha256(path) for path in sorted(OUT.iterdir())
                     if path.is_file() and path.name != "rq3_mg50_heterogeneity_provenance.json"}
    provenance = {
        "format": "mg50-rq3-heterogeneity-provenance/v1",
        "analysis_script": str(Path(__file__).relative_to(ROOT)),
        "analysis_script_sha256": sha256(Path(__file__)),
        "input_sha256": source_hashes,
        "output_sha256": output_hashes,
        "suite_manifest_sha256": suite_hashes,
        "mutant_inventory_sha256": inventory_hashes,
    }
    (OUT / "rq3_mg50_heterogeneity_provenance.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output_dir": str(OUT), "family_rows": family_rows, "domain_rows": domain_rows,
                      "candidate_supply": summary["candidate_supply"], "event_attribution": summary["event_attribution"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
