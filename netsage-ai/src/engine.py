"""
engine.py
Orchestrator for NetSage AI. Combines the deterministic checker (checker.py)
with LLM-based reasoning (Anthropic Claude) to produce a single structured
JSON diagnostic object per case.

Design principle: the deterministic checker ALWAYS runs first. Its findings
are passed into the LLM prompt as grounding context, so the model is not
reasoning in a vacuum — it either confirms/refines the rule-based finding or,
if no rule matched, performs full semantic diagnosis from the raw show output.

No remediation command produced by this module is ever executed automatically.
Every output is routed through the Human-in-the-Loop gate in app.py.
"""

from __future__ import annotations
import json
import os
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

from checker import run_checker, CheckResult

BASE_DIR = Path(__file__).parent.parent
PROMPT_PATH = BASE_DIR / "prompts" / "diagnose_prompt.md"
CONFIG_PATH = BASE_DIR / "data" / "system_config.json"


@dataclass
class Diagnosis:
    root_cause: str
    osi_layer: str
    confidence: float
    evidence: str
    next_command: str
    fix_steps: list
    source: str  # "deterministic" or "llm" or "hybrid"

    def to_dict(self):
        return asdict(self)


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_prompt_template() -> str:
    with open(PROMPT_PATH, "r", encoding="utf-8") as f:
        return f.read()


def _build_prompt(symptom: str, topology_note: str, show_outputs: str,
                   checker_result: CheckResult) -> str:
    template = load_prompt_template()
    checker_summary = (
        f"{checker_result.fault_type} (rule: {checker_result.matched_rule})"
        if checker_result.status == "ERRORS_DETECTED"
        else "No deterministic rule matched — reason from raw evidence."
    )
    prompt = template.split("## Task")[0] + "## Task\n" + template.split("## Task")[1]
    prompt = prompt.replace("{{symptom}}", symptom)
    prompt = prompt.replace("{{topology_note}}", topology_note)
    prompt = prompt.replace("{{show_outputs}}", show_outputs)
    prompt = prompt.replace("{{checker_findings}}", checker_summary)
    return prompt


def _extract_json(text: str) -> dict:
    """Strip markdown fences if present and parse JSON robustly."""
    cleaned = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    # In case the model wraps output in extra prose, grab the first {...} block
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        cleaned = match.group(0)
    return json.loads(cleaned)


def _call_llm(prompt: str, config: dict) -> dict:
    """
    Calls the Anthropic API. Requires ANTHROPIC_API_KEY to be set in the
    environment. Raises RuntimeError with a clear message if not configured,
    so the caller can gracefully fall back to deterministic-only mode.
    """
    try:
        import anthropic
    except ImportError as e:
        raise RuntimeError(
            "The 'anthropic' package is not installed. Run: pip install anthropic"
        ) from e

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Export it in your shell or add it "
            "to a .env file before running LLM-assisted diagnosis."
        )

    client = anthropic.Anthropic(api_key=api_key)
    model_cfg = config.get("model", {})
    response = client.messages.create(
        model=model_cfg.get("model_name", "claude-sonnet-4-5"),
        max_tokens=model_cfg.get("max_tokens", 1000),
        temperature=model_cfg.get("temperature", 0.0),
        messages=[{"role": "user", "content": prompt}],
    )
    text_blocks = [block.text for block in response.content if block.type == "text"]
    raw_text = "\n".join(text_blocks)
    return _extract_json(raw_text)


def diagnose_case(symptom: str, topology_note: str, show_outputs: str,
                   use_llm: bool = True) -> Diagnosis:
    """
    Main entry point. Runs the deterministic checker, then (optionally)
    escalates to the LLM for semantic reasoning and cross-validation.
    """
    config = load_config()
    checker_result = run_checker(show_outputs, topology_note)

    if not use_llm:
        return _diagnosis_from_checker_only(checker_result)

    prompt = _build_prompt(symptom, topology_note, show_outputs, checker_result)

    try:
        llm_output = _call_llm(prompt, config)
        source = "hybrid" if checker_result.status == "ERRORS_DETECTED" else "llm"
        return Diagnosis(
            root_cause=llm_output.get("root_cause", "Unknown"),
            osi_layer=llm_output.get("osi_layer", checker_result.osi_layer or "Unknown"),
            confidence=float(llm_output.get("confidence", 0.5)),
            evidence=llm_output.get("evidence", checker_result.evidence or ""),
            next_command=llm_output.get("next_command", checker_result.suggested_next_command or ""),
            fix_steps=llm_output.get("fix_steps", checker_result.suggested_fix_steps or []),
            source=source,
        )
    except Exception as exc:
        # Graceful degradation: if the LLM call fails for any reason
        # (no API key, network issue, malformed JSON), fall back to the
        # deterministic checker result rather than crashing the dashboard.
        diagnosis = _diagnosis_from_checker_only(checker_result)
        diagnosis.evidence += f" [LLM fallback triggered: {exc}]"
        return diagnosis


def _diagnosis_from_checker_only(checker_result: CheckResult) -> Diagnosis:
    if checker_result.status == "ERRORS_DETECTED":
        return Diagnosis(
            root_cause=checker_result.fault_type,
            osi_layer=checker_result.osi_layer or "Unknown",
            confidence=0.75,  # deterministic matches get a solid but not perfect default
            evidence=checker_result.evidence or "",
            next_command=checker_result.suggested_next_command or "",
            fix_steps=checker_result.suggested_fix_steps or [],
            source="deterministic",
        )
    return Diagnosis(
        root_cause="No deterministic rule matched — manual review required",
        osi_layer="Unknown",
        confidence=0.2,
        evidence="No known fault signature found in show_outputs.",
        next_command="show tech-support",
        fix_steps=[],
        source="deterministic",
    )


if __name__ == "__main__":
    # Example run against NET-001 without requiring an API key
    result = diagnose_case(
        symptom="PC1 cannot reach Server1 in VLAN 30",
        topology_note="PC1 on Fa0/1 (VLAN 10); Gateway on Router Sub-interface Gi0/0.10",
        show_outputs="GigabitEthernet0/0.10 is administratively down, line protocol is down",
        use_llm=False,
    )
    print(json.dumps(result.to_dict(), indent=2))
