"""Local command line and browser entry points."""

import argparse
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

from incident_agent.store import IncidentStore, StateError
from incident_agent.workflow import Investigator


def default_engine() -> str:
    packages = ("langgraph", "langgraph.checkpoint.sqlite")
    try:
        return "langgraph" if all(importlib.util.find_spec(package) for package in packages) else "offline"
    except ModuleNotFoundError:
        return "offline"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Investigate a synthetic DataOps pipeline run.")
    result.add_argument("--db", type=Path, default=Path(".local/incidents.sqlite3"))
    result.add_argument("--engine", choices=("langgraph", "offline"), default=default_engine())
    result.add_argument("--json", action="store_true", help="Print structured JSON.")
    commands = result.add_subparsers(dest="command", required=True)
    commands.add_parser("scenarios", help="List available synthetic run IDs.")
    start = commands.add_parser("investigate", help="Start and run a new investigation.")
    start.add_argument("lookup", help="Exact synthetic run ID or pipeline name.")
    start.add_argument("--incident-id")
    start.add_argument("--action", default="investigate")
    start.add_argument("--planner", choices=("rules", "local-model"), default="rules")
    for name in ("resume", "show", "report"):
        commands.add_parser(name).add_argument("incident_id")
    review = commands.add_parser("review", help="Review the exact fingerprinted draft.")
    review.add_argument("incident_id")
    review.add_argument("decision", choices=("approve", "reject"))
    review.add_argument("--draft", required=True, help="Draft fingerprint from the investigation.")
    review.add_argument("--reviewer", required=True)
    serve = commands.add_parser("serve", help="Open a local browser UI.")
    serve.add_argument("--port", type=int, default=8765)
    return result


def print_incident(state: dict):
    print(f"Incident {state['id']}  /  {state['status']}  /  {state['engine']}")
    print(state.get("message", "Investigation is in progress."))
    if state.get("matches"):
        print("Candidate runs:", ", ".join(state["matches"]))
    print("\nTool activity")
    for event in state["trace"]:
        print(f"  {event['tool']} [{event['outcome']}]  {event['detail']}")
    if state.get("evidence"):
        print("\nEvidence")
        for item in state["evidence"]:
            print(f"  {item['reference']}  {item['detail']}")
    if state.get("draft"):
        draft = state["draft"]
        print(f"\nDraft  /  {draft['diagnosis']}  /  {draft['confidence']}")
        print(draft["summary"])
        for action in draft["proposed_actions"]:
            print(f"  - {action}")
        print(f"Draft fingerprint: {state['draft_digest']}")


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        store = IncidentStore(args.db)
        investigator = Investigator(store)
        if args.command == "serve":
            from incident_agent.web import serve

            serve(investigator, args.engine, args.port)
            return 0
        if args.command == "scenarios":
            result = [investigator.tools.get_pipeline_run(run_id)[0] for run_id in investigator.tools.runs]
            if not args.json:
                for run in result:
                    print(f"{run['id']:<13} {run['status']:<10} {run['pipeline']}")
                return 0
        elif args.command == "investigate":
            result = investigator.investigate(args.lookup, args.action, args.engine, args.planner, args.incident_id)
        elif args.command == "resume":
            result = investigator.resume(args.incident_id)
        elif args.command == "show":
            result = store.get(args.incident_id)
        elif args.command == "review":
            result = investigator.review(args.incident_id, args.decision, args.draft, args.reviewer)
        else:
            result = store.report(args.incident_id)
    except (OSError, StateError, sqlite3.Error) as error:
        print(error, file=sys.stderr)
        return 2

    if args.json or args.command == "report":
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print_incident(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
