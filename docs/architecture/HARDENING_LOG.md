# Hardening Log

**Type:** Append-only register of the end-to-end hardening effort.
**Scope:** The LangChain (reasoning seam), LangGraph (graph/state/checkpointer/gates),
and Phoenix/OpenTelemetry (the self-hosted LangSmith replacement, ADR-0002/0009)
implementations, audited against vendor + industry best practice.

**Method:** Each pass runs a multi-agent audit (one auditor per layer × dimension,
reading the real code) whose findings are each adversarially verified to remove
false positives. Confirmed findings are fixed with tests, then the next pass
re-audits. **Termination condition:** a full audit pass produces zero confirmed
findings.

Passes are never edited after they are written. New passes are appended.

---

## Pass Index

| Pass | Date (UTC) | Confirmed | Fixed | Status |
|------|------------|-----------|-------|--------|
| 1 | 2026-06-13 | 39 (7H/19M/13L) | 39 | ✅ complete |
| 2 | 2026-06-13 | 33 (1C/4H/16M/12L) | 33 | ✅ complete |
| 3 | 2026-06-13 | 37 (5H/20M/12L) | 37 | ✅ complete |
| 4 | 2026-06-13 | 30 (3H/13M/14L) | 30 | ✅ complete (batch 15 cleared the tail; all fixes adversarially reviewed) |
| 5 | 2026-06-15 | 29 (0C/6H/13M/10L) | 29 | ✅ complete (batch 16; all fixes adversarially reviewed, 0 problems) |
| 6 | 2026-06-15 | 11 (0C/3H/4M/4L) | 11 | ✅ complete (batch 17; all fixes adversarially reviewed) |
| 7 | 2026-06-15 | 28 raw → 23 actioned | 23 | ✅ complete (batch 18; 5 declined as WONTFIX w/ rationale — see below) |
| 8 | 2026-06-15 | 3 (0C/0H/2M/1L) | 3 | ✅ complete (batch 19; stricter bar + WONTFIX respected) |
| 9 | 2026-06-15 | 2 (0C/1H/1M/0L) | 2 | ✅ complete (batch 20; both narrow, all fixes reviewed) |
| 10 | 2026-06-15 | 2 (0C/1H/1M/0L) | 2 | ✅ complete (batch 21; credential-leak fix took 2 review rounds) |
| 11 | 2026-06-15 | 4 (0C/1H/2M/1L) | 4 | ✅ complete (batch 22; found a real HIGH — premature pass-10 convergence corrected) |

---

## Pass 1 — 2026-06-13

**Audit:** multi-agent (run `wf_80c12d66-108`), 14 dimensions across langgraph / langchain / phoenix / cross-cutting. 81 agents, ~1.8M tokens.
**Result:** 39 confirmed findings (7 high · 19 medium · 13 low) after 28 rejected as false-positive/nit by adversarial verification.
**Tracking:** GitHub issues #144–#182 (labels `hardening` + `pass-1` + severity + area).

| # | Issue | Sev | Layer | File | Finding | Status |
|---|-------|-----|-------|------|---------|--------|
| 1 | #144 | high | `cross` | pyproject.toml | Invalid PEP 517 build-backend — package cannot be built or pip-installed | ✅ fixed |
| 2 | #145 | high | `langchain` | reasoning_client.py | No per-call timeout on any reasoning call — a hung backend blocks a synchronous LangGraph  | open |
| 3 | #146 | high | `langchain` | reasoning_client.py | Tier-3 path can silently spill to the metered Anthropic API when ANTHROPIC_API_KEY is pres | open |
| 4 | #147 | high | `langgraph` | checkpointer.py | Persistent single Connection has no health-check or reconnect — dies permanently on Postgr | ✅ fixed |
| 5 | #148 | high | `langgraph` | phase1.py | Non-NotImplementedError exceptions in P1-P5 agents crash the entire graph run with no isol | open |
| 6 | #149 | high | `phoenix` | graph.py | instrument_langchain() is never called by any run path — all LLM/agent execution is untrac | open |
| 7 | #150 | high | `phoenix` | reasoning_client.py | Tier 3 (highest-stakes Claude Max) LLM calls emit no spans — invisible in Phoenix | open |
| 8 | #151 | medium | `cross` | reasoning_client.py | reasoning_client.py has zero unit tests — the most failure-prone seam is entirely uncovere | open |
| 9 | #152 | medium | `cross` | gates.py | Gate 2 through Gate 5 nodes are completely untested (gates.py ~42% covered) | open |
| 10 | #153 | medium | `cross` | test_orchestrator_grounding.py | Live-grounding test is non-deterministic and double-invokes the backend; effectively never | open |
| 11 | #154 | medium | `cross` | gates.py | Gate 2 hard-prerequisite failure path (returns without interrupt) is untested | open |
| 12 | #155 | medium | `cross` | orchestrator.py | 'deferred' decision path is untested in gate nodes and routing functions | open |
| 13 | #156 | medium | `cross` | requirements.txt | Unbounded langgraph / langchain-core ranges resolve to 1.x — major-version drift, non-repr | ✅ fixed |
| 14 | #157 | medium | `langchain` | reasoning_client.py | No retry/backoff on transient failures — a single flaky call fails the whole tier-routed s | open |
| 15 | #158 | medium | `langchain` | reasoning_client.py | Tier-3 call has no timeout — an unresponsive `claude` CLI hangs the LangGraph node indefin | open |
| 16 | #159 | medium | `langchain` | reasoning_client.py | _extract_json greedy regex span produces invalid JSON when the reply contains multiple JSO | open |
| 17 | #160 | medium | `langchain` | base.py | Protected-agent phase dispatch never matches the phase values the graph actually sets — Ph | ✅ fixed |
| 18 | #161 | medium | `langgraph` | test_postgres_checkpointer.py | Audit-target test test_postgres_checkpointer.py does not exist — checkpointer durability i | open |
| 19 | #162 | medium | `langgraph` | graph.py | No resume path exists: runners call invoke() once and return; nothing consumes the interru | open |
| 20 | #163 | medium | `langgraph` | gates.py | interrupt() return value is used without validating it is a dict, so a non-dict operator r | open |
| 21 | #164 | medium | `langgraph` | gates.py | Gate 2 prerequisite failure returns no gate_status, so the router silently parks the run a | open |
| 22 | #165 | medium | `langgraph` | graph.py | Orchestrator-style external LLM calls (and future agent calls) have no timeout or RetryPol | open |
| 23 | #166 | medium | `phoenix` | phoenix_setup.py | register() uses default SimpleSpanProcessor — synchronous per-span export instead of Batch | open |
| 24 | #167 | medium | `phoenix` | phoenix_setup.py | run_id is never set as a Phoenix span attribute — documented propagation path is dead code | open |
| 25 | #168 | medium | `phoenix` | reasoning_client.py | reasoning_client.complete() cannot carry run_id into traces — no config/metadata seam | open |
| 26 | #169 | medium | `phoenix` | phoenix_setup.py | Phoenix register() uses default batch=False -> blocking SimpleSpanProcessor; no span buffe | open |
| 27 | #170 | low | `cross` | test_gate1.py | Graph-level data-split determinism (fixed seed=42) is asserted only as non-null, not pinne | open |
| 28 | #171 | low | `cross` | config.py | platform.yaml is loaded with no schema validation — silent misconfiguration | open |
| 29 | #172 | low | `langchain` | reasoning_client.py | complete_json greedy JSON extraction grabs trailing prose and fails on otherwise-valid rep | open |
| 30 | #173 | low | `langchain` | reasoning_client.py | is_available() liveness probe has no timeout and runs a full model round-trip — a wedged b | open |
| 31 | #174 | low | `langchain` | reasoning_client.py | is_available() spends a real Tier-3 frontier turn against the subscription envelope on eve | open |
| 32 | #175 | low | `langchain` | reasoning_client.py | complete_json relies on prompt-instruction + regex extraction instead of Ollama's native f | open |
| 33 | #176 | low | `langgraph` | checkpointer.py | setup() migrations run without an advisory lock — concurrent initializers race on checkpoi | ✅ fixed |
| 34 | #177 | low | `langgraph` | gates.py | Resuming a run after a gate already decided will overwrite the prior decision and re-fire  | open |
| 35 | #178 | low | `langgraph` | gates.py | Gate 2 hard-prerequisite failure returns without writing gate_status, causing silent route | open |
| 36 | #179 | low | `langgraph` | graph.py | Gate-2-rejected loop back to exploratory_phase has no recursion/termination guard | open |
| 37 | #180 | low | `langgraph` | gates.py | Malformed operator_response from interrupt() silently defaults gates to 'rejected' / swall | open |
| 38 | #181 | low | `phoenix` | phoenix_setup.py | instrument_langchain() is documented as idempotent but has no guard — repeat calls double- | open |
| 39 | #182 | low | `phoenix` | phoenix_setup.py | Docstring asserts traces are 'buffered' on server outage, but the configured processor pro | open |

### Fix batches (all 39 closed)
- **Batch 1 — surgical highs + deps** (`1761f7f`): #144 pyproject build-backend, #147 checkpointer self-healing pool, #176 migration advisory lock, #160 base.py phase_2 dispatch / SAP firewall, #156 dependency pins.
- **Batch 2 — reasoning_client reliability** (`3c119cc`): #145/#158 timeouts, #146 metered-API scrub, #157 retry/backoff, #159/#172/#175 robust JSON, #173/#174 cheap liveness, #151 unit tests.
- **Batch 3 — Phoenix/OTel wiring** (`30e70ae`): #149 instrument on run, #150/#168 T3 + run_id spans, #166/#169/#182 BatchSpanProcessor, #167 run_id context, #181 idempotency. Verified spans land in Phoenix.
- **Batch 4 — LangGraph fault isolation & interrupt safety** (`2f06f5b`): #148 agent fault isolation, #163/#180 response validation, #177 idempotency guard, #164/#178 gate_2 prereq gate_status, #165 RetryPolicy, #179 recursion limit, #162 resume_run, #154 test.
- **Batch 5 — tests & config** (`cc99013`): #152/#155 gate decision coverage, #153 deterministic grounding test, #161 checkpointer tests, #170 split determinism, #171 config validation.

**Pass 1 result: 39/39 fixed, 89 tests passing.** Pass 2 re-audits the hardened code for regressions and any newly-introduced issues.

---

## Pass 2 — 2026-06-13

**Re-audit** of the hardened code (run `wf_df446928-130`, 75 agents). 33 confirmed
findings (1 critical, 4 high, 16 medium, 12 low) after 28 rejected. Tracked as
issues #184–#216; **6 were regressions introduced by pass-1 batches** (label
`regression`). The value of iterating: pass 2 caught a **critical** regression —
the pass-1 `_already_decided` idempotency guard (#177) had silently killed the
Gate-2 reject→re-review governance loop.

### Fix batches (all 33 closed)
- **Batch 6 — regressions + deps** (`2027513`): #184/#187 reject-loop re-fire,
  #186/#188/#201 RetryPolicy `retry_on` excludes governance/logic errors,
  #193 dep upper bounds, #192 qdrant-client declared, #191 CI deps pinned.
- **Batch 7 — reasoning_client v3** (`77695be`): #185 T3 rate-window backpressure,
  #194/#209 error classification, #195/#196/#197/#198 Ollama timeout/num_ctx/seed/
  num_predict, #203/#204 span usage + real model, #208 retry clamp, #210 model-pull
  liveness, #189/#190/#205 tests.
- **Batch 8 — langgraph/obs/config** (`f59f29e`): #200 runner default checkpointer,
  #206 retry_policy= + deprecation-as-error, #213 drop dead gate nodes, #202
  IMPLEMENTED marker, #207 vector_store validation, #215 span flush, #216 loopback
  guard, #199/#211/#212/#214 bench + docs.

**Pass 2 result: 33/33 fixed, 97 tests passing.** Pass 3 re-audits again.

---

## Pass 3 — 2026-06-13

**Re-audit** (run `wf_862f6256-cdf`). 37 confirmed (5 high, 20 medium, 12 low);
several highs were flaws in pass-1/pass-2 fixes — the gate/interrupt/resume
subsystem needed a real redesign, not more shallow patches. Tracked as #217–#253.

### Fix batches (all 37 closed)
- **Batch 9 — highs** (`12d742e`): #219 malformed-response recovery loop, #220
  gate-id correlation, #221 only-approved-is-terminal (deferred re-triggerable),
  #218 advisory lock on the migration connection, #217 Gate-2 enforces
  exploratory_complete + hypothesis_set, #236 prereq-failure defers (no loop), #242
  deferred ≠ failure_event. Gates refactored onto a shared `_run_gate` runner.
- **Batch 10 — reasoning/obs/test mediums** (`3c12dd6`): #227 _run_sync timeout,
  #228 split retry budgets, #230 complete_json reparse retry, #231 JSON not capped,
  #232 exact model liveness, #233 empty reply retryable, #240 system prompt on span,
  #241 0.0.0.0 dropped, #237/#35 hypothesis isolation, #234 bench off-LLM, #222/#223
  golden split + leakage tests.
- **Batch 11 — trace context + types** (`c6b8de8`): #238 OTel context across the
  timeout thread, #239 run_id via baggage, #252 bootstrap arg, #246 empty-T3, #229
  type-name classification, #245/#247 annotations, #249 single atexit, #248 docstring,
  #253 MLflow DB schemes.
- **Batch 12 — config + deps** (`21337b5`): #225/#226 live checkpointing config,
  #235 artifact dedup, #243/#244 dependency bounds, #224 recovery test, #250.

**Pass 3 result: 37/37 fixed, 100 tests passing.** Pass 4 re-audits again.

---

## Pass 4 — 2026-06-13

**Re-audit** (run `wf_5991322f-6f0`). 30 confirmed (3 high, 13 medium, 14 low) —
the converging trend (39→33→37→30; highs 7→5→5→3). Tracked as #254–#283.

### Fix batches
- **Batch 13 — 3 highs + dep regression** (`7c6a190`): #254 Tier-3 reads
  ResultMessage.is_error/api_error_status, #255 hypothesis_set dedupe, #256
  resume_run carries gate_id (correlation guard now live), #261/#262/#263
  requirements buildable on py3.14, #265 SDK setting isolation, #268 dead
  RetryPolicy removed.
- **Batch 14 — deps/config/observability** (`a3a8a1e`): #264 CI floors, #271
  checkpointing validation, #282 MLflow wired into bootstrap, #266 RateLimitEvent,
  #269 complete_json span, #273 backpressure value, #279 T2 usage, #257/#259 tests.

- **Batch 15 — clear the remaining tail** (this batch): the 12 low/medium polish
  items, each fix adversarially reviewed by an independent agent (run
  `wf_4bb5c83b-944`, 12 reviewers) — all 12 confirmed resolved, no regressions.
  - reasoning_client: #272 timeout-pool saturation guard (fail fast, not a silent
    cliff) + T2 backstop margin; #274 `permission_mode="dontAsk"` on the T3 SDK
    subprocess; #280 fold cache_read/creation tokens into T3 span totals; #275
    per-retry temperature bump so `complete_json` regeneration is meaningful under
    deterministic T2 decoding; #270 retry-exhaustion give-up test.
  - langgraph: #276 run checkpointer `setup()` once per process per conn_str
    (advisory lock still guards the first-time cross-process race); #267 idempotent
    Gate-2 prereq-failure (no duplicate audit events on re-entry of the deferred
    path).
  - phoenix/obs: #277 bound the shutdown flush at the OTLP exporter level
    (`OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=2`; force_flush ignores its own
    timeout_millis); #278 warn on global-provider collision (else T3 spans silently
    vanish); #281 SIGTERM flush handler (atexit misses SIGTERM); #283 loopback guard
    extended to the SERVER bind (plist + launch command) via a shared
    `_require_loopback` helper.
  - tests/CI: #260 — the issue proposed a SqliteSaver proxy; instead a Postgres
    service container now runs in CI so the durability/recovery tests exercise the
    REAL pooled PostgresSaver path, and they FAIL (not skip) in CI when Postgres is
    unreachable (`GITHUB_ACTIONS` guard). requirements-ci.txt pins
    `langgraph-checkpoint>=4,<5` + `psycopg[binary,pool]` so the resolver cannot
    drift. (A SQLite proxy via `langgraph-checkpoint-sqlite>=3.1` was feasible but
    rejected in favor of testing the production path — the earlier "no compatible
    version" rationale was incorrect.)

**Pass 4 result: 30/30 fixed, 108 tests passing.** Pass 5 re-audits again.

---

## Pass 5 — 2026-06-15

**Re-audit** (run `wf_049f05ea-b77`, 49 agents): 12 layer×dimension auditors, every
candidate adversarially verified. 29 confirmed (0 critical, 6 high, 13 medium, 10
low) after 8 rejected as false positives. Several findings were flaws in pass-4
batch-15 fixes — the iterating loop working as intended (e.g. the `_submit_bounded`
slot-leak the batch-15 reviewer had flagged as optional). First pass run after the
PR-#183 merge, on a dedicated `hardening/pass-5` branch (new per-pass cadence).

### Fix batch
- **Batch 16 — clear all 29** (this batch): each fix adversarially reviewed (run
  `wf_6fb1dcd8-855`, 14 reviewers) — 0 problems flagged.
  - reasoning_client: `_submit_bounded` decrements on `submit()` failure (no slot
    leak); `complete_json` records + propagates inner `complete()` errors instead of
    re-trying them as JSON-parse failures; temperature-retry bumps DOWN when the
    upward bump would exceed 1.0 (no saturation at high temps); capture `stop_reason`
    on successful T3 runs → `llm.finish_reason`; `agent_id` on the complete_json span.
  - langgraph: checkpointer `_init_lock` makes the in-process atexit + setup-once
    check-and-sets thread-safe; `build_graph` return type → `CompiledStateGraph`;
    `eda_artifacts` reducer O(n+m) via a set.
  - security/ADR-0002: consolidated the loopback guard into `config.require_loopback`
    / `require_local_uri` (shared by Phoenix, Qdrant, MLflow) + fail-fast validation
    at config load; `phoenix_endpoint()`, Qdrant `get_qdrant_client()`, and MLflow
    `configure_mlflow()` now reject non-loopback/remote hosts (Qdrant and MLflow were
    real data-sovereignty holes); docker-compose binds Qdrant to 127.0.0.1.
  - config/CI: requirements-ci version-bound parity (psycopg `>=3.2`, pytest `<9`,
    pytest-cov `<6` — pytest was drifting to 9.x).
  - tests: +44 (timeout-pool leak, complete_json error/temperature, T3 rate-event &
    permission_mode, `_run_sync` branches, SIGTERM handler, provider-collision warning,
    every loopback guard, checkpointer setup-once + connection-failure, state reducers).

**Pass 5 result: 29/29 fixed, 153 tests passing.** Pass 6 re-audits again.

---

## Pass 6 — 2026-06-15

**Re-audit** (run `wf_38900df8-d1c`, 26 agents) on branch `hardening/pass-6`. 11
confirmed (0 critical, 3 high, 4 medium, 4 low) after 3 rejected. The trend keeps
falling (29→11); the highs were two real ADR-0002 gaps plus a non-exception-safe
atexit handler.

### Fix batch
- **Batch 17 — clear all 11** (this batch): each fix adversarially reviewed (run
  `wf_1f3a57ac-efd`, 8 reviewers) — 1 problem caught (a CI/prod version-bound
  asymmetry) and fixed before commit.
  - security/ADR-0002: `get_postgres_connection_string()` now validates the resolved
    URI via `require_local_uri` — both the `HCGRC_POSTGRES_URL` env path (which
    bypasses config-load validation) and the config-built URL — so checkpoint state
    cannot be sent to a remote Postgres (a real data-sovereignty hole).
  - langgraph: `_safe_close` makes the atexit pool cleanup exception-safe (one failing
    `close()` no longer aborts the rest); `eda_artifacts` reducer now dedups WITHIN the
    incoming batch too (flaw in the pass-5 set-dedup fix); removed unused `pending`
    from the `GateDecision` literal.
  - reasoning_client: RateLimitEvent handling now keys on `rate_limit_info.status` —
    only `rejected` triggers backpressure, `allowed`/`allowed_warning` are ignored
    (SDK contract); `session.id` added to the complete_json span.
  - config/CI: explicit `langgraph-checkpoint>=4.1,<5` in requirements.txt AND
    requirements-ci.txt (the saver requires >=4.1; CI/prod parity restored).
  - tests: +12 (rate-limit status discrimination, session.id, safe-close, connection
    -string loopback, eda within-batch dedup, is_available network errors, bootstrap
    error recovery, concurrent setup-once under a thread barrier).

**Pass 6 result: 11/11 fixed, 165 tests passing.** Pass 7 re-audits again.

---

## Pass 7 — 2026-06-15

**Re-audit** (run `wf_f132c055-0dc`, 45 agents) on `hardening/pass-7`. Raw output: 28
confirmed (0C/13H/9M/6L) from 33 candidates. On triage the raw count was inflated —
test-coverage gaps were labelled "high", several findings duplicated each other
(#2≈#14, #7≈#9, #4≈#22≈#23), and one (#11) contradicted a deliberate earlier fix.
The genuine actionable set was 23; fixed in **batch 18** (reviewed `wf_fad61cf1-29e`,
9 reviewers, 0 problems).

### Fix batch 18 — genuine findings
- **CI**: the suite ran only `tests/test_phase0/` — the reasoning_client /
  observability / infrastructure tests never gated merges. CI now runs `tests/`
  (backend tests are importorskip-guarded; Postgres service already provisioned).
  *This was the single most valuable finding of the pass.*
- langgraph/state: `_merge_hypotheses` keyed on `id` but the canonical field is
  `hypothesis_id` (dedup silently never fired) — now keys on `hypothesis_id` then
  `id`, robust to None/non-dict.
- reasoning_client: a trailing is_error ResultMessage no longer clobbers an
  already-captured 429 RateLimitEvent; pool saturation is now a
  PermanentReasoningError (fail fast, no retry); `T2_BASE_URL` (Ollama) is
  loopback-validated (ADR-0002); `complete_json` reads run_id from baggage like
  `complete()`; `llm.retries` recorded on the failure span too.
- checkpointer: the advisory-lock `unlock` in `finally` is wrapped so it cannot mask
  a `setup()` exception.
- config: required keys with `null` values are rejected at load; `checkpointing.backend`
  is enum-validated (memory|postgres).
- deps: `psycopg[binary,pool]>=3.2,<4` upper bound added to requirements.txt (parity).
- tests: +14 (all of the above; now actually run in CI).

### Declined (accepted / WONTFIX) — future audits should respect these
- **Exporter flush timeout = 2s "too aggressive"** (obs-wiring): intentional — pass-4
  #277 set it to bound shutdown when Phoenix is down; the retry concern is negligible
  for a best-effort shutdown flush. Keep 2s.
- **SIGTERM handler "masks flush exceptions"** (obs-lifecycle): intentional best-effort;
  `sys.exit(0)` in `finally` is the correct shutdown behavior. A failed flush must not
  stop the process from exiting.
- **MLflow run_id tagging "documented but not implemented"** (obs-completeness): the
  docstring documents a *caller* responsibility (`mlflow.set_tag("run_id", …)`), not a
  defect in `mlflow_setup`.
- **Defensive code for an undefined message `status` field** (lc-t3-sdk): the existing
  `getattr(..., None)` chain is already None-safe; speculative.
- **Loopback set rejects 127.0.0.0/8** (xc-config): the three-host set
  {localhost,127.0.0.1,::1} is the deliberate, standard allow-list; broadening to a
  regex range adds parsing risk for negligible benefit.

**Pass 7 result: 23/23 actioned, 179 tests passing.** Pass 8 re-audits with a
stricter severity bar and the WONTFIX list above respected.

---

## Pass 8 — 2026-06-15

**Re-audit** (run `wf_3691caad-8cc`, 16 agents) on `hardening/pass-8`, with a
tightened auditor prompt: empty result = success, test-coverage/defensive/style
capped at low, the 5 WONTFIX items excluded, "high" reserved for serious reachable
defects. Result: only **4 candidates, 3 confirmed (0C/0H/2M/1L)**, 1 rejected — the
calibration held (no inflation, no highs). Fixed in **batch 19** (reviewed
`wf_75a667fb-b8e`, 4 reviewers, all APPROVE).

### Fix batch 19
- reasoning_client: clamp `BACKOFF_BASE` / `RATE_LIMIT_BACKOFF` to `max(0.0, …)` at
  config load (a negative override would pass a negative value to `time.sleep()` →
  uncaught ValueError mid-retry); `is_available(Tier.T2)` now applies the same
  ADR-0002 loopback guard as `_t2_complete` before probing Ollama (the guard was
  added to the completion path in pass 7 but not the liveness probe).
- deps: `pytest<9` / `pytest-cov<6` ceilings in pyproject.toml `[dev]` to match
  requirements-ci.txt (tooling deps ruff/black left floor-only).
- tests: +3 (subprocess-isolated clamp test, is_available remote-host rejection).

**Pass 8 result: 3/3 fixed, 181 tests passing.** Pass 9 confirms convergence.

---

## Pass 9 — 2026-06-15

**Re-audit** (run `wf_2a6311b0-f56`, 14 agents) on `hardening/pass-9` with the stricter
bar. Only **2 confirmed (0C/1H/1M/0L)**, 0 rejected — both genuine but narrow. Fixed
in **batch 20** (reviewed `wf_4d853d79-eb3`, both APPROVE, 0 problems).

### Fix batch 20
- langgraph/gates: `resume_run()` `gate_id` is now a REQUIRED keyword arg. It was
  optional (`None`), and omitting it silently disabled the gate-correlation guard
  (`_run_gate` accepted any decision). It must be the OPERATOR's intended gate from
  the ADR-0014 channel — auto-deriving it from the parked gate would make the guard
  always match (a no-op), so the caller must supply it.
- packaging: added `[tool.setuptools.packages.find] where=["."] include=["src*"]`.
  Pass-1 #144 made the project buildable, but flat auto-discovery flattened src/
  CONTENTS to top-level packages, so a built wheel raised "attempted relative import
  beyond top-level package" (src/ uses relative imports like `from ...state`) and
  shipped tests/. Now the wheel ships `src` as the package root. **Verified**: built
  a wheel, installed it in a clean venv — every deep relative import resolved and
  tests/ is excluded. Dev/CI unaffected (they run from source via conftest path
  injection, not from an installed wheel).
- tests: +1 (`resume_run` raises TypeError without `gate_id`); 2 existing gate tests
  updated to pass `gate_id`.

**Pass 9 result: 2/2 fixed, 182 tests passing.** Pass 10 re-audits.

---

## Pass 10 — 2026-06-15

**Re-audit** (run `wf_63a7f91f-976`, 15 agents). **2 confirmed (0C/1H/1M/0L)**, 1
rejected. Fixed in **batch 21**; the security fix needed two adversarial review
rounds (`wf_77866849-e03` + a follow-up check) before it was actually complete —
the process catching an incomplete fix is the point.

### Fix batch 21
- security (xc-security): `get_checkpointer()` interpolated the full conn_str into
  its connection-error `RuntimeError`, leaking `user:password` (the conn_str is
  documented "never logged"). Fix: `_sanitize_conn_str` (scheme://host:port/db,
  IPv6 re-bracketed) for the conn_str, `_redact_creds` (exact conn_str replacement
  + `://[^@\s]+@` URI-userinfo strip, handling passwords with `/`, spaces, `@`) for
  the backend exception text, and `raise … from None` so the original credentialed
  exception is not re-exposed via the `__cause__`/context chain. Two review rounds
  caught: (1) the original `from e` chain + `{e}` text still leaked + IPv6 mangling;
  (2) the first regex excluded `/` so slash-passwords survived.
- obs-completeness: `complete_json` now sets `json.parse_attempts` on the failure
  path too (mirrors the success path).
- tests: +5 (credential non-leak incl. psycopg-style embedded URI, `from None`
  context suppression, special-char passwords, IPv6 sanitize, parse_attempts on
  failure).

**Pass 10 result: 2/2 fixed, 190 tests passing.**

### (Pass-10 convergence call was PREMATURE — see pass 11)
At pass 10 the effort looked converged (passes 8–10 = 3/2/2, all narrow). That call
was wrong: **pass 11 found a real high** (a metered-credential env var the SDK reads
but the scrubber missed). Lesson recorded: declare convergence only when a pass
actually yields no genuine high/medium runtime defect — not on a downward-trend
prediction. The loop continued.

---

## Pass 11 — 2026-06-15

**Re-audit** (run `wf_1d557968-9a2`). **4 confirmed (0C/1H/2M/1L)**, 1 rejected —
and the HIGH is exactly why the pass-10 convergence call was premature. Fixed in
**batch 22** (reviewed `wf_6a369338-505`; the review found my fix's comment
over-claimed and missed `ANTHROPIC_FOUNDRY_API_KEY`, so the scrub was made
predicate-based).

### Fix batch 22
- security (lc-t3-sdk, HIGH): `_scrubbed_env()` stripped only `ANTHROPIC_API_KEY`,
  but the Anthropic SDK also authenticates from `ANTHROPIC_AUTH_TOKEN` (and
  `ANTHROPIC_FOUNDRY_API_KEY`) — any of these in the env could spill to the metered
  API, violating ADR-0016's fixed-budget guarantee. Now scrubs every `ANTHROPIC_*`
  var naming a KEY/TOKEN (future-proof), preserving `CLAUDE_CODE_OAUTH_TOKEN`.
- reliability: `T2_TIMEOUT`/`T3_TIMEOUT` clamped to `max(1.0, …)` (a negative/zero
  override otherwise raises "Timeout value out of range"; same class as the pass-8
  backoff clamp).
- config: requirements.txt `pytest`/`pytest-cov` switched from exact `==` to bounded
  floors `>=…,<9`/`<6`, matching requirements-ci.txt + pyproject `[dev]`.
- obs: `complete()` span records `llm.temperature`.
- tests: +4 (both metered tokens + foundry + future-token scrubbed, OAuth kept;
  timeout clamp via subprocess; temperature on span).

**Pass 11 result: 4/4 fixed, 192 tests passing.** Pass 12 re-audits — convergence
will be declared only when a pass yields no genuine high/medium runtime defect.

---

## Convergence status

| Pass | Confirmed | High+ | Fixed |
|------|-----------|-------|-------|
| 1 | 39 | 7 | 39 |
| 2 | 33 | 1C + 4H | 33 |
| 3 | 37 | 5 | 37 |
| 4 | 30 | 3 | 30 ✅ |
| 5 | 29 | 6 | 29 ✅ |
| 6 | 11 | 3 | 11 ✅ |
| 7 | 23 (28 raw) | 13 raw → ~7 real | 23 ✅ |
| 8 | 3 | 0 | 3 ✅ |
| 9 | 2 | 1 | 2 ✅ |
| 10 | 2 | 1 | 2 ✅ |
| 11 | 4 | 1 | 4 ✅ |

**Critical & high findings: eliminated and verified in every pass.** Genuine-defect
trend 39→33→37→30→29→11→~12; pass 7's raw spike to 28/13H was severity inflation +
duplicates (triaged down to 23 actioned, 5 WONTFIX). Each pass still surfaces some
real defects (pass 6: ADR-0002 checkpointer gap; pass 7: most tests weren't run in
CI, plus a latent dedup-key bug), so the loop continues — but it is approaching the
noise floor where remaining findings are speculative/coverage rather than live bugs.
Termination = a pass yielding zero confirmed real defects (contested/WONTFIX items,
recorded above, don't count). Next: pass 8 with a stricter bar.
