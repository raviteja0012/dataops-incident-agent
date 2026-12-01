"""Optimistic SQLite checkpoints and transactional, reviewed reports."""

from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from .simulation import simulate


class StateError(Exception):
    """An invalid or conflicting incident state operation."""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def encode(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest_draft(incident_id: str, draft: dict) -> str:
    return sha256(encode({"incident_id": incident_id, "draft": draft}).encode()).hexdigest()


class IncidentStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, state_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reports (
                    incident_id TEXT PRIMARY KEY REFERENCES incidents(id), report_json TEXT NOT NULL
                );
                """
            )

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(self.path, timeout=3)
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def begin(self, lookup: str, action: str, engine: str, planner: str, incident_id: str | None = None) -> dict:
        incident_id = incident_id or uuid4().hex[:12]
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{2,63}", incident_id):
            raise StateError("Use 3 to 64 letters, digits, hyphens or underscores as an incident ID.")
        if not 1 <= len(lookup) <= 128 or len(action) > 128:
            raise StateError("Enter a run ID or pipeline name with 1 to 128 characters.")
        state = {
            "id": incident_id,
            "revision": 0,
            "created_at": utc_now(),
            "lookup": lookup,
            "action": action,
            "engine": engine,
            "planner": planner,
            "stage": "get_pipeline_run",
            "status": "investigating",
            "evidence": [],
            "trace": [],
            "attempts": {"fetch_logs": 0},
        }
        try:
            with self.connection() as connection:
                connection.execute("INSERT INTO incidents VALUES (?, ?, ?)", (incident_id, 0, encode(state)))
        except sqlite3.IntegrityError as error:
            raise StateError(f"Incident {incident_id} already exists. Show or resume that incident.") from error
        return state

    @staticmethod
    def _get(connection, incident_id: str) -> dict:
        row = connection.execute("SELECT state_json FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if row is None:
            raise StateError(f"Incident {incident_id} was not found.")
        return json.loads(row[0])

    def get(self, incident_id: str) -> dict:
        with self.connection() as connection:
            return self._get(connection, incident_id)

    @staticmethod
    def _save(connection, state: dict) -> dict:
        revision = state["revision"]
        updated = {**state, "revision": revision + 1}
        cursor = connection.execute(
            "UPDATE incidents SET revision = ?, state_json = ? WHERE id = ? AND revision = ?",
            (updated["revision"], encode(updated), updated["id"], revision),
        )
        if cursor.rowcount != 1:
            raise StateError("Incident changed in another process. Reload the latest checkpoint.")
        return updated

    def checkpoint(self, state: dict) -> dict:
        with self.connection() as connection:
            return self._save(connection, state)

    @staticmethod
    def validate_review(state: dict, decision: str, digest: str, reviewer: str) -> tuple[str, str]:
        reviewer = reviewer.strip()
        if not 1 <= len(reviewer) <= 80 or not reviewer.isprintable():
            raise StateError("Enter a reviewer name with 1 to 80 printable characters.")
        if decision not in {"approve", "reject"}:
            raise StateError("The review decision must be approve or reject.")
        result_status = "approved" if decision == "approve" else "rejected"
        draft = state.get("draft")
        if not draft or digest != state.get("draft_digest") or digest != digest_draft(state["id"], draft):
            raise StateError("The draft fingerprint differs. Reload the incident before reviewing.")
        previous_review = state.get("review")
        if state["status"] == result_status and previous_review["reviewer"] == reviewer:
            return reviewer, result_status
        if state["status"] != "awaiting_review":
            raise StateError("This incident is not awaiting a review.")
        return reviewer, result_status

    def review(self, incident_id: str, decision: str, digest: str, reviewer: str) -> dict:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            state = self._get(connection, incident_id)
            reviewer, result_status = self.validate_review(state, decision, digest, reviewer)
            if state["status"] == result_status:
                return state

            review = {"reviewer": reviewer, "decision": decision, "reviewed_at": utc_now(), "draft_digest": digest}
            if decision == "approve":
                draft = state["draft"]
                report = {
                    "incident_id": incident_id,
                    "draft": draft,
                    "review": review,
                    "simulation": simulate(draft["diagnosis"]),
                }
                connection.execute("INSERT INTO reports VALUES (?, ?)", (incident_id, encode(report)))
            state["review"] = review
            state["status"] = result_status
            state["message"] = (
                "Synthetic dry run completed and the reviewed report was saved."
                if decision == "approve"
                else "Review declined. The incident is closed."
            )
            state["trace"].append({"tool": "review", "outcome": decision, "detail": state["message"]})
            return self._save(connection, state)

    def report(self, incident_id: str) -> dict:
        with self.connection() as connection:
            row = connection.execute("SELECT report_json FROM reports WHERE incident_id = ?", (incident_id,)).fetchone()
        if row is None:
            raise StateError(f"No approved report is saved for {incident_id}.")
        return json.loads(row[0])
