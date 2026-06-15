"""
Agent-layer SAP firewall + NIST-cluster tests (agent/pipeline audit fixes).

Covers the two integrity-critical corrections:
  - the test-split firewall requires BOTH Gate 2 AND Gate 3 (not Gate 2 alone)
  - the NIST-cluster definition is shared and tolerant of framework-name variants
"""

from __future__ import annotations

import pytest

from src.agents.base import (
    SAPViolationError,
    assert_confirmatory_gates_approved,
    assert_exploratory_artifacts,
    assert_hypotheses_unlocked,
    both_nist_cluster,
    is_nist_cluster_framework,
)
from src.agents.p1_strm_nlp.agent import P1StrmNlpAgent
from src.state import initial_state


def _state_with_gates(**decisions):
    st = initial_state(run_id="fw-test")
    st["gate_status"] = {g: {"decision": d} for g, d in decisions.items()}
    return st


# ── two-gate firewall ─────────────────────────────────────────────────────────


def test_confirmatory_requires_both_gates():
    # Neither gate → violation.
    with pytest.raises(SAPViolationError, match="Gate 2"):
        assert_confirmatory_gates_approved(_state_with_gates())
    # Gate 2 only → still a violation (Gate 3 missing) — the key fix.
    with pytest.raises(SAPViolationError, match="Gate 3"):
        assert_confirmatory_gates_approved(_state_with_gates(gate_2="approved"))
    # Gate 3 only → violation (Gate 2 missing).
    with pytest.raises(SAPViolationError, match="Gate 2"):
        assert_confirmatory_gates_approved(_state_with_gates(gate_3="approved"))
    # Both approved → no raise.
    assert_confirmatory_gates_approved(_state_with_gates(gate_2="approved", gate_3="approved")) is None


def test_research_agent_blocks_confirmatory_with_gate2_only():
    # A protected research agent dispatched into the confirmatory phase with only
    # Gate 2 must be blocked by the firewall (SAP violation), not reach run_confirmatory.
    agent = P1StrmNlpAgent()
    st = _state_with_gates(gate_2="approved")
    st["phase"] = "phase_2"
    with pytest.raises(SAPViolationError):
        agent(st)


def test_research_agent_passes_firewall_with_both_gates():
    # With both gates approved the firewall lets it through to run_confirmatory,
    # which is still a Phase-1 stub (NotImplementedError) — proving dispatch occurred.
    agent = P1StrmNlpAgent()
    st = _state_with_gates(gate_2="approved", gate_3="approved")
    st["phase"] = "phase_2"
    st["current_hypothesis_id"] = "H1.1"
    with pytest.raises(NotImplementedError):
        agent(st)


# ── NIST cluster (shared, variant-tolerant) ───────────────────────────────────


@pytest.mark.parametrize("fw", [
    "NIST 800-53", "NIST SP 800-53 R5", "NIST-800-53", "nist 800 53",
    "NIST CSF", "NIST CSF 2.0",
    "NIST 800-171", "NIST 800-171 R3",
])
def test_is_nist_cluster_accepts_variants(fw):
    assert is_nist_cluster_framework(fw) is True


@pytest.mark.parametrize("fw", ["ISO 27001", "PCI DSS", "CIS v8", "NIST AI RMF", ""])
def test_is_nist_cluster_rejects_non_cluster(fw):
    assert is_nist_cluster_framework(fw) is False


def test_both_nist_cluster():
    assert both_nist_cluster("NIST 800-53", "NIST CSF") is True
    assert both_nist_cluster("NIST 800-53", "ISO 27001") is False


# ── EXP_ artifact enforcement (#20) ───────────────────────────────────────────


def test_exploratory_artifacts_require_exp_prefix():
    # Conforming names (incl. full paths) pass.
    assert_exploratory_artifacts(["EXP_P1_similarity.parquet",
                                  "analysis/01-exploratory/EXP_P2_graph.graphml"]) is None
    assert_exploratory_artifacts([]) is None
    # Any non-EXP_ artifact is an integrity violation.
    with pytest.raises(SAPViolationError, match="EXP_"):
        assert_exploratory_artifacts(["P1_results.parquet"])
    with pytest.raises(SAPViolationError, match="EXP_"):
        assert_exploratory_artifacts(["EXP_ok.parquet", "leaked_findings.parquet"])


# ── hypothesis lock after Gate 2 (#21) ────────────────────────────────────────


def test_hypotheses_unlocked_before_gate2():
    assert_hypotheses_unlocked(_state_with_gates()) is None              # no gate_2
    assert_hypotheses_unlocked(_state_with_gates(gate_2="rejected")) is None  # not locked
    assert_hypotheses_unlocked(_state_with_gates(gate_2="deferred")) is None


def test_hypotheses_locked_after_gate2_approval():
    with pytest.raises(SAPViolationError, match="locked"):
        assert_hypotheses_unlocked(_state_with_gates(gate_2="approved"))
