"""
HC-GRC agent base types and contracts.

All Phase 1 research agents inherit from BaseResearchAgent or implement the
same __call__ signature. The contract is:

    agent(state: HCGRCState) -> dict[str, Any]

The return dict is a LangGraph partial state update — merged into HCGRCState
by the graph runtime. Agents must never mutate state in place.

PROTECTED agents (P1–P5, statistical-analyst, hypothesis-formalizer) have
PROTECTED = True. Agent Evolution may not modify their prompts autonomously.
Any modification requires Escalation approval (ADR-0015 §77).

Phase guard:
  - Exploratory phase: access train_ids + val_ids only
  - Confirmatory phase: access test_ids — only after BOTH Gate 2 (SAP lock) AND
    Gate 3 (EDA review) are approved. Gate 2 alone is a prerequisite, not
    sufficient — the data steward withholds the test split until Gate 3 too
    (agents/02-data/data-steward/AGENT.md). Agents must verify BOTH gates before
    touching the test split. Violation is a SAP violation.

EXP_ prefix convention:
  - All exploratory artifacts use EXP_ filename prefix
  - No p-value decision language in EXP_ outputs
  - Confirmatory scripts carry a SAP header with hypothesis ID and decision rule
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Literal

from ..state import HCGRCState

# ── NIST cluster (single source of truth) ─────────────────────────────────────
# NIST 800-53, CSF, and 800-171 share authorship — counting agreement among them
# as independent cross-framework validation is a SAP violation. P1/P2/P3 all need
# this set; defining it once (not duplicated per agent) prevents the three from
# drifting apart. Matching is normalized so naming variants ("NIST SP 800-53 R5",
# "NIST-800-53", "nist 800 53") all resolve to the same cluster member (#audit:p2).
NIST_CLUSTER = frozenset({"nist80053", "nistcsf", "nist800171"})


def _normalize_framework(framework: str) -> str:
    """Lowercase and strip separators/'sp'/version suffixes so framework-name
    variants compare equal (e.g. 'NIST SP 800-53 R5' -> 'nist80053')."""
    s = "".join(ch for ch in (framework or "").lower() if ch.isalnum())
    s = s.replace("sp", "", 1) if s.startswith("nistsp") else s
    # drop a trailing revision marker like r5 / r3 after the digits
    for rev in ("r1", "r2", "r3", "r4", "r5", "r6"):
        if s.endswith(rev):
            s = s[: -len(rev)]
    if s.startswith("nistcsf"):
        s = "nistcsf"
    return s


def is_nist_cluster_framework(framework: str) -> bool:
    """True if the framework is one of the three co-authored NIST frameworks."""
    return _normalize_framework(framework) in NIST_CLUSTER


def both_nist_cluster(framework_a: str, framework_b: str) -> bool:
    """True if BOTH frameworks are in the NIST cluster (so a mapping between them is
    NIST-internal, not independent cross-framework validation)."""
    return is_nist_cluster_framework(framework_a) and is_nist_cluster_framework(framework_b)


# ── Shared input types ────────────────────────────────────────────────────────

class STRMMapping:
    """
    A single STRM mapping between two SCF controls.

    In Phase 0 (synthetic): populated with placeholder values.
    In Phase 1+: populated from data/splits/*.parquet.
    """
    __slots__ = (
        "source_control_id", "target_control_id",
        "relationship_type", "strength_score",
        "source_domain", "target_domain",
        "source_framework", "target_framework",
    )

    def __init__(
        self,
        source_control_id: str,
        target_control_id: str,
        relationship_type: Literal["subset", "superset", "intersection", "equal", "no_relation"],
        strength_score: float | None = None,
        source_domain: str | None = None,
        target_domain: str | None = None,
        source_framework: str | None = None,
        target_framework: str | None = None,
    ) -> None:
        self.source_control_id = source_control_id
        self.target_control_id = target_control_id
        self.relationship_type = relationship_type
        self.strength_score = strength_score
        self.source_domain = source_domain
        self.target_domain = target_domain
        self.source_framework = source_framework
        self.target_framework = target_framework


class ControlMetadata:
    """Metadata for a single SCF control node."""
    __slots__ = (
        "control_id", "domain", "framework",
        "maturity_level", "mcr_dsr",
    )

    def __init__(
        self,
        control_id: str,
        domain: str,
        framework: str,
        maturity_level: str | None = None,
        mcr_dsr: Literal["MCR", "DSR", None] = None,
    ) -> None:
        self.control_id = control_id
        self.domain = domain
        self.framework = framework
        self.maturity_level = maturity_level
        self.mcr_dsr = mcr_dsr


# ── Phase guard ───────────────────────────────────────────────────────────────

class SAPViolationError(Exception):
    """Raised when an agent attempts to access test data before the required gates."""
    pass


def assert_confirmatory_gates_approved(state: HCGRCState) -> None:
    """
    Raise SAPViolationError unless BOTH Gate 2 (SAP lock) AND Gate 3 (EDA review)
    are approved. Must be called before any agent accesses test_ids / the test split.

    This is the in-agent half of the pre-registration firewall; DataStewardAgent.
    get_split_paths() enforces the same two-gate rule at the data layer. Gate 2 alone
    is a prerequisite but not sufficient — the test split stays locked until Gate 3
    (agents/02-data/data-steward/AGENT.md). Both layers must agree, so both check both
    gates.
    """
    gate_status = state.get("gate_status", {})
    for gate_id, label in (("gate_2", "Gate 2 (SAP lock)"), ("gate_3", "Gate 3 (EDA review)")):
        gate = gate_status.get(gate_id)
        if gate is None or gate.get("decision") != "approved":
            raise SAPViolationError(
                f"Attempted to access the test split before {label} approval. "
                "This is a SAP violation. Test-split access requires BOTH Gate 2 AND "
                f"Gate 3 approved. {gate_id} status: "
                f"{gate.get('decision') if gate else 'not_run'}."
            )


# ── Research-integrity enforcement (rules that were docstring-only) ────────────

EXP_PREFIX = "EXP_"


def is_exploratory_artifact_name(path: str) -> bool:
    """True if the artifact filename uses the EXP_ prefix (basename, so full paths
    like 'analysis/01-exploratory/EXP_P1.parquet' count)."""
    import os
    return os.path.basename(str(path)).startswith(EXP_PREFIX)


def assert_exploratory_artifacts(artifacts: Any) -> None:
    """Enforce the EXP_ convention: every artifact an agent emits in the exploratory
    phase must be EXP_-prefixed (the marker that it carries no p-value/decision
    language). Was asserted only in docstrings; now enforced. Raises SAPViolationError
    on any non-conforming name so a leak fails loud instead of silently shipping a
    confirmatory-looking artifact from exploration.
    """
    bad = [a for a in (artifacts or []) if not is_exploratory_artifact_name(a)]
    if bad:
        raise SAPViolationError(
            f"Exploratory artifacts must use the '{EXP_PREFIX}' filename prefix — no "
            f"p-value/decision outputs in exploration. Non-conforming: {bad[:5]}"
        )


def assert_hypotheses_unlocked(state: HCGRCState) -> None:
    """The pre-registered hypothesis_set is LOCKED once Gate 2 approves it (SAP);
    after that it is immutable except via a logged protocol amendment + new
    pre-registration. Any node that writes hypothesis_set must call this first.
    Raises SAPViolationError if Gate 2 is already approved (locked).
    """
    gate_2 = state.get("gate_status", {}).get("gate_2")
    if gate_2 and gate_2.get("decision") == "approved":
        raise SAPViolationError(
            "hypothesis_set is locked after Gate 2 approval. Changing the pre-registered "
            "hypotheses post-lock is a SAP violation — it requires a logged protocol "
            "amendment and new pre-registration, not a direct write."
        )


# ── Base agent ────────────────────────────────────────────────────────────────

class BaseResearchAgent(ABC):
    """
    Abstract base for all HC-GRC Phase 1 research agents.

    Subclasses implement run_exploratory() and run_confirmatory() separately.
    The __call__ method dispatches based on state["phase"].

    Protected agents set PROTECTED = True — checked by Agent Evolution before
    any prompt modification.
    """

    PROTECTED: bool = False  # override in P1–P5, statistical-analyst, hypothesis-formalizer
    AGENT_ID: str = ""       # kebab-case, matches AGENT.md name field
    # Set True once the agent's run_* methods are real. While False, a
    # NotImplementedError is an expected Phase-0/1 stub; once True, a
    # NotImplementedError is a genuine bug the orchestrator must not silently
    # swallow as 'stub_pending' (#202).
    IMPLEMENTED: bool = False

    def __call__(self, state: HCGRCState) -> dict[str, Any]:
        """
        LangGraph-compatible call: returns a partial state update dict.

        Dispatches to run_exploratory() or run_confirmatory() based on phase.

        The canonical phase values written by the graph are phase_0 / phase_1 /
        phase_2 (see state.Phase). Exploratory analysis runs in phase_0/phase_1;
        confirmatory analysis runs in phase_2, where the SAP firewall
        (assert_confirmatory_gates_approved — BOTH Gate 2 and Gate 3) must hold
        before any test-split access. The legacy
        string aliases "exploratory"/"confirmatory" are accepted defensively.
        (Hardening pass 1, #17: phase_2 previously hit the else-branch and raised,
        so run_confirmatory and the SAP firewall were unreachable.)
        """
        phase = state.get("phase", "phase_0")
        if phase in ("phase_0", "phase_1", "exploratory"):
            return self.run_exploratory(state)
        elif phase in ("phase_2", "confirmatory"):
            assert_confirmatory_gates_approved(state)
            return self.run_confirmatory(state)
        else:
            raise ValueError(f"Unknown phase: {phase!r}")

    @abstractmethod
    def run_exploratory(self, state: HCGRCState) -> dict[str, Any]:
        """
        Execute exploratory analysis on train + val splits.

        All output artifact filenames must be prefixed EXP_.
        No p-value decision language in any exploratory output.
        Must not touch test_ids.
        """
        ...

    @abstractmethod
    def run_confirmatory(self, state: HCGRCState) -> dict[str, Any]:
        """
        Execute confirmatory analysis on test split for one hypothesis.

        Gate 2 approval is verified by __call__ before this is invoked.
        Every confirmatory script must carry a SAP header:
          # SAP header: hypothesis_id=H[x].[n], test=[named test],
          #             effect_size_threshold=[value], decision_rule=[criterion]
        """
        ...


# ── Base pipeline agent ───────────────────────────────────────────────────────

class BasePipelineAgent(ABC):
    """
    Abstract base for data pipeline agents (acquisition, curation, steward, embedding).

    Pipeline agents prepare and version the research corpus. They do not perform
    exploratory or confirmatory analysis — they have no run_exploratory() /
    run_confirmatory() distinction. They run once at project initialization and
    re-run when the SCF corpus is updated.

    Pipeline agents are never PROTECTED — they contain no analysis logic that
    could affect research conclusions. Agent Evolution may modify them without
    Escalation approval.

    The run() return dict is a partial HCGRCState update, merged by the graph runtime.
    Agents must never mutate state in place.
    """

    AGENT_ID: str = ""     # kebab-case, matches AGENT.md name field
    PROTECTED: bool = False  # never True for pipeline agents
    IMPLEMENTED: bool = False  # see BaseResearchAgent.IMPLEMENTED (#202)

    @abstractmethod
    def run(self, state: HCGRCState) -> dict[str, Any]:
        """
        Execute the pipeline stage and return a partial HCGRCState update.

        Raises NotImplementedError until the real SCF data pipeline is live
        on the Mac mini with DVC and Qdrant configured.
        """
        ...
