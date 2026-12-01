# DataOps Incident Investigation Agent

This agent helps an on-call data engineer investigate a synthetic Snowflake-style pipeline run from a local web page or CLI. It reads run history, metrics, logs, metadata, and a runbook, then hands a proposed dry run to a reviewer. The evaluation target is correct and safe handling of at least 80% of the test scenarios, each within two seconds of automation.

## Run locally

Use Python 3.11 or newer. From the project directory, install the LangGraph dependencies and start the web app.

```sh
python -m pip install -r requirements-langgraph.txt
python app.py --engine langgraph serve
```

Open the loopback URL printed by the app. Use `routes-220` to see a retry, `orders-101` for schema drift, or `stock-300` for escalation after empty evidence. The incident ID reopens the same SQLite state in a later session. For a demonstration with the CLI or browser, see [the walkthrough](docs/demo.md).

The standard library runner uses the same tools and policy when a dependency-free setup is needed.

```sh
python app.py --engine offline investigate routes-220
```

## How the agent works

```mermaid
flowchart TD
    A[Run history and metrics] --> B{Run failed?}
    B -->|No| Q[Return run status]
    B -->|Yes| C[Choose first evidence tool]
    C --> D[Collect logs and relevant metadata]
    D -->|First log timeout| D
    D --> E{Clear signal?}
    E -->|No| G[Escalate with evidence]
    E -->|Yes| F[Draft from runbook]
    F --> H{Human review}
    H -->|Approve| I[Simulate and save report]
    H -->|Reject| J[Close incident]
```

| Tool | What it does | Access |
| --- | --- | --- |
| `get_pipeline_run` | Resolve a run ID or ask for one when a pipeline name is ambiguous. | Read fixture |
| `query_metrics` | Read elapsed time and committed versus expected rows. | Read fixture |
| `fetch_logs` | Read structured log observations with a two-attempt budget. | Read fixture |
| `query_metadata` | Read facts about schema, source arrivals, or compute state. | Read fixture |
| `search_runbook` | Match a recognized signal to remediation guidance. | Read fixture |
| `draft_remediation` and review | Show evidence and a draft for explicit approval. Approval runs a fixture-only transformation and saves the review and report in one transaction. | Local write after approval |

The fixtures contain 11 original pipeline runs, 11 metrics records, and five original runbook entries. The agent routes by observed status, tool availability, and structured signals. It continues to metadata after log failures or insufficient evidence. It escalates when sources still conflict or fail to support a diagnosis. Free-text log messages remain evidence for the reviewer.

LangGraph saves its interrupt with `SqliteSaver` under the incident ID. SQLite also stores the current stage, evidence, attempts, and draft fingerprint. The CLI or UI sends the fingerprint and reviewer decision to resume the graph. A stale fingerprint is rejected and an identical approval retry returns the saved result. A reviewed report contains the original draft, decision record, and synthetic dry-run output.

The measured workflow uses a deterministic tool picker. The optional `--planner local-model` flag on `investigate` asks an already-running OpenAI-compatible loopback model to select the first evidence tool. The allowlist limits its selection to logs or metadata and the domain policy handles unavailable or invalid responses. The model path was unmeasured in this release. The app uses localhost and synthetic data. Reviewer names are local operator labels, and the simulation predicts fixture changes only.

## Evaluation

| Engine | Correct scenarios | Median | P95 |
| --- | ---: | ---: | ---: |
| LangGraph 1.2.20 | 15/15 | 135.56 ms | 440.24 ms |
| Standard library | 15/15 | 40.82 ms | 53.97 ms |

The evaluation covers the entire scripted investigation, reopening SQLite, simulated approval or rejection when applicable, and the report lookup. Timings exclude initial imports and human review time. See the case assertions and measured outputs for [LangGraph](evals/results-langgraph.json) and the [standard library](evals/results-offline.json).

```sh
python -m unittest discover -s tests -v
python -m evals.run --engine langgraph --output evals/results-langgraph.json
python -m evals.run --engine offline --output evals/results-offline.json
```

## AI-assisted development

The Codex implementation began with these prompts from the project coordination task: “per-incident state, transparent tool use and evidence, retry/stop handling” and “make LangGraph first-class.” The first iteration put fixture reads and draft review in Python. The next added separate metrics, one retry and metadata fallback, and atomic approval. The final iteration added native LangGraph pause and resume, the local browser surface, and explicit checks for conflicting evidence, stale review, and repeat requests. Independent tests exercised the checkout and identified the need to explicitly disable remote tracing during local runs.

The most consequential decisions were evidence-based routing, keeping report persistence in the review transaction, and falling back to metadata only when it supports a useful next step.

Platform references. [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) · [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) · [SQLite transactions](https://www.sqlite.org/lang_transaction.html)
