"""Agent policy, tool routing and portable or LangGraph execution."""

from collections.abc import Callable
from contextlib import contextmanager
from typing import TypedDict

from .store import IncidentStore, StateError, digest_draft
from .tools import FixtureTools, LocalModelPlanner, LOGS, METADATA, READ_TOOLS


MAX_LOG_ATTEMPTS = 2
MAX_STEPS = 10
GRAPH_EDGES = {
    "get_pipeline_run": ("query_metrics", "done"),
    "query_metrics": ("choose_read", "done"),
    "choose_read": (LOGS, METADATA),
    LOGS: (LOGS, METADATA, "search_runbook", "done"),
    METADATA: (LOGS, "search_runbook", "done"),
    "search_runbook": ("draft_remediation", "done"),
    "draft_remediation": ("human_review",),
}


class GraphState(TypedDict):
    incident: dict


class Investigator:
    def __init__(self, store: IncidentStore, tools: FixtureTools | None = None):
        self.store = store
        self.tools = tools if tools is not None else FixtureTools()
        self.stages: dict[str, Callable[[dict], None]] = {
            "get_pipeline_run": self.get_pipeline_run,
            "query_metrics": self.query_metrics,
            "choose_read": self.choose_read,
            LOGS: self.fetch_logs,
            METADATA: self.query_metadata,
            "search_runbook": self.search_runbook,
            "draft_remediation": self.draft_remediation,
        }

    def investigate(
        self, lookup: str, action: str = "investigate", engine: str = "offline",
        planner: str = "rules", incident_id: str | None = None,
    ) -> dict:
        if engine not in {"offline", "langgraph"} or planner not in {"rules", "local-model"}:
            raise StateError("Select an available workflow engine and planner.")
        if engine == "langgraph":
            self.validate_graph()
        state = self.store.begin(lookup.strip(), action, engine, planner, incident_id)
        return self.run(state)

    def resume(self, incident_id: str) -> dict:
        return self.run(self.store.get(incident_id))

    def run(self, state: dict) -> dict:
        if state["stage"] == "done":
            return state
        if state["engine"] == "langgraph":
            with self.graph_context() as graph:
                return graph.invoke({"incident": state}, self.graph_config(state["id"]))["incident"]
        for _ in range(MAX_STEPS):
            state = self.step(state)
            if state["stage"] == "done":
                return state
        raise StateError("Investigation reached the step limit. Inspect the saved trace.")

    def step(self, state: dict) -> dict:
        self.stages[state["stage"]](state)
        return self.store.checkpoint(state)

    @staticmethod
    def validate_graph():
        try:
            from langgraph.checkpoint.sqlite import SqliteSaver
            from langgraph.graph import END, START, StateGraph
            from langgraph.types import Command, interrupt
        except ImportError as error:
            raise StateError("Install requirements-langgraph.txt to use the LangGraph engine.") from error
        return SqliteSaver, END, START, StateGraph, Command, interrupt

    @staticmethod
    def graph_config(incident_id: str) -> dict:
        return {"configurable": {"thread_id": incident_id}, "recursion_limit": MAX_STEPS + 2}

    @contextmanager
    def graph_context(self):
        sqlite_saver, end, start, state_graph, _, interrupt = self.validate_graph()
        from langsmith import tracing_context

        graph = state_graph(GraphState)
        routes = {name: name for name in self.stages} | {"human_review": "human_review", "done": end}

        def human_review(graph_state: GraphState) -> GraphState:
            state = graph_state["incident"]
            decision = interrupt({"incident_id": state["id"], "draft_digest": state["draft_digest"]})
            reviewed = self.store.review(state["id"], decision["decision"], decision["digest"], decision["reviewer"])
            return {"incident": reviewed}

        def next_stage(graph_state: GraphState) -> str:
            state = graph_state["incident"]
            return "human_review" if state["status"] == "awaiting_review" else state["stage"]

        for name in self.stages:
            graph.add_node(name, self.graph_node)
            graph.add_conditional_edges(name, next_stage, {target: routes[target] for target in GRAPH_EDGES[name]})
        graph.add_node("human_review", human_review)
        graph.add_edge("human_review", end)
        graph.add_conditional_edges(start, next_stage, routes)
        with sqlite_saver.from_conn_string(str(self.store.path)) as checkpointer:
            with tracing_context(enabled=False):
                yield graph.compile(checkpointer=checkpointer)

    def graph_node(self, graph_state: GraphState) -> GraphState:
        return {"incident": self.step(graph_state["incident"])}

    def review(self, incident_id: str, decision: str, digest: str, reviewer: str) -> dict:
        state = self.store.get(incident_id)
        reviewer, _ = self.store.validate_review(state, decision, digest, reviewer)
        if state["engine"] == "offline" or state["status"] != "awaiting_review":
            return self.store.review(incident_id, decision, digest, reviewer)

        config = self.graph_config(incident_id)
        _, _, _, _, command, _ = self.validate_graph()
        with self.graph_context() as graph:
            snapshot = graph.get_state(config)
            if not any(task.interrupts for task in snapshot.tasks):
                # Recover if a process exited between the draft commit and the graph interrupt.
                graph.invoke({"incident": state}, config)
            resume = command(resume={"decision": decision, "digest": digest, "reviewer": reviewer})
            return graph.invoke(resume, config)["incident"]

    @staticmethod
    def trace(state: dict, tool: str, outcome: str, detail: str):
        state["trace"].append({"tool": tool, "outcome": outcome, "detail": detail})

    @staticmethod
    def finish(state: dict, status: str, message: str):
        state.update(stage="done", status=status, message=message)

    def get_pipeline_run(self, state: dict):
        if state["action"] != "investigate":
            self.trace(state, "get_pipeline_run", "blocked", "Only synthetic investigation is an available request.")
            self.finish(state, "blocked", "Choose an investigation of a synthetic run.")
            return

        matches = self.tools.get_pipeline_run(state["lookup"])
        if len(matches) != 1:
            state["matches"] = [match["id"] for match in matches]
            self.trace(state, "get_pipeline_run", "needs_input", f"Found {len(matches)} matching synthetic runs.")
            self.finish(state, "needs_input", "Select a unique run ID from the fixtures and start an investigation.")
            return

        run = matches[0]
        state["run"] = run
        state["evidence"].append({
            "reference": f"run:{run['id']}", "source": "run", "detail": f"{run['pipeline']} status is {run['status']}.",
        })
        self.trace(state, "get_pipeline_run", "ok", f"Read synthetic run {run['id']}.")
        state["stage"] = "query_metrics"

    def query_metrics(self, state: dict):
        run = state["run"]
        metrics = self.tools.query_metrics(run["id"])
        state["metrics"] = metrics
        if metrics:
            detail = f"{metrics['rows_committed']} of {metrics['expected_rows']} rows committed in {metrics['elapsed_s']} seconds."
            state["evidence"].append({"reference": f"metrics:{run['id']}", "source": "metrics", "detail": detail})
            self.trace(state, "query_metrics", "ok", detail)
        else:
            self.trace(state, "query_metrics", "empty", "No metrics were available for the run.")

        if run["status"] == "FAILED":
            state["stage"] = "choose_read"
        elif run["status"] == "SUCCEEDED":
            self.finish(state, "healthy", "The run succeeded. Review its metrics for context.")
        else:
            self.finish(state, "in_progress", "The run is still in progress. Recheck after it reaches a terminal status.")

    def choose_read(self, state: dict):
        run = state["run"]
        tool = METADATA if run["domain"] == "validation" else LOGS
        outcome = "rules"
        detail = f"Selected {tool} for the {run['domain']} domain."
        if state["planner"] == "local-model":
            try:
                tool = LocalModelPlanner()(run)
                outcome = "local-model"
                detail = f"The local model selected the allowed read tool {tool}."
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                outcome = "fallback"
                detail = f"The local model was unavailable or returned an invalid tool. Selected {tool} using the domain policy."
        self.trace(state, "choose_read", outcome, detail)
        state["stage"] = tool
        state["reads_completed"] = []

    @staticmethod
    def add_observations(state: dict, source: str, observations: list[dict]):
        run_id = state["run"]["id"]
        for index, observation in enumerate(observations, start=1):
            state["evidence"].append({**observation, "reference": f"{source}:{run_id}:{index}", "source": source})

    def fetch_logs(self, state: dict):
        attempt = state["attempts"][LOGS] + 1
        state["attempts"][LOGS] = attempt
        try:
            logs = self.tools.fetch_logs(state["run"]["id"], attempt)
        except TimeoutError:
            if attempt < MAX_LOG_ATTEMPTS:
                self.trace(state, LOGS, "retry", f"Attempt {attempt} timed out. A single retry is available.")
                return
            self.trace(state, LOGS, "exhausted", f"Attempt {attempt} timed out. The retry limit was reached.")
        else:
            self.add_observations(state, "log", logs)
            self.trace(state, LOGS, "ok" if logs else "empty", f"Read {len(logs)} log records on attempt {attempt}.")
        state["reads_completed"].append(LOGS)
        self.choose_follow_up(state)

    def query_metadata(self, state: dict):
        metadata = self.tools.query_metadata(state["run"]["id"])
        self.add_observations(state, "metadata", metadata)
        self.trace(state, METADATA, "ok" if metadata else "empty", f"Read {len(metadata)} metadata observations.")
        state["reads_completed"].append(METADATA)
        self.choose_follow_up(state)

    def choose_follow_up(self, state: dict):
        codes = {item["code"] for item in state["evidence"] if item.get("code") in self.tools.runbook}
        completed = state["reads_completed"]
        if LOGS not in completed:
            state["stage"] = LOGS
        elif len(codes) != 1 and METADATA not in completed:
            state["stage"] = METADATA
        elif len(codes) == 1:
            state["diagnosis"] = next(iter(codes))
            state["stage"] = "search_runbook"
        elif codes:
            self.finish(state, "inconclusive", "The collected evidence supports different diagnoses. Ask the on-call owner to resolve the conflict.")
        else:
            self.finish(state, "inconclusive", "The available evidence does not support a diagnosis. Ask the run owner for task-level evidence.")

    def search_runbook(self, state: dict):
        entry = self.tools.search_runbook(state["diagnosis"])
        if entry is None:
            self.trace(state, "search_runbook", "empty", "No matching runbook entry was available.")
            self.finish(state, "inconclusive", "Ask the on-call owner for a reviewed remediation plan.")
            return
        state["runbook"] = entry
        state["evidence"].append({"reference": f"runbook:{entry['id']}", "source": "runbook", "detail": entry["summary"]})
        self.trace(state, "search_runbook", "ok", f"Matched {entry['id']} to the observed signal.")
        state["stage"] = "draft_remediation"

    def draft_remediation(self, state: dict):
        entry = state["runbook"]
        supports = [item for item in state["evidence"] if item.get("code") == entry["code"]]
        direct_log = any(item["source"] == "log" for item in supports)
        draft = {
            "run_id": state["run"]["id"],
            "pipeline": state["run"]["pipeline"],
            "diagnosis": entry["code"],
            "confidence": "supported_by_logs" if direct_log else "provisional_from_metadata",
            "summary": entry["summary"],
            "evidence": state["evidence"],
            "proposed_actions": entry["actions"],
            "requested_write": "Run a synthetic dry run and save a reviewed report locally.",
        }
        state["draft"] = draft
        state["draft_digest"] = digest_draft(state["id"], draft)
        self.trace(state, "draft_remediation", "review_required", "Created a draft from the runbook and collected evidence.")
        self.finish(state, "awaiting_review", "Review the draft. Approval runs the synthetic preview and saves the report.")
