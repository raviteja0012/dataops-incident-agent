"""Read-only fixture tools and an optional local planner."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


FIXTURES = Path(__file__).resolve().parent.parent / "data" / "fixtures.json"
LOGS = "fetch_logs"
METADATA = "query_metadata"
READ_TOOLS = (LOGS, METADATA)


class FixtureTools:
    def __init__(self, path: Path = FIXTURES):
        fixture = json.loads(path.read_text(encoding="utf-8"))
        self.runs = {run["id"]: run for run in fixture["runs"]}
        self.runbook = {entry["code"]: entry for entry in fixture["runbook"]}
        self.metrics = fixture["metrics"]

    def get_pipeline_run(self, lookup: str) -> list[dict]:
        if lookup in self.runs:
            return [self._run_header(self.runs[lookup])]
        return [self._run_header(run) for run in self.runs.values() if run["pipeline"] == lookup]

    @staticmethod
    def _run_header(run: dict) -> dict:
        return {field: run[field] for field in ("id", "pipeline", "domain", "status", "started_at")}

    def fetch_logs(self, run_id: str, attempt: int) -> list[dict]:
        run = self.runs[run_id]
        if attempt <= run.get("log_timeouts", 0):
            raise TimeoutError("Synthetic log service timed out.")
        return run["logs"]

    def query_metadata(self, run_id: str) -> list[dict]:
        return self.runs[run_id]["metadata"]

    def query_metrics(self, run_id: str) -> dict:
        return self.metrics.get(run_id, {})

    def search_runbook(self, code: str) -> dict | None:
        return self.runbook.get(code)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None


class LocalModelPlanner:
    """Suggest the first synthetic evidence read through a loopback model API."""

    def __init__(self):
        base_url = os.environ.get("INCIDENT_LOCAL_MODEL_URL", "http://127.0.0.1:11434/v1")
        host = urlsplit(base_url)
        if (
            host.scheme != "http"
            or host.hostname not in {"127.0.0.1", "localhost", "::1"}
            or host.username is not None
            or host.password is not None
            or host.query
            or host.fragment
        ):
            raise ValueError("The local model URL must be a loopback HTTP URL without credentials.")
        self.endpoint = base_url.rstrip("/") + "/chat/completions"
        self.model = os.environ.get("INCIDENT_LOCAL_MODEL", "").strip()
        if not self.model:
            raise ValueError("Set INCIDENT_LOCAL_MODEL to a model already installed on your computer.")
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def __call__(self, run: dict) -> str:
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": 40,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        'Choose the first read-only diagnostic tool. Return only JSON in the form '
                        '{"tool":"fetch_logs"} or {"tool":"query_metadata"}. Logs contain task '
                        'errors. Metadata contains upstream, schema and compute snapshots.'
                    ),
                },
                {"role": "user", "content": json.dumps({"domain": run["domain"], "status": run["status"]})},
            ],
        }
        request = Request(self.endpoint, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        with self.opener.open(request, timeout=5) as response:
            result = json.loads(response.read(65536))
        selection = json.loads(result["choices"][0]["message"]["content"])
        if set(selection) != {"tool"} or selection["tool"] not in READ_TOOLS:
            raise ValueError("The planner did not choose an available read-only tool.")
        return selection["tool"]
