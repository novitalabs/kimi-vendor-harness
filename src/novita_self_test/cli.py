"""One machine-readable CLI; explicit summary/help are human-readable views."""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

from . import __version__
from .capability_runtime import run_plan
from .case_catalog import catalog_view, lint_cases, load_cases
from .config import ConfigError, ServiceAccess, canonical_hash, redact, safe_path, workspace_root
from .contracts import SCHEMA_VERSION, error_result, exit_code, issue, json_text, validate_contract
from .parser_conformance import run_adapter, validate_vectors
from .execution_plan import check_output_budget, create_plan, load_plan, verify_plan
from .renderer_conformance import run as run_renderer
from .kvv_policy import BASELINES
from .suite import (DEFAULT_TIMEOUT as DEFAULT_SUITE_TIMEOUT, load_suite_report,
                    run_suite, suite_rows)
from .component import describe as describe_components, run as run_component
from .item_entry import render_entry
from .requirements import validate_report as validate_requirements
from .thinking_verification import verify_thinking
from .gateway import TRACE_HEADERS, import_fusion
from .saved_run import read_object, read_run, require
from .run_review import review, markdown
from .model_contract import DEFAULT_MODEL, catalog as contract_catalog, check_key, contract_reads, identity, load_profile
from .report_comparison import compare, load_report, failed_ids


class ArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message: str) -> None:
        raise ConfigError("arguments_invalid", message)


def parser() -> argparse.ArgumentParser:
    root = ArgumentParser(prog="kimi-harness",
                          description=f"kimi-vendor-harness v{__version__.split('.')[0]} · Model contract acceptance and regression tests")
    root.add_argument("--version", action="version", version=f"%(prog)s {__version__}",
                      help="print the harness version and exit")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("contracts", help="list registered model contracts and their bindings (offline)")
    plan = commands.add_parser("plan", help="inspect cases and request budgets (no traffic)")
    plan.add_argument("--model", help="model contract key. Defaults to the target or " + DEFAULT_MODEL)
    plan.add_argument("--select", action="append", help="union of ids, paths, globs or group:/item:/tag:/component:/role:/stage: selectors")
    plan.add_argument("--filter", action="append", help="AND refinement of the selected union")
    plan.add_argument("--exclude", action="append", help="subtract matching cases")
    retest = plan.add_mutually_exclusive_group()
    retest.add_argument("--failed-from", type=Path, help="replan failed or unfinished wire cases")
    retest.add_argument("--retest-from-review", type=Path, help="rebuild a review and replan wire and measured failures")
    plan.add_argument("--run-dir", type=Path, help="original receipts for --retest-from-review")
    plan.add_argument("--repeat", type=int, help="default 1; required explicitly for a retest")
    plan.add_argument("--format", choices=("json", "summary", "catalog", "items"), default="json")
    plan.add_argument("--out", type=Path)
    plan.add_argument("--service-access", type=Path, help="bind a public target identity to make the plan executable")
    plan.add_argument("--max-requests", type=int, default=32)
    plan.add_argument("--timeout", type=float, default=120, help="freeze wall-clock seconds per HTTP request")

    lint = commands.add_parser("lint", help="validate case files/ids offline; no service or model required")
    lint.add_argument("--model", default=DEFAULT_MODEL)
    lint.add_argument("--file", action="append", help="repository-relative eval/<stage>/cases.jsonl; default full catalog")
    lint.add_argument("--id", action="append", help="validate exact case id within file/catalog scope")

    doctor = commands.add_parser("doctor", help="zero-traffic local preflight; does not prove endpoint health")
    doctor.add_argument("--model")
    doctor.add_argument("--service-access", type=Path)
    doctor.add_argument("--select", action="append")
    doctor.add_argument("--max-requests", type=int)
    doctor.add_argument("--plan", type=Path, help="verify a frozen plan, with no traffic")

    run = commands.add_parser("run", help="run selected cases against an endpoint")
    run.add_argument("--model")
    run.add_argument("--plan", type=Path, help="execute the previously reviewed frozen plan")
    run.add_argument("--service-access", required=True, type=Path)
    run.add_argument("--select", action="append")
    run.add_argument("--repeat", type=int)
    run.add_argument("--max-requests", type=int)
    run.add_argument("--timeout", type=float, help="wall-clock seconds per HTTP request; cannot override a saved plan")
    run.add_argument("--execute", action="store_true", help="acknowledge endpoint traffic")
    run.add_argument("--allow-opt-in", action="store_true", help="also acknowledge explicitly tagged opt-in/long-history cases")
    run.add_argument("--suite-report", action="append", type=Path, default=[],
                     help="relay a saved official suite report into the item rollup (repeatable)")

    for command in (plan, doctor, run):
        command.add_argument("--require-hard-output-budget", action="store_true",
                             help="reject any step without an explicit output cap, including default probes")
        command.add_argument("--max-output-tokens", type=int,
                             help="ceiling on planned output across candidates, steps and repeats")

    items = commands.add_parser("items", help="official acceptance item registries; zero traffic")
    items_sub = items.add_subparsers(dest="items_command", required=True)
    items_validate = items_sub.add_parser("validate", help="validate every registry against the case catalog")
    items_validate.add_argument("--model", default=DEFAULT_MODEL)
    verify = items_sub.add_parser("verify-thinking", help="replay saved thinking evidence offline, without endpoint traffic")
    verify.add_argument("--run-dir", type=Path, required=True, help="run directory with the frozen plan, report and receipts")
    measurements = verify.add_mutually_exclusive_group()
    measurements.add_argument("--observations", type=Path, help="independent measurements from the same traces")
    measurements.add_argument("--engine-evidence", type=Path, help="measurements bound to final Fusion attempts")
    verify.add_argument("--gateway-evidence", type=Path)
    items_entry = items_sub.add_parser("entry", help="print an external suite's entry point; never runs it")
    items_entry.add_argument("--model")
    items_entry.add_argument("--baseline", choices=BASELINES, default="regression")
    items_entry.add_argument("--parameter-source", choices=["kvv", "sheet"], default="kvv")
    items_entry.add_argument("--item", action="append", required=True, help="item id (repeatable)")
    items_entry.add_argument("--service-access", type=Path)

    suite = commands.add_parser("suite", help="run a vendor-owned acceptance suite from a pinned checkout")
    suite_sub = suite.add_subparsers(dest="suite_command", required=True)
    suite_list = suite_sub.add_parser("list", help="list the official suites and their official counts")
    suite_list.add_argument("--model", default=DEFAULT_MODEL)
    suite_list.add_argument("--baseline", choices=BASELINES, default="regression")
    suite_run = suite_sub.add_parser("run", help="invoke one official suite and compare its counts")
    suite_run.add_argument("--suite", required=True)
    suite_run.add_argument("--baseline", choices=BASELINES, default="regression")
    suite_run.add_argument("--collect-only", action="store_true", help="verify pinned pytest node IDs offline")
    suite_run.add_argument("--k3-workers", type=int, choices=[1, 5], default=1,
                           help="full K3 features only, README serial or run_eval.sh with five workers")
    suite_run.add_argument("--focus", choices=["thinking"], help="run the upstream K3 effort file in isolation")
    suite_run.add_argument("--checkout", type=Path, required=True, help="vendor suite repository root")
    suite_run.add_argument("--service-access", type=Path, required=True)
    suite_run.add_argument("--python", default="python", help="interpreter inside the suite environment")
    suite_run.add_argument("--extra", action="append", default=[], help="extra pytest argument (repeatable)")
    suite_run.add_argument("--timeout", type=float, default=DEFAULT_SUITE_TIMEOUT)
    suite_run.add_argument("--execute", action="store_true",
                           help="run the suite; without it only the resolved command is printed")
    suite_run.add_argument("--endpoint-only", action="store_true",
                           help="deselect tests that never reach the endpoint (diagnostic view)")
    suite_run.add_argument("--out", type=Path, help="write the report here for a later `run --suite-report`")

    component = commands.add_parser("component", help="offline component boundaries; zero endpoint traffic")
    component_sub = component.add_subparsers(dest="component_command", required=True)
    component_list = component_sub.add_parser("list", help="list boundaries and their golden provenance")
    component_list.add_argument("--model", default=DEFAULT_MODEL)
    for action in ("validate", "run"):
        entry = component_sub.add_parser(action)
        entry.add_argument("--model", default=DEFAULT_MODEL)
        entry.add_argument("--boundary", required=True)
        entry.add_argument("--vectors", type=Path, help="override the bundled golden file")
        if action == "run":
            entry.add_argument("--adapter", required=True, help="executable consuming/emitting JSONL")
            entry.add_argument("--timeout", type=float, default=30)

    conformance = commands.add_parser("parser", help="offline parser-vector validation and adapter execution")
    sub = conformance.add_subparsers(dest="parser_command", required=True)
    validate = sub.add_parser("validate", help="validate vector files only; no adapter or endpoint")
    validate.add_argument("--model", default=DEFAULT_MODEL)
    validate.add_argument("--vectors", type=Path)
    adapter = sub.add_parser("run", help="run vectors through a framework-supplied adapter (no endpoint)")
    adapter.add_argument("--model", default=DEFAULT_MODEL)
    adapter.add_argument("--vectors", type=Path)
    adapter.add_argument("--adapter", required=True, help="executable command consuming/emitting JSONL")
    adapter.add_argument("--timeout", type=float, default=30.0, help="total adapter wall-clock seconds")
    renderer = commands.add_parser("renderer", help="offline checkpoint-golden token-id validation/parity")
    renderer_sub = renderer.add_subparsers(dest="renderer_command", required=True)
    for action in ("validate", "run"):
        entry = renderer_sub.add_parser(action)
        entry.add_argument("--model", default=DEFAULT_MODEL)
        entry.add_argument("--vectors", required=True, type=Path, help="provenance-pinned JSONL goldens supplied by the developer")
        if action == "run":
            entry.add_argument("--adapter", required=True)
            entry.add_argument("--timeout", type=float, default=30)
    engine = commands.add_parser("engine", help="offline frontend replay and request-bound observations")
    engine_sub = engine.add_subparsers(dest="engine_command", required=True)
    replay = engine_sub.add_parser("replay", help="diagnose client requests with a local source adapter")
    source = replay.add_mutually_exclusive_group(required=True)
    source.add_argument("--plan", type=Path)
    source.add_argument("--run-dir", type=Path)
    replay.add_argument("--gateway-evidence", type=Path)
    replay.add_argument("--adapter", required=True)
    replay.add_argument("--revision", required=True)
    replay.add_argument("--timeout", type=float, default=60)
    capture = engine_sub.add_parser("import", help="join sanitized engine events to final Fusion attempts")
    capture.add_argument("--run-dir", type=Path, required=True)
    capture.add_argument("--gateway-evidence", type=Path, required=True)
    capture.add_argument("--capture", type=Path, help="without a capture, list outstanding observation keys")
    capture.add_argument("--expect-cluster")
    gateway = commands.add_parser("gateway", help="import gateway evidence without network access")
    ingest = gateway.add_subparsers(dest="gateway_command", required=True).add_parser("import")
    ingest.add_argument("--run-dir", required=True, type=Path)
    ingest.add_argument("--fusion", type=Path, required=True, help="redacted Fusion attempt export")
    ingest.add_argument("--trace-header", choices=TRACE_HEADERS, default="x-trace-id")
    report = commands.add_parser("report", help="summarize receipt-bound v1 evidence offline")
    report.add_argument("--run-dir", required=True, type=Path)
    report.add_argument("--failure-dir", type=Path, help="write redacted developer handoffs to a new directory")
    report.add_argument("--format", choices=("json", "markdown"), default="json")
    report.add_argument("--gate", choices=("review", "e2e", "engineering", "acceptance"), default="review",
                        help="decide the review, selected external behavior, mandatory engineering rows or all obligations")
    for command in (report, plan):
        command.add_argument("--gateway-evidence", type=Path, help="normalized gateway evidence")
        command.add_argument("--epp-evidence", type=Path, help="optional llm-d EPP lifecycle export")
        command.add_argument("--rust-logs", type=Path, help="existing Rust Frontend completion logs in JSONL")
        command.add_argument("--thinking-verification", type=Path, help="saved thinking verification")
        command.add_argument("--expect-cluster", help="check each forwarded attempt against this cluster")
        command.add_argument("--engine-evidence", type=Path)
        command.add_argument("--observations", type=Path, help="recompute from original standalone measurements")
        command.add_argument("--deployment-evidence", type=Path, help="bound before/after deployment snapshots")
        command.add_argument("--platform-evidence", type=Path, help="trace, usage and finish reason corroboration")
    for command in (ingest, report, replay, capture):
        command.add_argument("--out", type=Path, help="also write a new file, never replace saved evidence")
    comparison = commands.add_parser("compare", help="compare two endpoint reports offline without sending requests")
    comparison.add_argument("--baseline", required=True, type=Path)
    comparison.add_argument("--candidate", required=True, type=Path)
    comparison.add_argument("--scope", choices=("all", "candidate"), default="all", help="candidate compares only retested case ids; other baseline cases stay not_retested")
    return root


def _review(args, run, gate):
    return review(run, args.gateway_evidence, args.thinking_verification, args.expect_cluster,
                  engine=args.engine_evidence, observations=args.observations, deployment=args.deployment_evidence,
                  platform=args.platform_evidence, gate=gate, epp=args.epp_evidence, rust_logs=args.rust_logs)


def _retest_source(args, service):
    if args.retest_from_review:
        if not args.run_dir:
            raise ConfigError("arguments_invalid", "--retest-from-review requires --run-dir and the original evidence")
        saved = read_object(args.retest_from_review, "run-review.schema.json")
        run = read_run(args.run_dir)
        checked = _review(args, run, saved.get("gate", "review"))
        require(canonical_hash(saved) == canonical_hash(checked),
                "review does not agree with the supplied run and evidence")
        assessment = checked["acceptance"]
        if assessment["diagnostic"] and service:
            raise ConfigError("arguments_invalid", "synthetic reviews can only produce unbound diagnostic plans")
        return run.report, {"review_sha256": canonical_hash(checked),
                            "model_input_cases": ([] if checked["gate"] == "e2e"
                                                  else assessment["retest"]["model_input_cases"]),
                            "diagnostic": assessment["diagnostic"]}
    return load_report(args.failed_from), {}


def _selected_model(explicit: str | None, service: ServiceAccess | None) -> str:
    if service is None:
        return explicit or DEFAULT_MODEL
    selected = check_key(service.model_family)
    if (explicit is not None and explicit != selected) or not (workspace_root() / "profiles" / f"{selected}.yaml").is_file():
        raise ConfigError("model_mismatch", "target must select a registered, matching model contract")
    return selected


def _saved_plan(args, service: ServiceAccess) -> dict:
    if args.model is not None or args.select is not None or getattr(args, "repeat", None) is not None or getattr(args, "timeout", None) is not None:
        raise ConfigError("plan_override_invalid", "--plan cannot be combined with model/select/repeat/timeout overrides")
    plan = load_plan(args.plan)
    verify_plan(plan, service)
    check_output_budget(plan, args.max_output_tokens, require_hard=args.require_hard_output_budget)
    if args.max_requests is not None and args.max_requests > plan["execution"]["max_requests"]:
        raise ConfigError("plan_override_invalid", "request ceiling cannot exceed the reviewed plan")
    return plan


def _items_view(plan: dict) -> dict:
    """The requirement-row menu: what the official document asks, and what can fail it."""
    rows = []
    for item in plan.get("items", []):
        rows.append({key: item[key] for key in
                     ("id", "revision", "group", "mandatory", "entry", "coverage", "stage", "source",
                      "requirement", "official_result", "method", "gap_reason", "witnesses", "selected_witnesses")})
        rows[-1].update({key: item[key] for key in ("aggregate_of", "conflicts") if key in item})
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["coverage"]] = counts.get(row["coverage"], 0) + 1
    return {"schema_version": SCHEMA_VERSION, "kind": "requirement_items", "status": "ready", "endpoint_requests": 0,
            "model": plan["model"], "documents": plan.get("documents", []), "coverage_counts": dict(sorted(counts.items())),
            "items": rows,
            "warning": "Requirement rows only. A row without a selected witness is not evidence and cannot pass."}


def _items_summary_rows(plan: dict) -> list[str]:
    lines = ["", "Requirement items:"]
    for item in plan.get("items", []):
        selected = len(item.get("selected_witnesses") or [])
        total = len(item.get("witnesses") or [])
        marker = "required" if item["mandatory"] else "optional"
        lines.append(f"- {item['id']} | {item['group']}/{marker} | {item['coverage']} | "
                     f"witnesses {selected}/{total} | {item['source']}")
    return lines


def _summary(plan: dict) -> str:
    c = plan["contract"]
    lines = [f"Model: {plan['model']} ({plan['profile_status']})",
             f"Contract: {c['vendor']}/{c['release']} @ {c['revision']} | {c['protocol']} | {c['sha256']}",
             f"Cases: {len(plan['cases'])}; requests: {plan['request_budget']}; planned output tokens: {plan['max_output_tokens_budget']}",
             f"Repeat: {plan['repeat']}; concurrency: {plan['concurrency']}; retries: {plan['retries']}",
             "Target-bound executable plan." if plan["executable"] else "Not executable: bind a target and resolve unknown requirements.",
             f"Request ceiling: {plan['execution']['max_requests']}; opt-in cases: {len(plan['opt_in_cases'])}",
             "No endpoint traffic generated.", ""]
    budget = plan["output_budget"]
    lines.append(f"Output budget: {budget['explicit_tokens']} explicit + {budget['default_tokens']} estimated from defaults")
    ceiling = plan["execution"].get("max_output_tokens")
    lines.append(f"Output ceiling: {ceiling if ceiling is not None else 'unspecified'}")
    if plan["execution"].get("require_hard_output_budget"):
        lines.append("Explicit output caps required for all requests.")
    if names := plan["selection"]["requested_items"]:
        lines.append(f"Requested requirements ({len(names)}): " + ", ".join(names))
    if budget["default_cases"]:
        lines.append("Server default, no explicit output limit: " + ", ".join(budget["default_cases"]))
    if plan["retest"]:
        lines.append(f"Retest baseline repeat: {plan['retest']['baseline_repeat']}; repeat changed: {plan['retest']['repeat_changed']}")
        lines.append(plan["retest"]["warning"])
    for case in plan["cases"]:
        applicability = "blocked: " + ", ".join(case["missing_requirements"]) if case["missing_requirements"] else "applicable"
        opt_in = "; requires --allow-opt-in" if "opt_in" in case["tags"] else ""
        lines.append(f"- {case['id']} | {case['planned_requests']} requests | {applicability}{opt_in}")
        lines.append(f"  {case['title']} [{case['role']}/{case['stage']}; {case['obligation']}; {case['determinism']}]")
        lines.append(f"  {case['file']}:{case['line']} | components: {', '.join(case['likely_components'])}")
        lines.append("  knowledge: " + ", ".join(case["knowledge"]))
    if plan.get("items"):
        lines.extend(_items_summary_rows(plan))
    return "\n".join(lines) + "\n"


@contract_reads()
def main(argv: Sequence[str] | None = None) -> int:
    command, secret, execution_started = "cli", "", False
    try:
        args = parser().parse_args(argv)
        command = args.command + (" " + args.parser_command if args.command == "parser" else " " + args.renderer_command if args.command == "renderer" else "")
        if args.command in {"parser", "renderer"}:
            key = {"parser": "parse", "renderer": "render"}[args.command]
            bindings = load_profile(args.model)["contract"]["components"]
            if key not in bindings:
                raise ConfigError("component_boundary_unknown", f"{key} is not registered for {args.model}")
            if key == "parse" and not args.vectors:
                args.vectors = safe_path(workspace_root(), bindings[key])
        if args.command == "contracts":
            output = contract_catalog()
            validate_contract(output, "contract-catalog.schema.json")
        elif args.command == "parser":
            output = validate_vectors(args.vectors) if args.parser_command == "validate" else run_adapter(args.vectors, args.adapter, timeout=args.timeout)
            output["contract"] = identity(args.model)
            validate_contract(output, "parser-report.schema.json")
        elif args.command == "renderer":
            output = run_renderer(args.vectors, getattr(args, "adapter", None), getattr(args, "timeout", 30))
            output["contract"] = identity(args.model)
            validate_contract(output, "renderer-report.schema.json")
        elif args.command == "engine":
            if args.engine_command == "replay":
                from .engine_replay import replay
                output = replay(directory=args.run_dir, plan_path=args.plan, gateway=args.gateway_evidence,
                                adapter=args.adapter, revision=args.revision, timeout=args.timeout)
                validate_contract(output, "engine-replay.schema.json")
            else:
                from .engine_evidence import import_engine
                output = import_engine(read_run(args.run_dir), args.gateway_evidence, args.capture, args.expect_cluster)
            if args.out:
                with args.out.open("x", encoding="utf-8") as destination:
                    destination.write(json_text(output))
        elif args.command in {"gateway", "report"}:
            run = read_run(args.run_dir)
            if args.command == "gateway":
                output = import_fusion(run, args.fusion, args.trace_header)
                text = json_text(output)
            else:
                output = _review(args, run, args.gate)
                if args.failure_dir:
                    from .failure_bundle import export_failures
                    if args.out and (args.out.exists() or args.out.resolve().is_relative_to(args.failure_dir.resolve())):
                        raise ConfigError("arguments_invalid", "use a fresh report path outside the failure directory")
                    export_failures(run, output, args.failure_dir)
                text = markdown(output) if args.format == "markdown" else json_text(output)
            if args.out:
                with args.out.open("x", encoding="utf-8") as destination:
                    destination.write(text)
            print(text, end="")
            return exit_code(output)
        elif args.command == "compare":
            output = compare(load_report(args.baseline), load_report(args.candidate), scope=args.scope)
            validate_contract(output, "comparison.schema.json")
        elif args.command == "lint":
            output = lint_cases(model=args.model, files=args.file, ids=args.id)
            validate_contract(output, "lint.schema.json")
        elif args.command == "items":
            if args.items_command == "verify-thinking":
                output = verify_thinking(args.run_dir, args.observations, engine=args.engine_evidence,
                                         gateway=args.gateway_evidence)
                validate_contract(output, "thinking-verification.schema.json")
            elif args.items_command == "entry":
                service = ServiceAccess.load(args.service_access) if args.service_access else None
                model = _selected_model(args.model, service)
                output, _ = render_entry(model, ["item:" + value for value in args.item], service,
                                         baseline=args.baseline, parameter_source=args.parameter_source)
                validate_contract(output, "item-entry.schema.json")
            else:
                output = validate_requirements(args.model)
                validate_contract(output, "requirement-lint.schema.json")
        elif args.command == "suite":
            if args.suite_command == "list":
                output = {"schema_version": SCHEMA_VERSION, "kind": "official_suite_catalog", "status": "ready",
                          "endpoint_requests": 0, "suites": suite_rows(args.model, args.baseline), "model": args.model,
                          "warning": "Official suites run from their own checkout and own their traffic; "
                                     "this repository only reads their counts."}
                validate_contract(output, "official-suite-catalog.schema.json")
            else:
                service = ServiceAccess.load(args.service_access)
                execution_started = args.execute
                output = run_suite(args.suite, checkout=args.checkout, service=service,
                                   execute=args.execute, python=args.python,
                                   extra=args.extra, timeout=args.timeout,
                                   endpoint_only=args.endpoint_only, baseline=args.baseline,
                                   collect_only=args.collect_only, focus=args.focus, k3_workers=args.k3_workers)
                validate_contract(output, "official-suite.schema.json")
                if args.out:
                    args.out.write_text(json_text(output), encoding="utf-8")
        elif args.command == "component":
            if args.component_command == "list":
                output = {"schema_version": SCHEMA_VERSION, "kind": "component_catalog", "status": "ready",
                          "endpoint_requests": 0, "boundaries": describe_components(args.model), "model": args.model,
                          "warning": "Offline component boundaries only; endpoint behaviour needs a run."}
                validate_contract(output, "component-catalog.schema.json")
            else:
                output = run_component(args.boundary, args.vectors, getattr(args, "adapter", None),
                                       getattr(args, "timeout", 30), model=args.model)
                validate_contract(output, "component-report.schema.json")
        elif args.command == "plan":
            service = ServiceAccess.load(args.service_access) if args.service_access else None
            model = _selected_model(args.model, service)
            retest = None
            if not args.retest_from_review and any((args.run_dir, args.gateway_evidence, args.engine_evidence,
                                                   args.thinking_verification, args.observations, args.expect_cluster,
                                                   args.deployment_evidence, args.platform_evidence,
                                                   args.rust_logs, args.epp_evidence)):
                raise ConfigError("arguments_invalid", "plan evidence options require --retest-from-review")
            if args.failed_from or args.retest_from_review:
                if args.select or args.filter or args.exclude:
                    raise ConfigError("arguments_invalid", "retest plans cannot be combined with select/filter/exclude")
                previous, details = _retest_source(args, service)
                if previous["model"] != model or (previous.get("contract") and previous["contract"] != identity(model)):
                    raise ConfigError("model_mismatch", "failed report model differs; do not silently migrate test specifications")
                if args.repeat is None:
                    raise ConfigError("retest_repeat_required", "review baseline repeat and supply --repeat explicitly; no plan generated",
                                      expected={"baseline_repeat": previous["repeat"]}, path=["repeat"])
                if previous.get("stop_reason") or previous["status"] in {"service_invalid", "execution_invalid"}:
                    raise ConfigError("retest_service_stopped", "resolve the service or execution stop before selecting a new plan",
                                      actual={"stop_reason": previous.get("stop_reason"),
                                              "failed": sorted({u["id"] for u in previous["results"] if u["status"] == "failed"}),
                                              "not_run": sorted({u["id"] for u in previous["results"] if u["status"] == "not_run"})})
                args.select = sorted(set(failed_ids(previous)) | set(details.get("model_input_cases", [])))
                if not args.select:
                    raise ConfigError("retest_empty", "no failed or unfinished cases to replan; collect any missing evidence separately")
                known_ids = {case["id"] for case in load_cases(model=model)}
                if not set(args.select) <= known_ids:
                    raise ConfigError("retest_case_unknown", "report references case ids absent from the current catalog; review before replanning")
                retest = {**details, "baseline_report_sha256": canonical_hash(previous), "baseline_repeat": previous["repeat"],
                          "repeat_changed": args.repeat != previous["repeat"], "case_ids": args.select,
                          "baseline_units": sum(row["id"] in args.select for row in previous["results"]),
                          "warning": "New plan, not permission or retry. Review remaining budget. Different repeat/spec/coverage is not comparable; use compare --scope candidate only for explicit subset retests."}
            plan = create_plan(model=model, selectors=args.select, filters=args.filter, excludes=args.exclude, repeat=args.repeat if args.repeat is not None else 1,
                               service=service, max_requests=args.max_requests, max_output_tokens=args.max_output_tokens,
                               require_hard_output_budget=args.require_hard_output_budget,
                               timeout=args.timeout, retest=retest)
            if args.format == "catalog":
                output = catalog_view(plan)
                validate_contract(output, "catalog.schema.json")
                text = json_text(output)
            elif args.format == "items":
                output = _items_view(plan)
                validate_contract(output, "requirement-catalog.schema.json")
                text = json_text(output)
            else:
                text = _summary(plan) if args.format == "summary" else json_text(plan)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(text, encoding="utf-8")
            print(text, end="")
            return 0
        elif args.command == "run":
            if not args.execute:
                raise ConfigError("execute_ack_required", "run sends endpoint traffic; add --execute")
            access = ServiceAccess.load(args.service_access)
            secret = access.credential()
            if args.plan:
                plan = _saved_plan(args, access)
            else:
                plan = create_plan(model=_selected_model(args.model, access), selectors=args.select,
                                   max_output_tokens=args.max_output_tokens,
                                   require_hard_output_budget=args.require_hard_output_budget,
                                   repeat=args.repeat if args.repeat is not None else 1,
                                   service=access, max_requests=args.max_requests if args.max_requests is not None else 32,
                                   timeout=args.timeout if args.timeout is not None else 120)
            ceiling = args.max_requests if args.max_requests is not None else plan["execution"]["max_requests"]
            execution_started = True
            supplied = [load_suite_report(path) for path in args.suite_report]
            output = run_plan(plan, access, max_requests=ceiling, max_output_tokens=args.max_output_tokens,
                              timeout=plan["execution"]["timeout_seconds"],
                              allow_opt_in=args.allow_opt_in, suite_reports=supplied)
        elif args.command == "doctor":
            if args.max_requests is not None and args.max_requests < 0:
                raise ConfigError("request_budget_invalid", "max_requests must be nonnegative")
            if args.plan:
                if not args.service_access:
                    raise ConfigError("plan_target_required", "doctor --plan requires --service-access")
                access = ServiceAccess.load(args.service_access)
                secret = access.credential()
                plan = _saved_plan(args, access)
            else:
                access = ServiceAccess.load(args.service_access) if args.service_access else None
                plan = create_plan(model=_selected_model(args.model, access), selectors=args.select, service=access,
                                   max_output_tokens=args.max_output_tokens,
                                   require_hard_output_budget=args.require_hard_output_budget,
                                   max_requests=args.max_requests if args.max_requests is not None else 32)
                if access:
                    secret = access.credential()
            ceiling = args.max_requests if args.max_requests is not None else plan["execution"]["max_requests"]
            if args.service_access and plan["request_budget"] and not secret:
                raise ConfigError("credential_missing", f"set {access.api_key_env}")
            unsupported = [{"id": case["id"], "missing_requirements": case["missing_requirements"]}
                           for case in plan["cases"] if case["missing_requirements"]]
            problems = []
            if unsupported:
                problems.append(issue("selected_cases_unsupported", "selected cases are not applicable", actual=unsupported))
            if plan["request_budget"] > ceiling:
                problems.append(issue("request_budget_exceeds_ceiling", "plan exceeds request ceiling", expected=ceiling, actual=plan["request_budget"]))
            output = {"schema_version": SCHEMA_VERSION, "kind": "doctor", "status": "blocked" if problems else "passed", "model": plan["model"],
                      "case_count": len(plan["cases"]), "planned_requests": plan["request_budget"], "max_requests": ceiling,
                      "max_output_tokens_budget": plan["max_output_tokens_budget"],
                      "max_output_tokens": (args.max_output_tokens if args.max_output_tokens is not None
                                            else plan["execution"].get("max_output_tokens")),
                      "output_budget": plan["output_budget"],
                      "require_hard_output_budget": (args.require_hard_output_budget or
                                                     plan["execution"].get("require_hard_output_budget", False)),
                      "unsupported": unsupported, "problems": problems, "endpoint_probe": False,
                      "access_checked": args.service_access is not None, "plan_sha256": plan["plan_sha256"]}
            validate_contract(output, "doctor.schema.json")
        else:
            raise ConfigError("command_invalid", "unsupported command")
    except ConfigError as exc:
        # Output-contract errors can occur after HTTP; never claim zero traffic.
        count = None if execution_started and exc.code == "output_contract_invalid" else 0
        output = error_result(command, exc.code, str(exc), endpoint_requests=count,
                              path=exc.path, expected=exc.expected, actual=exc.actual)
    except (OSError, ValueError) as exc:
        output = error_result(command, "local_io_invalid", f"{type(exc).__name__}: {exc}",
                              endpoint_requests=None if execution_started else 0)
    except Exception as exc:
        output = error_result(command, "runner_error", f"{type(exc).__name__}: {exc}",
                              endpoint_requests=None if execution_started else 0)
    output = redact(output, secret)
    if output.get("kind") == "error":
        try:
            validate_contract(output, "error.schema.json")
        except Exception:
            # A broken local schema must not turn an error into missing stdout.
            output = error_result(command, "output_contract_invalid", "cannot validate error result with local schemas",
                                  endpoint_requests=output["endpoint_requests"])
    print(json_text(output), end="")
    return exit_code(output)
