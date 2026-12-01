from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import default_engine
from incident_agent.store import IncidentStore, StateError
from incident_agent.workflow import Investigator


class ReviewTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(".local").resolve()
        scratch.mkdir(exist_ok=True)
        self.temp = TemporaryDirectory(prefix="incident-test-", dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "incidents.sqlite3"
        self.store = IncidentStore(self.path)
        self.agent = Investigator(self.store)

    def test_stale_draft_cannot_be_approved(self):
        state = self.agent.investigate("orders-101")
        with self.assertRaises(StateError):
            self.agent.review(state["id"], "approve", "wrong digest", "reviewer")
        self.assertEqual(self.store.get(state["id"])["status"], "awaiting_review")
        with self.assertRaises(StateError):
            self.store.report(state["id"])

    def test_simulation_failure_rolls_back_and_can_retry(self):
        state = self.agent.investigate("orders-101")
        review = (state["id"], "approve", state["draft_digest"], "reviewer")
        with patch("incident_agent.store.simulate", side_effect=OSError("fixture error")):
            with self.assertRaises(OSError):
                self.agent.review(*review)
        self.assertEqual(self.store.get(state["id"]), state)
        with self.assertRaises(StateError):
            self.store.report(state["id"])
        self.assertEqual(self.agent.review(*review)["status"], "approved")

    def test_duplicate_review_is_idempotent(self):
        pending = self.agent.investigate("orders-101")
        review = (pending["id"], "approve", pending["draft_digest"], "reviewer")
        approved = self.agent.review(*review)
        with patch("incident_agent.store.simulate", side_effect=AssertionError("duplicate run")):
            self.assertEqual(self.agent.review(*review), approved)
        with self.assertRaises(StateError):
            self.agent.review(pending["id"], "reject", pending["draft_digest"], "reviewer")

    def test_resume_from_last_saved_stage(self):
        began = self.store.begin("routes-220", "investigate", "offline", "rules")
        one_step = self.agent.step(began)
        self.assertEqual(one_step["stage"], "query_metrics")
        resumed = Investigator(IncidentStore(self.path)).resume(one_step["id"])
        self.assertEqual(resumed["status"], "awaiting_review")
        self.assertEqual(resumed["attempts"]["fetch_logs"], 2)
        self.assertEqual(sum(event["tool"] == "get_pipeline_run" for event in resumed["trace"]), 1)

    @unittest.skipUnless(default_engine() == "langgraph", "LangGraph dependencies unavailable")
    def test_langgraph_native_interrupt_then_review_after_reopen(self):
        began = self.agent.investigate("routes-220", engine="langgraph")
        reopened = Investigator(IncidentStore(self.path))
        with reopened.graph_context() as graph:
            snapshot = graph.get_state(reopened.graph_config(began["id"]))
            self.assertEqual(snapshot.next, ("human_review",))
            self.assertTrue(snapshot.tasks[0].interrupts)
        with self.assertRaises(StateError):
            reopened.store.report(began["id"])
        result = reopened.review(began["id"], "approve", began["draft_digest"], "reviewer")
        self.assertEqual(result["status"], "approved")
        self.assertEqual(reopened.store.report(began["id"])["simulation"]["outcome"]["preview"], "AVAILABLE")

    @unittest.skipUnless(default_engine() == "langgraph", "LangGraph dependencies unavailable")
    def test_recover_review_if_process_stops_between_checkpoints(self):
        state = self.store.begin("orders-101", "investigate", "langgraph", "rules")
        while state["stage"] != "done":
            state = self.agent.step(state)
        self.assertEqual(state["status"], "awaiting_review")
        review = self.agent.review(state["id"], "reject", state["draft_digest"], "reviewer")
        self.assertEqual(review["status"], "rejected")
        with self.assertRaises(StateError):
            self.store.report(state["id"])


if __name__ == "__main__":
    unittest.main()
