# DataOps incident demo

## Browser walkthrough

1. Run `python app.py --engine langgraph serve` and open the URL in the terminal.
2. Start `routes-220`. Point out the elapsed time and committed rows in the dashboard. In **Tool activity**, show the first timeout and the successful second log read.
3. Trace the warehouse diagnosis to its log and `RB-02`. The draft stays pending while the operator reads the evidence and proposed actions.
4. Enter a reviewer name and choose **Approve dry run**. Compare `PAUSED` and `AVAILABLE` in the simulated result. Reopen the incident by ID to show that review and the report survived page reload.
5. Run `stock-300`. Show the empty log and metadata reads and the escalation. If time permits, run `orders-101`, reject its draft, and show the closed state.

## CLI walkthrough

```sh
python app.py --engine langgraph --db .local/demo.sqlite3 investigate routes-220 --incident-id demo-retry
python app.py --db .local/demo.sqlite3 show demo-retry
python app.py --db .local/demo.sqlite3 review demo-retry approve --draft DRAFT_FINGERPRINT --reviewer "Demo reviewer"
python app.py --db .local/demo.sqlite3 report demo-retry
python app.py --engine langgraph --db .local/demo.sqlite3 investigate stock-300 --incident-id demo-missing
```

Copy `DRAFT_FINGERPRINT` from the `show` output. Choose a new database path or incident IDs when repeating these commands.

## Recording outline

| Time | Show | Narration |
| --- | --- | --- |
| 0:00–0:30 | Local UI and run selector | An on-call engineer has to connect run status, failed-step evidence, and a safe next step. This project brings that workflow into one incident. |
| 0:30–1:05 | Tool trace for `routes-220` | The agent reads run state and metrics, then logs. The first attempt times out. The second returns a signal linked to a runbook. |
| 1:05–1:55 | Draft and explicit approval | LangGraph pauses at review and persists the incident. Approval runs a simulation and stores an audit record in SQLite. |
| 1:55–2:25 | `stock-300` escalation | When logs and metadata supply insufficient evidence, the agent hands the incident to the run owner. |
| 2:25–3:00 | Evaluation and development | Discuss the actual test outcomes and how Codex helped implement and iterate on tool routing, review, retries, and evidence checks. |
