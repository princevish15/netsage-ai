"""
app.py
NetSage AI — Streamlit Operations Dashboard.

Workflow (per the system flowchart):
  select case -> run checker.py -> (checker or LLM) -> structured JSON diagnosis
  -> display to operator -> Approve & Deploy / Edit Commands / Reject
  -> write decision to docs/audit_log.csv (source of truth) and refresh
     docs/model_audit_log.md (human-readable summary)

NOTE: This dashboard never executes CLI commands against real or simulated
equipment. "Approve & Deploy" only RECORDS the operator's approval decision —
actual deployment into Packet Tracer / real gear is a separate, manual step
performed by the human operator, by design (HITL safety gate).
"""

import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.append(str(Path(__file__).parent))
from engine import diagnose_case, Diagnosis  # noqa: E402

BASE_DIR = Path(__file__).parent.parent
CASES_CSV = BASE_DIR / "data" / "cases.csv"
AUDIT_CSV = BASE_DIR / "docs" / "audit_log.csv"
AUDIT_MD = BASE_DIR / "docs" / "model_audit_log.md"

st.set_page_config(page_title="NetSage AI", page_icon="🛰️", layout="wide")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------
@st.cache_data
def load_cases() -> pd.DataFrame:
    return pd.read_csv(CASES_CSV)


def ensure_audit_csv():
    if not AUDIT_CSV.exists():
        AUDIT_CSV.parent.mkdir(parents=True, exist_ok=True)
        with open(AUDIT_CSV, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "timestamp", "case_id", "root_cause", "osi_layer", "confidence",
                "source", "decision", "final_commands", "operator_note",
                "matches_expected_fault",
            ])


def log_decision(case_row: pd.Series, diagnosis: Diagnosis, decision: str,
                  final_commands: str, operator_note: str):
    ensure_audit_csv()
    matches_expected = str(diagnosis.root_cause).lower() in str(case_row["expected_fault"]).lower() \
        or str(case_row["expected_fault"]).lower() in str(diagnosis.root_cause).lower()
    with open(AUDIT_CSV, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            datetime.now(timezone.utc).isoformat(),
            case_row["case_id"],
            diagnosis.root_cause,
            diagnosis.osi_layer,
            diagnosis.confidence,
            diagnosis.source,
            decision,
            final_commands,
            operator_note,
            matches_expected,
        ])
    refresh_audit_markdown()


def refresh_audit_markdown():
    """Regenerate docs/model_audit_log.md summary from audit_log.csv."""
    if not AUDIT_CSV.exists():
        return
    df = pd.read_csv(AUDIT_CSV)
    if df.empty:
        return

    total = len(df)
    accepted = (df["decision"] == "Approve & Deploy").sum()
    edited = (df["decision"] == "Edit Commands").sum()
    rejected = (df["decision"] == "Reject").sum()
    agreement_rate = round(100 * df["matches_expected_fault"].mean(), 1)

    lines = [
        "# NetSage AI — Model Audit Log",
        "",
        f"_Last updated: {datetime.now(timezone.utc).isoformat()}_",
        "",
        "## Summary Metrics",
        "",
        f"- Total diagnoses reviewed: **{total}**",
        f"- Approved & Deployed: **{accepted}**",
        f"- Edited by operator: **{edited}**",
        f"- Rejected (false positive): **{rejected}**",
        f"- Agreement rate (AI diagnosis vs. expected_fault): **{agreement_rate}%**",
        "",
        "## Decision Log",
        "",
        "| Timestamp | Case | Root Cause | Confidence | Source | Decision | Matches Expected |",
        "|---|---|---|---|---|---|---|",
    ]
    for _, row in df.sort_values("timestamp", ascending=False).iterrows():
        lines.append(
            f"| {row['timestamp']} | {row['case_id']} | {row['root_cause']} | "
            f"{row['confidence']} | {row['source']} | {row['decision']} | "
            f"{row['matches_expected_fault']} |"
        )
    AUDIT_MD.write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------------------
# Sidebar — case selection (this is the panel behind the "☰" / collapse icon
# on mobile widths; Streamlit renders it natively, no custom code needed)
# ---------------------------------------------------------------------------
cases_df = load_cases()

with st.sidebar:
    st.title("🛰️ NetSage AI")
    st.caption("Automated Network Diagnostic Platform")
    st.divider()

    severity_filter = st.multiselect(
        "Filter by severity", options=sorted(cases_df["severity"].unique()),
        default=list(cases_df["severity"].unique()),
    )
    layer_filter = st.multiselect(
        "Filter by OSI layer", options=sorted(cases_df["osi_layer"].unique()),
        default=list(cases_df["osi_layer"].unique()),
    )

    filtered_df = cases_df[
        cases_df["severity"].isin(severity_filter) & cases_df["osi_layer"].isin(layer_filter)
    ]

    case_id = st.selectbox(
        "Select Case ID",
        options=filtered_df["case_id"].tolist(),
        help="Cases loaded from data/cases.csv",
    )

    use_llm = st.toggle(
        "Use LLM inference (Claude)", value=True,
        help="If off, only the deterministic rule checker runs. "
             "Requires ANTHROPIC_API_KEY to be set when on.",
    )

    st.divider()
    st.caption(f"Dataset: {len(cases_df)} cases loaded")


# ---------------------------------------------------------------------------
# Main panel
# ---------------------------------------------------------------------------
st.title("Operations Dashboard")

tab_diagnose, tab_metrics = st.tabs(["🔍 Diagnose Case", "📊 Audit Metrics"])

with tab_diagnose:
    case_row = cases_df[cases_df["case_id"] == case_id].iloc[0]

    col_left, col_right = st.columns([1, 1])

    with col_left:
        st.subheader(f"Case {case_id}")
        st.markdown(f"**Symptom:** {case_row['symptom']}")
        st.markdown(f"**Topology Note:** {case_row['topology_note']}")
        st.markdown(f"**Severity:** {case_row['severity']}  |  **OSI Layer:** {case_row['osi_layer']}  |  **Concept:** {case_row['concept_tag']}")
        st.code(case_row["show_outputs"], language="text")

        run_clicked = st.button("▶ Run Diagnostic", type="primary", use_container_width=True)

    with col_right:
        st.subheader("Diagnostic Result")

        if run_clicked:
            with st.spinner("Running deterministic checker + LLM inference..."):
                diagnosis = diagnose_case(
                    symptom=case_row["symptom"],
                    topology_note=case_row["topology_note"],
                    show_outputs=case_row["show_outputs"],
                    use_llm=use_llm,
                )
            st.session_state["current_diagnosis"] = diagnosis.to_dict()
            st.session_state["current_case_id"] = case_id

        diagnosis_dict = st.session_state.get("current_diagnosis")
        shown_for_case = st.session_state.get("current_case_id")

        if diagnosis_dict and shown_for_case == case_id:
            source_badge = {"deterministic": "🟦 Rule Engine", "llm": "🟩 LLM", "hybrid": "🟨 Hybrid"}.get(
                diagnosis_dict["source"], diagnosis_dict["source"]
            )
            st.markdown(f"**Source:** {source_badge}")
            st.metric("Confidence", f"{diagnosis_dict['confidence']*100:.0f}%")
            st.markdown(f"**Root Cause:** {diagnosis_dict['root_cause']}")
            st.markdown(f"**OSI Layer:** {diagnosis_dict['osi_layer']}")
            st.markdown(f"**Evidence:** {diagnosis_dict['evidence']}")
            st.markdown(f"**Next Verification Command:** `{diagnosis_dict['next_command']}`")

            st.markdown("**Proposed Fix Steps:**")
            editable_commands = st.text_area(
                "Review and edit the CLI remediation before approving",
                value="\n".join(diagnosis_dict["fix_steps"]),
                height=150,
                key=f"edit_area_{case_id}",
            )

            expected_match = str(diagnosis_dict["root_cause"]).lower() in str(case_row["expected_fault"]).lower() \
                or str(case_row["expected_fault"]).lower() in str(diagnosis_dict["root_cause"]).lower()
            if expected_match:
                st.success(f"✅ Matches dataset expected_fault: {case_row['expected_fault']}")
            else:
                st.warning(f"⚠️ Differs from dataset expected_fault: {case_row['expected_fault']}")

            st.divider()
            st.markdown("### Human-in-the-Loop Decision Gate")
            operator_note = st.text_input("Operator note (optional)", key=f"note_{case_id}")

            c1, c2, c3 = st.columns(3)
            with c1:
                if st.button("✅ Approve & Deploy", use_container_width=True):
                    log_decision(case_row, Diagnosis(**diagnosis_dict), "Approve & Deploy",
                                 editable_commands, operator_note)
                    st.success("Approval logged. Deployment recorded in audit log.")
            with c2:
                if st.button("✏️ Edit Commands", use_container_width=True):
                    log_decision(case_row, Diagnosis(**diagnosis_dict), "Edit Commands",
                                 editable_commands, operator_note)
                    st.info("Edited commands logged for audit review.")
            with c3:
                if st.button("❌ Reject", use_container_width=True):
                    log_decision(case_row, Diagnosis(**diagnosis_dict), "Reject",
                                 editable_commands, operator_note)
                    st.error("Diagnosis rejected and flagged as a possible false positive.")
        else:
            st.info("Click **Run Diagnostic** to generate a diagnosis for this case.")

with tab_metrics:
    st.subheader("Audit & Accuracy Metrics")
    if AUDIT_CSV.exists():
        audit_df = pd.read_csv(AUDIT_CSV)
        if not audit_df.empty:
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Total Reviewed", len(audit_df))
            m1.metric("Approved", int((audit_df["decision"] == "Approve & Deploy").sum()))
            m2.metric("Edited", int((audit_df["decision"] == "Edit Commands").sum()))
            m3.metric("Rejected", int((audit_df["decision"] == "Reject").sum()))
            m4.metric("Agreement Rate", f"{100*audit_df['matches_expected_fault'].mean():.1f}%")

            st.markdown("#### Decisions Over Time")
            st.dataframe(audit_df.sort_values("timestamp", ascending=False), use_container_width=True)

            st.markdown("#### Cases by Source")
            st.bar_chart(audit_df["source"].value_counts())
        else:
            st.info("No decisions logged yet. Diagnose and act on a case first.")
    else:
        st.info("No audit log yet. Diagnose and act on a case first.")

    st.divider()
    if st.button("📄 View raw model_audit_log.md"):
        if AUDIT_MD.exists():
            st.code(AUDIT_MD.read_text(encoding="utf-8"), language="markdown")
        else:
            st.warning("model_audit_log.md has not been generated yet.")
