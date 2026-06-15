"""
Unit tests for HCGRCState reducer functions (pass-5).

The reducers enforce key state-merge invariants: hypotheses dedup by id (so a
Gate-2 reject → re-formalize loop cannot accumulate duplicates), eda_artifacts
dedup, and the gate_status merge. They were previously only exercised implicitly;
these test them directly.
"""

from __future__ import annotations

import typing

from src import state
from src.state import _merge_hypotheses


def _reducer(field: str):
    """Extract the reducer callable from an Annotated state field."""
    hints = typing.get_type_hints(state.HCGRCState, include_extras=True)
    return typing.get_args(hints[field])[1]


# ── _merge_hypotheses ─────────────────────────────────────────────────────────


def test_merge_hypotheses_appends_distinct():
    assert _merge_hypotheses([{"id": "h1"}], [{"id": "h2"}]) == [{"id": "h1"}, {"id": "h2"}]


def test_merge_hypotheses_dedups_by_id_latest_wins():
    assert _merge_hypotheses([{"id": "h1", "v": 1}], [{"id": "h1", "v": 2}]) == [{"id": "h1", "v": 2}]


def test_merge_hypotheses_dedups_by_hypothesis_id():
    # pass-7: the canonical id field is 'hypothesis_id' (FormalHypothesis / SAP);
    # keying on 'id' alone silently never matched.
    out = _merge_hypotheses([{"hypothesis_id": "H1.1", "v": 1}], [{"hypothesis_id": "H1.1", "v": 2}])
    assert out == [{"hypothesis_id": "H1.1", "v": 2}]


def test_merge_hypotheses_ignores_non_dict_entries():
    # Non-dict entries are kept as-is, not crashed on.
    assert _merge_hypotheses([], ["not-a-dict", {"hypothesis_id": "H1.1"}]) == [
        "not-a-dict", {"hypothesis_id": "H1.1"}]


def test_merge_hypotheses_keeps_entries_without_id():
    assert _merge_hypotheses([], [{"x": 1}, {"x": 2}]) == [{"x": 1}, {"x": 2}]


def test_merge_hypotheses_preserves_position_on_update():
    out = _merge_hypotheses([{"id": "a"}, {"id": "b"}], [{"id": "a", "u": 1}])
    assert out == [{"id": "a", "u": 1}, {"id": "b"}]


def test_merge_hypotheses_is_batching_invariant():
    # Merging in one batch == merging incrementally.
    one = _merge_hypotheses([{"id": "a"}], [{"id": "b"}, {"id": "a", "u": 1}])
    two = _merge_hypotheses(_merge_hypotheses([{"id": "a"}], [{"id": "b"}]), [{"id": "a", "u": 1}])
    assert one == two == [{"id": "a", "u": 1}, {"id": "b"}]


# ── inline reducers ───────────────────────────────────────────────────────────


def test_eda_artifacts_reducer_dedups():
    r = _reducer("eda_artifacts")
    assert r(["a", "b"], ["b", "c"]) == ["a", "b", "c"]


def test_eda_artifacts_reducer_preserves_order():
    r = _reducer("eda_artifacts")
    assert r(["x"], ["y", "x", "z"]) == ["x", "y", "z"]


def test_eda_artifacts_reducer_dedupes_within_new_batch():
    # pass-6: duplicates WITHIN the incoming batch must also be dropped, not just
    # against the existing list.
    r = _reducer("eda_artifacts")
    assert r(["a"], ["b", "b", "c", "a"]) == ["a", "b", "c"]


def test_gate_status_reducer_merges_by_key():
    r = _reducer("gate_status")
    assert r({"gate_1": {"d": 1}}, {"gate_2": {"d": 2}}) == {"gate_1": {"d": 1}, "gate_2": {"d": 2}}


def test_gate_status_reducer_latest_wins_on_same_key():
    r = _reducer("gate_status")
    assert r({"gate_1": {"d": 1}}, {"gate_1": {"d": 2}}) == {"gate_1": {"d": 2}}
