# NetSage AI — Automated Network Diagnostic Platform

An AI + rule-based troubleshooting assistant for Cisco-style lab networks
(Packet Tracer scenarios), with a mandatory Human-in-the-Loop (HITL)
approval gate before any remediation is "deployed."

## Architecture

```
netsage-ai/
├── data/
│   ├── cases.csv            # 30 structured test cases
│   └── system_config.json   # thresholds, model name, execution params
├── prompts/
│   └── diagnose_prompt.md   # few-shot prompt template + strict JSON schema
├── src/
│   ├── checker.py           # deterministic regex rule engine (no LLM)
│   ├── engine.py            # orchestrator: checker -> LLM -> merged JSON
│   └── app.py                # Streamlit HITL operations dashboard
├── docs/
│   ├── model_audit_log.md   # human-readable audit summary (auto-generated)
│   └── audit_log.csv         # raw decision log (auto-generated, source of truth)
├── requirements.txt
└── README.md
```

## How it works

1. Operator opens the dashboard and picks a case from the sidebar (`cases.csv`).
2. `checker.py` runs first — fast, deterministic, zero-cost regex matching
   against known fault signatures (interface down, DHCP exhaustion, ACL
   blocks, VLAN/trunk issues, OSPF timer mismatches, etc.).
3. `engine.py` builds a grounded prompt (including the checker's findings as
   context) and calls Claude via the Anthropic API for semantic reasoning —
   producing a strict JSON object: `root_cause`, `osi_layer`, `confidence`,
   `evidence`, `next_command`, `fix_steps`.
4. The dashboard displays the diagnosis. **Nothing is executed automatically.**
   The operator reviews the evidence, can edit the proposed CLI commands, and
   must explicitly choose: **Approve & Deploy**, **Edit Commands**, or
   **Reject**.
5. Every decision is appended to `docs/audit_log.csv` and
   `docs/model_audit_log.md` is regenerated with updated agreement-rate
   metrics, so you can track model accuracy over time and where it needed
   human correction.

## Setup

```bash
cd netsage-ai
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

To enable LLM-assisted diagnosis, set your Anthropic API key:

```bash
export ANTHROPIC_API_KEY="sk-ant-..."     # macOS/Linux
setx ANTHROPIC_API_KEY "sk-ant-..."       # Windows (new shell needed after)
```

Without an API key, the dashboard still works fully in **deterministic-only
mode** — toggle "Use LLM inference" off in the sidebar, or the app will
automatically fall back to the rule-engine result if the API call fails.

## Run the dashboard

```bash
streamlit run src/app.py
```

Streamlit will open `http://localhost:8501`. On narrow/mobile viewports the
case-selection sidebar collapses behind the "☰" (three-line) menu icon in
the top-left corner — tap it to open the case picker, severity/layer
filters, and the LLM toggle.

## Testing the rule engine standalone

```bash
python3 src/checker.py
```

This runs every case in `data/cases.csv` through the deterministic checker
and prints a coverage report (currently ~27/30 cases are caught by regex
alone; the rest correctly fall through to LLM-assisted reasoning — this is
intentional and demonstrates the hybrid design).

## Extending

- **Add more cases:** append rows to `data/cases.csv` following the existing
  schema (`case_id, symptom, topology_note, show_outputs, expected_fault,
  osi_layer, concept_tag, severity`).
- **Add more deterministic rules:** append to the `RULES` list in
  `src/checker.py` — each rule is `(name, compiled_regex, fault_type,
  osi_layer, next_command, fix_steps)`.
- **Tune the prompt:** edit `prompts/diagnose_prompt.md`. The few-shot
  examples there directly shape the model's JSON output quality — add more
  examples if you extend the fault taxonomy (e.g. new wireless or IPv6
  scenarios).
