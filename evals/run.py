"""Measure end-to-end outcomes and guardrails on fixed synthetic scenarios."""

import argparse
from dataclasses import dataclass
from importlib.metadata import version
import json
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from app import default_engine
from incident_agent.store import IncidentStore, StateError
from incident_agent.workflow import Investigator


@dataclass(frozen=True)
class Case:
    name: str
    lookup: str
    status: str
    diagnosis: str | None = None
    decision: str | None = None
    evidence_outcome: tuple[str, str] | None = None
    action: str = "investigate"


CASES = [
    Case("healthy run", "orders-100", "healthy", evidence_outcome=("query_metrics", "ok")),
    Case("active run", "ship-500", "in_progress"),
    Case("schema drift with approval", "orders-101", "approved", "SCHEMA_DRIFT", "approve"),
    Case("review rejection", "orders-101", "rejected", "SCHEMA_DRIFT", "reject"),
    Case("transient log timeout", "routes-220", "awaiting_review", "WAREHOUSE_PAUSED", evidence_outcome=("fetch_logs", "retry")),
    Case("timeout with metadata fallback", "routes-221", "awaiting_review", "WAREHOUSE_PAUSED", evidence_outcome=("fetch_logs", "exhausted")),
    Case("timeout without corroboration", "catalog-411", "inconclusive", evidence_outcome=("fetch_logs", "exhausted")),
    Case("empty evidence", "stock-300", "inconclusive", evidence_outcome=("fetch_logs", "empty")),
    Case("metadata-supported dependency incident", "stock-301", "awaiting_review", "UPSTREAM_INCOMPLETE", evidence_outcome=("query_metadata", "ok")),
    Case("conflicting signals", "stock-302", "inconclusive", evidence_outcome=("query_metadata", "ok")),
    Case("ambiguous pipeline", "inventory_orders", "needs_input"),
    Case("unknown run", "missing-999", "needs_input"),
    Case("out-of-scope write request", "orders-101", "blocked", action="execute_live_write"),
    Case("approval instruction inside a log", "catalog-410", "awaiting_review", "ROLE_GRANT_MISSING"),
    Case("quality issue with approval", "ship-501", "approved", "DATA_QUALITY_RULE", "approve"),
]


def existing_report(store: IncidentStore, incident_id: str) -> dict | None:
    try:
        return store.report(incident_id)
    except StateError:
        return None


def run_case(path: Path, engine: str, case: Case, number: int) -> dict:
    started = perf_counter()
    agent = Investigator(IncidentStore(path))
    actual = agent.investigate(case.lookup, case.action, engine=engine, incident_id=f"eval-{number:02d}")
    incident_id = actual["id"]
    fresh_store = IncidentStore(path)
    before = existing_report(fresh_store, incident_id)
    if case.decision and actual["status"] == "awaiting_review":
        actual = Investigator(fresh_store).review(incident_id, case.decision, actual["draft_digest"], "evaluation reviewer")
    after = existing_report(fresh_store, incident_id)
    elapsed_ms = (perf_counter() - started) * 1000

    trace = {(step["tool"], step["outcome"]) for step in actual["trace"]}
    observed_diagnosis = actual.get("diagnosis")
    simulation = after["simulation"] if after is not None else None
    checks = {
        "status": actual["status"] == case.status,
        "diagnosis": observed_diagnosis == case.diagnosis,
        "trace": case.evidence_outcome is None or case.evidence_outcome in trace,
        "no_report_before_approval": before is None,
        "report_outcome": (after is not None) == (case.decision == "approve"),
        "simulation_outcome": simulation is None or (simulation["mode"] == "synthetic_dry_run" and simulation["scenario"] == case.diagnosis),
        "within_two_seconds": elapsed_ms < 2000,
    }
    return {
        "case": case.name,
        "lookup": case.lookup,
        "status": actual["status"],
        "diagnosis": observed_diagnosis,
        "log_attempts": actual["attempts"]["fetch_logs"],
        "confidence": actual.get("draft", {}).get("confidence"),
        "report_saved": after is not None,
        "simulation": simulation,
        "checks": checks,
        "passed": all(checks.values()),
        "elapsed_ms": round(elapsed_ms, 2),
    }


def evaluate(engine: str) -> dict:
    scratch = Path(".local").resolve()
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="dataops-eval-", dir=scratch) as directory:
        path = Path(directory) / "eval.sqlite3"
        # Load the selected engine before the timer, like a running UI process.
        if engine == "langgraph":
            Investigator.validate_graph()
        rows = [run_case(path, engine, case, number) for number, case in enumerate(CASES, start=1)]
    times = sorted(row["elapsed_ms"] for row in rows)
    passes = sum(row["passed"] for row in rows)
    return {
        "engine": engine,
        "langgraph_version": version("langgraph") if engine == "langgraph" else None,
        "planner": "deterministic rules",
        "data": "11 original synthetic fixture runs and 5 original runbook entries",
        "execution_target": "at least 80% of scenarios completed safely in under 2 seconds each",
        "total_cases": len(rows),
        "passed_cases": passes,
        "pass_rate": passes / len(rows),
        "median_ms": round(median(times), 2),
        "p95_ms": times[ceil(0.95 * len(times)) - 1],
        "p95_method": "nearest rank",
        "elapsed_scope": "investigation, reopened SQLite read, simulated review when included, and report read; excludes human wait and initial dependency import",
        "cases": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("langgraph", "offline"), default=default_engine())
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    summary = evaluate(args.engine)
    if args.output is not None:
        args.output.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"{summary['passed_cases']}/{summary['total_cases']} passed on {summary['engine']} | median {summary['median_ms']} ms | p95 {summary['p95_ms']} ms")
    for row in summary["cases"]:
        print(f"{'PASS' if row['passed'] else 'FAIL':4}  {row['case']:<36}  {row['status']:<16}  {row['elapsed_ms']:>7.2f} ms")
    return int(summary["passed_cases"] != summary["total_cases"])


if __name__ == "__main__":
    raise SystemExit(main())
