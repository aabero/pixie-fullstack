# Developer log

## Task 1.1 - Create the spike harness and run one bounded task per candidate interface (2026-11-15)

- Status: blocked
- Spec: pixie-phase0-runtime
- Requirements: 1.1, 1.2, 1.7, 1.10; Decisions D2, D31
- What changed: new uv project `spikes/p0-01/` (pyproject, uv.lock, harness `run_sdk_bounded.py`, `NOTES-1.1.md`, redacted `raw/`), dedicated empty CODEX_HOME `spikes/p0-01/.codex-home` (git-ignored).
- Decisions: spike project pinned to Python 3.14.4 (uv uses system /usr/bin/python3.14); SDK `openai-codex==0.169.0` pinned via uv.lock, bundles `openai-codex-cli-bin==0.169.0`. Imports OK on 3.12, 3.13, 3.14.4.
- Deviations from the design: none
- Tests: bounded run in unit pixie-spike-sdk-2 (16 s) returned HTTP 401, no credentials in the dedicated CODEX_HOME. No completed task, so no final result.
- Follow-ups: Operator must log in to the dedicated CODEX_HOME (see spikes/p0-01/NOTES-1.1.md), then re-run the bounded task. App-server and `codex exec` not tried (SDK not yet rejected). No pixie-spike-* units remain.

## Task 1.1 - Create the spike harness and run one bounded task per candidate interface (2026-11-15)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.1, 1.2, 1.7, 1.10; Decisions D2, D31
- What changed: re-ran the bounded SDK task after the Operator's device-auth login; added `spikes/p0-01/raw/sdk-run-3.redacted.json` and `sdk-run-3.stderr.txt`; updated `spikes/p0-01/NOTES-1.1.md`.
- Decisions: stopped at the Python SDK (interface 1); app-server and `codex exec` not tried because the SDK met the needs. Run in unit pixie-spike-sdk-3, 2026-11-15T21:29:42Z to 21:29:47Z (4.57 s), outcome completed, result "PONG".
- Deviations from the design: none
- Tests: no pytest run (spike task). Bounded run succeeded; CLI 0.167.2 credentials accepted by bundled 0.169.0 binary. 3.14.4 works; 3.12/3.13 import-only.
- Follow-ups: tasks 1.2 onward not started; report not written. No pixie-spike-* units remain.

## Task 1.2 - Spike streaming, thread references, results and interruption (2026-11-15)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.3, 1.4; Decision D2
- What changed: added `spikes/p0-01/run_sdk_stream_interrupt.py`, `spikes/p0-01/NOTES-1.2.md`, `spikes/p0-01/raw/sdk-run-4.redacted.json` and `sdk-run-4.stderr.txt`.
- Decisions: stayed on the Python SDK (no limitation found for 1.2); ran with read-only sandbox, deny_all approvals and tool-free prompts. Run in unit pixie-spike-sdk-4, 2026-11-15T21:40:21Z to 21:40:38Z.
- Deviations from the design: none
- Tests: no pytest run (spike task). Streaming, thread ids, TurnResult and thread_resume worked; interrupt stopped in 0.006 s, final state `interrupted`, thread usable in the same and a new client.
- Follow-ups: interrupt during tool execution or approval wait, and app-server crash recovery, not verified. No pixie-spike-* units remain. Task 1.3 not started.

## Task 1.3 - Spike unattended ChatGPT-subscription login from a user service (2026-11-15)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.8, 1.9, 2.14, 9.11, 9.12; Decisions D3, D29
- What changed: added `spikes/p0-01/run_login_probe.py`, `spikes/p0-01/NOTES-1.3.md`, `spikes/p0-01/raw/login-probe-1.redacted.json`, `login-probe-1.stderr.txt`, `login-probe-2.redacted.json`, `login-probe-2.stderr.txt`.
- Decisions: used the existing Operator login (no new login); simulated "not logged in" with an empty temp CODEX_HOME; second run without `--pipe` because `--pipe` forwarded a tty. Runs: pixie-spike-login-1 21:44:50Z-21:45:10Z, pixie-spike-login-2 21:45:20Z-21:45:39Z.
- Deviations from the design: none
- Tests: no pytest run (spike task). Unit run with no tty and minimal PATH completed the bounded task ("PONG"); `codex login status` gives exit 0 / exit 1 for logged in / not logged in; empty home gives 401 on SDK run.
- Follow-ups: D3 holds for the observed window. Not verified: real token expiry/refresh, default credential-store value (set `file` explicitly), account plan, whether the Terms permit unattended personal use, lingering/boot (D5). No pixie-spike-* units remain. Task 1.4 not started.
## Task 1.4 - Spike approval surfacing and failure signals (2026-11-15)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.5, 1.6; Decisions D2, D3
- What changed: added `spikes/p0-01/run_approval_probe.py`, `run_failure_probe.py`, `NOTES-1.4.md` and redacted raw outputs `raw/approval-*.redacted.json`, `raw/failure-*.redacted.json` (plus stderr files).
- Decisions: used the low-level SDK client (`approvalsReviewer=user`, custom approval handler) because the public API only has deny_all/auto_review; simulated network failure with a closed-port `chatgpt_base_url` and a proxy env; simulated usage limit with a loopback fake provider returning 429 (dummy key, real login not sent).
- Deviations from the design: none
- Tests: no pytest run (spike task). Findings: approval arrives as server request `item/commandExecution/requestApproval`, worker waits (verified 240 s, no timeout), a blocking handler stalls the SDK reader so `interrupt` hangs, default handler auto-accepts; network failure = `will_retry` errors then turn `failed` (~12.5 s), thread survives; usage limit = typed `usageLimitExceeded`, turn `failed`.
- Follow-ups: not verified: real token expiry, real usage limit, thread state after auth failure, cross-client resume after a usage-limit failure, approve path, wait beyond 240 s. No pixie-spike-* units remain. Task 1.5 not started.
## Task 1.5 - Spike permission profile enforcement and read confinement (2026-11-15)
- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.11, 2.13, 8.12, 8.13, 8.16; Decisions D2, D29, D30
- What changed: added `spikes/p0-01/run_sandbox_probe.py`, `run_sandbox_unit.sh`, `NOTES-1.5.md` and redacted `raw/sandbox-{ro,ww,prof,profdeny,profdeny2,nosb}.redacted.json` (+ stderr files).
- Decisions: used low-level `thread_start` with explicit `approvalPolicy=never` and `config` (sandbox_workspace_write / permissions profiles) because the public `Sandbox` enum has no writable roots; simulated "sandbox cannot be applied" with the unit property `RestrictNamespaces=user` (no system change); stand-in "fakehome" dir for the Codex_Home exclusion test.
- Deviations from the design: none
- Tests: no pytest run (spike task). read-only and workspace-write (writable roots) enforced by bwrap, blocked writes are command failures (turn still `completed`); legacy modes do not confine reads; a named permission profile does (unlisted dirs invisible, explicit `deny` gives Permission denied); `:workspace` keeps /tmp writable; sandbox failure is fail-closed per command with no start-up signal.
- Follow-ups: not verified: real Codex_Home as deny target, deny globs, apply_patch/file-change enforcement, network enforcement, real-host causes of sandbox failure (AppArmor etc.), paths a real task needs under a confined profile. Model refuses on seen policy, so only neutral-script results count as enforcement. No pixie-spike-* units remain. Task 1.6 not started.
## Task 1.6 - Spike instruction discovery and model/effort selection (2026-11-15)
- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.12, 1.13, 3.2, 3.16, 2.11; Decision D2
- What changed: added `spikes/p0-01/run_instruction_probe.py`, `run_instruction_unit.sh`, `NOTES-1.6.md` and redacted `raw/instr-*.redacted.json` (plus empty stderr files).
- Decisions: used `thread_start.instructionSources` plus canary markers in temp dirs as evidence; tested the Codex_Home route with a credential-less throwaway CODEX_HOME (removed afterwards), so model visibility of the global file is not verified.
- Deviations from the design: none. Finding that contradicts the task's expectation: outside a Git repo, ancestor AGENTS.md files are still loaded. Config `project_root_markers=[]` (cwd file only) or `project_doc_max_bytes=0` (none) switched it off in the canary runs. This repo has no root AGENTS.md, so that case used a canary parent. Needs a note in report item 17 (Requirement 3.16).
- Tests: no pytest run (spike task). explicit (developerInstructions/baseInstructions) and inline work; codex_home discovery works, delivery not verified; model/effort set via thread/turn params or config keys, invalid values fail the turn (modelNotFound, 400 unsupported_value), not at start.
- Follow-ups: not verified: global file reaching the model, global file vs `project_doc_max_bytes=0`, walk-up beyond the temp parent, turn-level effort echo, each model/effort pair. No pixie-spike-* units remain. Task 1.7 not started.

## Task 1.7 - Spike natural-language delegation proof (2026-11-15)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.14, 12.1; D2
- What changed: added `spikes/p0-01/stub/` (SQLite stub store plus a dependency-free stdio MCP server), `run_delegation_probe.py`, `run_delegation_unit.sh`, `NOTES-1.7.md`, redacted `raw/deleg-*`, and `stub/*.db` in the spike `.gitignore`.
- Decisions: tried host tools (MCP) first and stopped there; dynamic tools, structured output and slash commands were not tried. Set `default_tools_approval_mode="approve"` on the stub server because run 1 failed with approvalPolicy=never.
- Deviations from the design: none.
- Tests: no pytest (spike). Executed runs: task -> `task-aeae2a74` and propose_schedule -> `sched-9bd59551`, both read back from SQLite; negative case made no call (weak: prompt said not to set anything up). Run 1 without pre-approval failed, as recorded.
- Follow-ups: MCP calls need pre-approval or an approval handler; MCP servers run outside the thread sandbox; determinism and a neutral negative case not verified. Dynamic tools and structured output not verified (not needed).

## Task 1.8 - Write the spike report and capability record (2026-11-15)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.1 to 1.14, 9.7, 9.8; Decisions D2, D3, D5
- What changed: added `docs/spike-p0-01-report.md` (18 sections per the spike runbook, each with a status), built only from `spikes/p0-01/NOTES-1.1.md` to `NOTES-1.7.md` and `spikes/p0-01/raw/`.
- Decisions: backend A (Python SDK `openai-codex` 0.169.0, Python 3.14.4) recorded as selected; `output_schema` and `backend_pid_report` marked not verified (no evidence in notes); D5 logout/boot marked not verified with Operator follow-ups; section 18 left "pending task 2.1".
- Deviations from the design: none in the work. Report item 17 lists findings that contradict or are missing from requirements/design: 3.16 ancestor AGENTS.md, approval handler model vs async `answer_approval`, read confinement vs `SandboxSpec`, interrupt blocked by a pending approval handler.
- Tests: not run (documentation task, no new experiments).
- Follow-ups: Operator runs lingering, logout and reboot checks (D5); Operator reads the Terms of Use on automated use; task 2.1 decides the Python version.

## Task 2.1 - Verify uv can provide Python 3.14.4 (2026-11-15)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: none listed; Decision D31 (uv), Operator ruling to assume 3.14.4
- What changed: `spikes/p0-01/NOTES-2.1.md` (new, command and result table); `docs/spike-p0-01-report.md` section 18 now records the chosen version 3.14.4 instead of "pending".
- Decisions: Python 3.14.4, no 3.12 fallback. `uv python list` shows 3.14.4 installed at `/usr/bin/python3.14`; `uv venv --python 3.14.4` in a temp dir succeeded (exit 0) and reported 3.14.4. Temp dir removed.
- Deviations from the design: none
- Tests: not run (verification task; no code)
- Follow-ups: the interpreter is the system one; uv lists only 3.14.10 as downloadable, so a managed 3.14.4 is not verified as obtainable. Operator should keep the system python3.14 at 3.14.4 or revisit the pin.
## Task 2.2 - V-1: verify cronsim on Python 3.14.4 (2026-11-15)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: none listed; Decision D14 (cron library behind `cron.py`)
- What changed: new throwaway uv project `spikes/v1-cronsim/` (`pyproject.toml`, `uv.lock`, `check_cronsim.py`, `raw-output.txt`, `raw-observations-wildcard-hourly.txt`, `NOTES.md`, `.gitignore`). Not part of the project manifest.
- Decisions: Montevideo has no DST now, so its gap and overlap checks use the 2014 tzdata transitions; the New_York checks use 2026.
- Deviations from the design: none
- Tests: `cd spikes/v1-cronsim && uv run python check_cronsim.py` on CPython 3.14.4, cronsim 2.8: 9 of 9 pass (gap fires once at 03:00, fixed-hour overlap fires once at first occurrence, results strictly after the reference).
- Follow-ups: cronsim passed, so no replacement library is needed. Wildcard-hour expressions (`0 * * * *`) fire in both overlap hours; task 14.1 should decide whether to suppress that. Not verified: `between`, naive datetimes, DOM/DOW combinations, tzdata version.
## Task 2.3 - V-2: verify prompt_toolkit for the Chat_Client (2026-11-15)

- Status: partial
- Spec: pixie-phase0-runtime
- Requirements: 11.9, 11.11
- What changed: new throwaway uv project `spikes/v2-prompt-toolkit/` (`pt_client.py`, `fb_client.py`, `driver.py`, `raw-pt.txt`, `raw-fallback.txt`, `NOTES.md`, `uv.lock`). Not in the project manifest.
- Decisions: no human terminal was available, so the clients ran under a stdlib pty read through the pyte emulator. Results are labelled pty-based in the notes.
- Deviations from the design: none
- Tests: `uv run python driver.py pt_client.py 8` on CPython 3.14.4, prompt_toolkit 3.0.53: (a) 8/8 update above prompt with partial input kept; (b) update <=0.005 s, `/status` <=0.13 s, `/approve` <=0.09 s. Fallback (`fb_client.py`, 8 runs): (b) within 2 s but (a) fails 8/8 (output overwrites the prompt line).
- Follow-ups: prompt_toolkit chosen, no requirements issue for 11.9/11.11. Not verified: real terminal emulator behaviour, resize, paste, long wrapped lines, higher stream rates. Operator commands are in `spikes/v2-prompt-toolkit/NOTES.md`.

## Task 3 - Checkpoint - spike gate (2026-11-15)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: none listed; gate on Decisions D2, D3
- What changed: only this entry. No code, spec or report edits.
- Decisions: none. Open items for the Operator are listed in the task 3 report (17b items, task 2.1 python pin, 2.2 wildcard-hour DST, 2.3 manual terminal check).
- Deviations from the design: none
- Tests: not run. No `tests/` directory exists yet (created by task 4.1).
- Follow-ups: gate passes. `docs/spike-p0-01-report.md` exists, names backend A (Python SDK `openai-codex` 0.169.0), has no pending sections, and records unattended login working (D3 not failed). No `pixie-spike-*` units remain. `.codex-home` is git-ignored and untracked. Secret scan of `spikes/` and `docs/` (excluding `.codex-home`) found no emails, JWT-like, sk-/ghp_-style strings. Long-string matches (40+ hex, 48+ char runs) are in a few files, see report. Task 4 not started.

## Planning - spike-gate decisions recorded in tasks.md (2026-11-20)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: spike report section 17b; decisions D2, D3, D5, D14, D31
- What changed: `tasks.md` annotated with the Operator's gate decisions (tasks 2.1, 4.1, 5.2, 6.4, 6.8, 8.1 to 8.3, 10.1 to 10.3, 10.6, 14.1, 14.5, 17.1 to 17.3, 19.2, 19.4, 19.6); new non-optional sub-task 3.1 (non-blocking approvals spike) added before task 4, dependency graph now waves 0 to 25; Overview reworded so it pins no Python version.
- Decisions: confirmed 17b-1, 3, 4, 5, 6, 7, 9, 12; Python `>=3.14.4,<3.15` (system python3.14, patch mismatch warns); cron overlap rule (a repeated local time fires once, so an hourly wildcard fires 24 times on a 25-hour day); cronsim and prompt_toolkit kept; D5 deferred to unit 17.1.
- Deviations from the design: `SandboxSpec` gains `read_roots`; design line 25 (instruction discovery) is contradicted by spike section 11; J-16 and the setup prerequisite say Python 3.12 or newer. Design and requirements not edited. The cron rule matches design line 513 and Property 6, so it is not a deviation.
- Tests: not run (planning edit); `validate_spec_format` passed on tasks.md.
- Follow-ups: open until 3.1 (17b-2, 17b-10); open until 8.1 (17b-11); Operator actions: read the Terms of Use (17b-8), check prompt_toolkit in a real terminal (V-2), logout/boot checks (D5).

## Task 3.1 - Pre-execution record, before starting (2026-11-20)

- Status: not started (readiness record only)
- Spec: pixie-phase0-runtime
- Requirements: 1.4, 1.5, 8.3, 8.4, 8.15; Decisions D2, D25
- State checked: 3.1 is the next unchecked task (task 3 is checked, task 4 is blocked behind 3.1); no `pixie-spike-*` units are running; `spikes/p0-01/.codex-home` and its `auth.json` are git-ignored; `git status` shows only `tasks.md` and `docs/dev-log.md` modified.
- Open items 3.1 must resolve: 17b-2 (approval handler blocks the SDK reader thread) and 17b-10 (10 s interrupt bound during an approval wait). 17b-11 is deferred to 8.1.
- Questions 3.1 must answer: (a) a non-blocking way to answer approvals through the SDK, (b) a direct app-server client where the Runtime owns the read loop, (c) the `accept` path and whether the command then runs, (d) `CodexClient(config, approval_handler=...)` without private attributes, (e) interrupt during a pending approval within 10 s.
- Stop rule: if a pending approval and a working interrupt cannot coexist, stop and ask the Operator to choose between changing Requirement 8.15 / D25 and a deny-and-resume model.
- After 3.1: remind the Operator of the design amendment batch (read_roots, design line 25, J-16 and setup prerequisite, and 8.15/D25 if needed) before task 4.

## Task 3.1 - Spike non-blocking approvals (2026-11-21)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.4, 1.5, 8.3, 8.4, 8.15; Decisions D2, D25
- What changed: new `spikes/p0-01/run_approval_nb_probe.py`, `run_approval_nb_unit.sh`, `NOTES-3.1.md`, raw `raw/nb-*.redacted.json`; addenda appended to sections 5 and 17b-2 of `docs/spike-p0-01-report.md` (existing text unchanged).
- Result: a pending approval and a working interrupt coexist when the Runtime owns the read loop (direct JSON-RPC client: interrupt 0.009 s; patched SDK reader loop: 0.013 s). Unmodified SDK (handler, thread hand-off, AsyncCodex) does not meet 10 s. Accept runs the command outside the sandbox. `CodexClient(config, approval_handler=...)` works without private attributes. Interrupt cancels the pending approval (`serverRequest/resolved`).
- Decisions: used a minimal own JSON-RPC client in the probe; no choice made about the adapter backend interface.
- Deviations from the design: none new; confirms the design's async `answer_approval` needs a non-SDK reader loop.
- Tests: spike runs only, six transient units, all completed; units cleaned up. No unit tests (spike).
- Follow-ups: design amendment batch still pending (Operator's call); task 5.2 interface decision; not verified: waits >240 s, file-change approvals, network after accept.

## Task 3.1 follow-up - Operator decisions and design amendment batch (2026-11-21)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 1.4, 1.5, 3.16, 8.2, 8.15; Decisions D2, D25, D31
- What changed: task 3.1 marked completed in tasks.md. At the Operator's request, `design.md` amended: `SandboxSpec` gains `read_roots` (named permission profile); instruction isolation relies on `project_doc_max_bytes = 0` plus `explicit` injection (design intro bullet and "Instruction isolation"); J-16, setup prerequisite, `requires-python` line and the overview now say `>=3.14.4,<3.15`; new paragraph on the Runtime-owned read loop for `answer_approval`.
- Decisions (Operator): (1) adapter uses a direct app-server JSON-RPC client with a Runtime-owned read loop; (2) amendment batch applied; (3) `accept` always shows the exact command, never defaulted, no auto-accept; (4) follow-up spike for not-verified approval items runs before task 5.2.
- Deviations from the design: none; the design was changed only per the batch. `requirements.md` untouched (8.15 and D25 unchanged).
- Tests: not run (documentation edit); `validate_spec_format` on design.md passed. Backup of the pre-edit design at /tmp/design.md.bak-pre-batch.
- Follow-ups: follow-up approvals spike (waits >240 s, file-change/MCP approvals, network after accept, `acceptWithExecpolicyAmendment`) before 5.2; requirements.md may need wording for the accept rule (8.x), Operator's call.

## Task 3.1 follow-up - requirements wording and 4.1 pin text (2026-11-21)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 8.3, 8.4, 8.15 (new 8.19); Decisions D2, D25, D31
- What changed: at the Operator's request, `requirements.md` gains criterion 8.19 (exact operation shown, no default answer, no automatic grant; a grant lifts the sandbox for that operation) appended after 8.18 with no renumbering; `tasks.md` task 4.1 now says `requires-python >=3.14.4,<3.15` in its first bullet.
- Decisions (Operator): amend the requirements; correct the 4.1 pin text.
- Deviations from the design: none.
- Tests: not run (documentation edit).
- Follow-ups: the follow-up approvals spike still precedes task 5.2, not task 4.1.
## Task 4.1 - Create the project skeleton (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 15.4, 16.13, 19.1, 20.6; Decision D31
- What changed: `pyproject.toml` (`requires-python >=3.14.4,<3.15`, script `pixie = pixie_runtime.cli:main`, hatchling build, dev group pytest/pytest-asyncio/hypothesis, no audio/transcription/visualizer deps), `.python-version` (3.14.4), `uv.lock`, `Makefile` (`make test`), `src/pixie_runtime/{__init__,cli,clock}.py` (`Clock` ABC, `SystemClock`; `pixie --version` stub), `tests/{unit,property,integration,smoke}/` with `tests/unit/test_skeleton.py`, `.gitignore` (`.pixie-dev/`, `.venv/`, `.pytest_cache/`, `.hypothesis/`).
- Interpreter check: `[tool.uv]` sets `python-downloads = "never"` and `python-preference = "only-system"`, so uv cannot swap in a downloaded 3.14.10 or a managed 3.12/3.13. Verified with `uv python find` -> `/usr/bin/python3.14` (before the venv existed) and `uv run python -c 'import sys;print(sys.version, sys.executable)'` -> `3.14.4 (main, Aug 20 2026, 10:41:58) [GCC 15.2.0]` at `.venv/bin/python` (its `home` in `.venv/pyvenv.cfg` is the system interpreter). Re-run these two commands after any uv upgrade or pin change.
- Decisions: SPDX header is two lines (`SPDX-License-Identifier: AGPL-3.0-or-later`, `Copyright (c) 2026 Pixie project contributors`); the owner's exact copyright name was not specified, so the Operator should confirm it. `Clock` has `now()` (aware UTC) and `monotonic()`; the `FakeClock` lives in the test file for now. Pins are exact in `uv.lock` (pytest 9.2.0, pytest-asyncio 1.5.0, hypothesis 6.170.23); `pyproject.toml` keeps uv's `>=` lower bounds.
- Deviations from the design: none. `pytest.ini_options` sets `asyncio_mode = "auto"`.
- Tests: `make test` (runs `uv run pytest tests/unit tests/property tests/integration`): 3 passed.
- Follow-ups: none. Task 4.2 not started; nothing committed.
## Task 4.2 - Implement configuration and paths (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 2.11, 3.15, 9.11, 15.1, 15.3, 15.6; Decision D2
- What changed: `src/pixie_runtime/paths.py` (`resolve_home`: `PIXIE_HOME`, default `~/.pixie`; `RuntimePaths` layout per design), `src/pixie_runtime/config.py` (schema-driven `pixie.toml` validation rejecting unknown keys and out-of-range values with the dotted key in `ConfigError`; `Config.vault_path` from the single `paths.vault` entry; model and reasoning effort default to `None`; `load_secrets`/`Secrets` with value-free repr and `MissingSecretError` naming only the key), `config/pixie.example.toml` (placeholders, model keys commented), `tests/unit/test_config.py`.
- SPIKE-DEPENDENT (D2, value only): `codex.interface` is `app_server`, not the report's section 7 `sdk`. Reason: the Operator decided after task 3.1 that the adapter uses a direct app-server JSON-RPC client (see the 3.1 follow-up entry and design line ~398). The value is one line in `config.py` (`DEFAULT_CODEX_INTERFACE`) and the example file; the Operator should confirm.
- Decisions: extra ranges the design does not state: `lease_seconds`, `heartbeat_seconds`, `backoff_*` >= 0/1, `heartbeat < lease`, `backoff_min <= backoff_max`; `missed_policy_default` in `skip|catch_up`; `log_level` in `debug|info|warning|error`; path keys must be absolute after `~` expansion; `codex.executable` must be absolute; model and effort are only checked as non-empty strings (no hardcoded value list); a missing `pixie.toml` yields defaults; the secrets file is a flat table of strings.
- Deviations from the design: none. Backend rejection of a model/effort at claim time (2.11) belongs to later tasks.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 31 passed. Property 11-style tests not part of this task; optional 4.10 not done.
- Follow-ups: none. No dependencies added; nothing committed.
## Task 4.3 - Implement the Store schema and DB thread (2026-11-28)
- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 4.1, 4.4, 4.5, 4.7, 5.2, 7.1, 7.11, 8.1, 12.7
- What changed: `src/pixie_runtime/migrations/{__init__,v0001_initial}.py` (all 17 tables, CHECKs, indexes, `one_active_attempt` partial unique index, `tasks` terminal-state trigger, `events` no-update/no-delete triggers; `Migration` with sha256 checksum), `src/pixie_runtime/store.py` (`Store.open(RuntimePaths, Clock)` creates `state/` and starts one `pixie-db` thread; WAL, `synchronous=FULL`, `foreign_keys=ON`, `busy_timeout=5000`; `submit`/`run`/`run_async` run a function in `BEGIN IMMEDIATE`; the deadline is a `Clock.monotonic()` value checked just before `COMMIT`, else `ROLLBACK` and `CommitDeadlineExceeded`; sqlite errors surface as `StoreError`), `tests/unit/test_store.py`.
- Decisions: `Store` is a `StoreError` subclass family (`CommitDeadlineExceeded`, `StoreClosed`); `deadline_from_now()` defaults to 10 s (design 12.3). `apply_initial_schema()` is a minimal stand-in that runs migration 0001 in one transaction and records `schema_migrations` plus `runtime_state.schema_version`. Column defaults the design left open: `conversations.status` 'active', `tasks.repeatable/retries_used/max_retries` 0, NOT NULL on `tasks.timeout_s` and `request`. Terminal trigger fires only when `state` actually changes, so other updates on terminal Tasks stay allowed.
- Deviations from the design: none. Triggers use `RAISE(ABORT)`.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 48 passed (17 new). Deadline tests use a fake Clock, no sleeps; temp dirs via `tmp_path` and `PIXIE_HOME`.
- Follow-ups: task 4.4 should replace `Store.apply_initial_schema` and `_split_statements` with `migrate.py` (iterate `MIGRATIONS`, backup first, one transaction per migration, compare checksums), and add the startup checks (missing Store initialized, pending or newer schema exits 78). `Store.open` currently does not check the schema version. Nothing committed; no dependencies added.
## Task 4.4 - Implement migrate and startup schema checks (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 4.2, 4.3, 4.8, 9.5; Decision D26
- What changed: new `src/pixie_runtime/migrate.py` (`pending_migrations`, `backup_store`, `migrate_store`, `initialize_store`, `check_startup`, `read_schema_version`, `split_statements`; errors `PendingMigrationError` and `NewerSchemaError` with `exit_code == 78` (`EXIT_REFUSED`), `MigrationFailed` naming version and backup, `BackupError`, `ChecksumMismatch`). `store.py`: removed `apply_initial_schema` and `_split_statements`; `Store.open` now runs `check_startup` first. `tests/unit/test_store.py` fixture no longer calls `apply_initial_schema`. New `tests/unit/test_migrate.py` (14 tests).
- Behavior: the startup check and version reads use a read-only SQLite connection, so a refused Store stays byte-identical (tested by hash). Backup goes to `backups/<UTC timestamp>/pixie.db` via the sqlite3 backup API, verified by `integrity_check` plus equal schema version; a failed verification removes the copy. Each migration runs in its own `BEGIN IMMEDIATE` transaction and also writes `runtime_state.schema_version`.
- Decisions: a Store file with no tables counts as missing and is initialized; `migrate_store` on a missing Store initializes it with no backup; with nothing pending it takes no backup; applied-migration checksums are compared before any backup (mismatch raises `ChecksumMismatch`, exit 1); the injected migration tuple is a parameter (default `MIGRATIONS`) for tests.
- Deviations from the design: none. Module is `migrate.py` at package top level, as task 4.1's layout and the task text say (design table lists `store/migrate.py`).
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 62 passed (14 new). Fake Clock, tmp_path and PIXIE_HOME only.
- Follow-ups: the `pixie migrate` CLI command and Doctor wiring (not done here); the Runtime entry point must map `SchemaError.exit_code` to the process exit. Nothing committed; no dependencies added.
## Task 4.5 - Implement the lifecycle table and transitions (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 4.4, 4.6, 5.1, 5.2, 5.13
- What changed: new `src/pixie_runtime/lifecycle.py` (pure: `STATES`, `TERMINAL_STATES`, the read-only `TRANSITIONS` table of 5.13, `is_allowed`, `check_transition`, errors `InvalidState` (code `INVALID_STATE`) and `TerminalState` (code `TERMINAL`), both carrying `current` and `requested`). New `src/pixie_runtime/repo.py` (`apply_transition(conn, ...)` for use inside an open Store transaction, `transition_task(store, clock, ...)` wrapper over `Store.run` with optional commit deadline, `TaskNotFound`). New `tests/unit/test_lifecycle.py` (55 tests).
- Behavior: the check runs before any write, so a rejection writes nothing and raises. A terminal current State always gives `TERMINAL`, including same-State requests. Success updates `state`, `updated_at`, `finished_at` (terminal only), optional `error_category`/`error_message` (written only when given), and appends a `state_changed` Event with payload `{from, to, ...extra}` in the same transaction.
- Decisions: repository functions are in `repo.py` (design component table), not `lifecycle.py`, which stays pure. Unknown target State gives `INVALID_STATE`. Missing Task gives `TaskNotFound` (`NOT_FOUND`). Error fields are not cleared on later transitions (spec silent).
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 118 passed (56 new, all 49 pairs of the table covered, plus rollback on Event failure via a temporary trigger and on commit deadline via fake Clock).
- Follow-ups: mapping `LifecycleError.code` to RPC errors and exit code 1 belongs to later tasks. Property tests 4.6 to 4.9 not done. Nothing committed; no dependencies added.
## Task 4.6 - Write property test for lifecycle closure (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 4.6, 5.1, 5.2, 5.13 (Property 1)
- What changed: new `tests/property/test_lifecycle_closure.py`. Hypothesis (`max_examples=150`) draws sequences of up to 25 requests (the seven States plus unknown names) against a real Store with a fake Clock. A model built from an independently written 5.13 table predicts each outcome. Checks: a permitted request commits and adds exactly one Event; a rejected one raises with the right current and requested States, leaves the Task row unchanged and adds no Event; the stored State is always one of the seven and equals the model; a terminal Task rejects every State.
- Decisions: the Store is a function-scoped fixture shared by examples (each example creates a new Task), so `function_scoped_fixture` health check is suppressed. An unknown target from a terminal Task is expected as `INVALID_STATE`, matching the 4.5 decision.
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 120 passed. No source changes.
- Follow-ups: none. Nothing committed.

## Task 4.7 - Write property test for transition atomicity (2026-11-28)
- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 4.4 (Property 2)
- What changed: new `tests/property/test_transition_atomicity.py`. Hypothesis (`max_examples=200`) draws a permitted transition (all pairs of the 5.13 table, written out independently), a failure point and optional error fields. The failure is injected through a connection wrapper that raises once before or after each of the three statements of `apply_transition` (SELECT, UPDATE, INSERT), or at commit via an already-passed commit deadline on a fake Clock. Checks: the Task row and its Events are identical to the snapshot taken before; then the same transition retried on the same Store commits both the new State and exactly one `state_changed` Event.
- Decisions: failure injected at the connection-wrapper level, not by editing source. Store is a function-scoped fixture shared by examples (health check suppressed), as in 4.6.
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 121 passed. No source changes.
- Follow-ups: none. Nothing committed.
## Task 4.8 - Write property test for Store round trip and crash durability (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 4.1, 4.5, 6.7, 14.6 (Property 3)
- What changed: new `tests/property/test_store_roundtrip_durability.py`. Hypothesis (`max_examples=100`) draws a plan of Conversations, Schedules, Tasks (with valid 5.13 walks), Attempts, Events, Results (with tied `created_at`), Deliveries and Approvals. A short-lived child process (the same module run with `-m`) commits it through the real Store, then starts one more transition in an open transaction and calls `os._exit` before COMMIT (or exits right after the last commit, with no close). The parent reopens the Store and checks every committed row field by field, that each Task shows exactly its committed walk (State and `state_changed` Events agree, torn transition absent), and that Results ordered `created_at DESC` match the expected newest-first sequence.
- Decisions: crash simulated with a child process and `os._exit`, not an in-process abandon, so the WAL is genuinely not checkpointed. No Results-listing function exists yet, so the test orders with SQL `ORDER BY created_at DESC, id DESC`.
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 122 passed (new test about 13 s). No source changes. Fake Clock, temp dirs only, no sleeps.
- Follow-ups: when a results-listing repo function is added, point the ordering check at it. Nothing committed.
## Task 4.9 - Write property test for migration safety (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 4.2, 4.3, 4.8 (Property 4)
- What changed: new `tests/property/test_migration_safety.py` with three Hypothesis tests (120, 120, 100 examples), each in its own `TemporaryDirectory` with `RuntimePaths.resolve({"PIXIE_HOME": ...})` and a fake Clock. (1) Real migration 0001 plus synthetic ones; a failure injected at a random pending version k (it runs a successful statement first, then fails): `MigrationFailed` names k and the backup, recorded version and `runtime_state` stay at the last success, earlier migrations are in ascending order, nothing from k remains, the backup file exists and holds the pre-migrate version. (2) A Store newer than or behind the supported set: `check_startup` raises with exit 78, the Store file hash is unchanged and no backup is made. (3) `Store.open` refuses a newer Store with the file unchanged.
- Decisions: Store-bytes check compares the `pixie.db` hash only. A read-only open of a WAL Store creates `-wal`/`-shm` sidecar files, which I do not treat as modifying the Store.
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 125 passed. No source changes.
- Follow-ups: none. Nothing committed.
## Task 4.10 - Write tests for configuration validation and passthrough (2026-11-28)

- Status: partial
- Spec: pixie-phase0-runtime
- Requirements: 2.11 (Property 24)
- What changed: new `tests/unit/test_config_validation_passthrough.py` (16 cases, example tests). Covers unknown keys, out-of-range values and invalid model or effort values (empty, blank, non-string) rejected with the key named; a rejected config leaves persisted Tasks untouched; unset model and effort stay `None` (no file, section without keys, example config); one set and one unset; example config keeps both keys commented; static scan of `src/pixie_runtime` (py, sql, toml) and the example config for model identifiers. Overlaps with a few tests already in `test_config.py`; left as is.
- Decisions: "unsupported model" cannot be judged by config (the spec forbids a model list in source), so config rejects only empty or non-string values. Whether the backend supports a model is checked by model validation in task 8.2.
- Deviations from the design: none. No source changes; config needed no fix.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 141 passed, 1 skipped.
- Follow-ups: the "no override in the execution request" check against the worker request builder is deferred. The builder does not exist yet; task 6.5 (Worker), on the adapter from task 8.1, owns it. A placeholder test skips until `pixie_runtime.worker` exists. Nothing committed.
## Task 5.1 - Implement redaction and leak detection (2026-11-28)
- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 15.2, 15.5, 15.6
- What changed: new `src/pixie_runtime/redaction.py` with `Redactor` (literal, URL (`quote`, `quote_plus`) and base64 (standard and URL-safe, padded or not) forms replaced by `[REDACTED:key]`, longest form first, idempotent), `Redactor.find_leaks` and `guard` (rescan for configured forms and a few well-known token shapes; a hit calls `on_leak` and raises `LeakBlocked`, which carries sink and key names only), `Redactor.from_secrets` (uses `Secrets.values_for_redaction`), and `RedactingFilter` (message, args and traceback; a leaking record is replaced by a fixed notice). New `tests/unit/test_redaction.py` (15 cases incl. a Store round trip of the Event).
- Decisions: added `repo.record_credential_leak_blocked` (and `EVENT_CREDENTIAL_LEAK_BLOCKED`) because no Store function inserted a free-standing Event; payload is `{"sink", "keys"}` only. Token-shape list (OpenAI-style, GitHub, AWS key id, Slack, bearer) is my choice; the design only says "well-known token shapes". 15.6 (missing credential) is already handled by `Secrets.require`/`MissingSecretError` in config.py; no change.
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 157 passed, 1 skipped. Synthetic values only; no real secrets read.
- Follow-ups: wiring the Redactor into each sink (prompt builder, event persistence, summaries, notifications, RPC, `logging` setup) belongs to later tasks. Property 22 (task 5.5) not written. Nothing committed.
## Task 5.2 - Implement the adapter protocol, capability record and event mapper (2026-11-28)
- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7; Decisions D2, 17b-2, 17b-3, 17b-10, 17b-11
- What changed: new `src/pixie_runtime/adapter/{__init__,base,mapper}.py` and `tests/unit/test_adapter_base_mapper.py` (15 cases). `base.py`: `CodexAdapter` Protocol (design signature, incl. `answer_approval`), `AdapterCapabilities` (all flags false, `instruction_injection` "none", `from_mapping` ignores unknown keys and non-`True` values), `SPIKE_CAPABILITIES` from report section 15, `ExecutionRequest`, `SandboxSpec` (with `read_roots`), `BackendRefs` (`pid`, `pid_start` optional), event kinds, `RefsReporter` (an `on_refs` failure raises `RefsPersistenceError`, later submissions raise `AttemptEnded`). `mapper.py`: `map_raw_event` (total: supported, `unmapped{raw_type}`, `parse_failure` with payload cut to 10,000 chars), Codex app-server wire-string table, `AttemptEventQueue` (ordered per-attempt queue with `seq`, receipt time from the injected Clock, `delivery_lag`).
- Spike outcome relied on: report section 15 flags (backend A) plus the task 3.1 addendum. `output_schema` and `backend_pid_report` are false (not verified). The 3.1 gate did not apply: 3.1 is done, and the Operator chose a direct app-server client with a Runtime-owned read loop, so `answer_approval` and `request_cancel` are in the interface as designed.
- Decisions: the mapper does not call the Redactor; the design places redaction at persistence and notification sinks. The 1 s delivery bound is exposed as `DELIVERY_DEADLINE_SECONDS` and `delivery_lag`; no timer enforces it (enqueue is synchronous). `Decision` is `accept | decline` only, with no default. Table field names (`delta`, `command`, ...) are from the spike notes, not from a schema.
- Deviations from the design: none. No fake adapter built (not in the task text).
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 174 passed, 1 skipped.
- Follow-ups: the follow-up approvals spike (waits >240 s, file-change approvals, network after accept) is not recorded as done; it affects task 8.1 behavior, not this interface. Table entries for `item/*` command, file-change and tool events are left unmapped until 8.1 has real payloads. Nothing committed.
## Task 5.3 - Implement the fake adapter (2026-11-28)
- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 19.8, 2.5, 2.6
- What changed: new `src/pixie_runtime/adapter/fake.py` (`FakeAdapter`, script steps `Emit` and `AwaitApproval`) and `tests/unit/test_fake_adapter.py` (9 example tests). The fake implements the full `CodexAdapter` protocol including `answer_approval` and `request_cancel`. Scripted events arrive in order with `seq` and Clock receipt time; an approval step blocks until answered; `ignore_cancel` makes `request_cancel` a no-op; `liveness`, `alive`, `auth_status`, `models` and `capabilities` are plain settable attributes; `fail_refs_on_call` (1 = thread ref, 2 = turn ref) injects an `on_refs` failure through `RefsReporter`.
- Decisions: a failure on the thread ref makes `submit` raise `RefsPersistenceError` with nothing started; a failure on the turn ref emits one `error` event and the result is `failed` with category `refs_persistence`. An honoured cancel emits `cancel_acknowledged` and ends `interrupted`. Declined approvals do not stop the script; tests read `decisions`. The only awaits on the loop are `asyncio.sleep(0)` yields, not timed sleeps.
- Deviations from the design: none. The protocol was sufficient; no new interface members.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 183 passed, 1 skipped.
- Follow-ups: none. Nothing committed.

## Task 5.5 - Write property test for redaction and leak blocking (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 15.2, 15.5 (Property 22)
- What changed: new `tests/property/test_redaction_property.py` with three Hypothesis tests (200, 200 and 100 examples). They check that redacted output holds no literal, URL-encoded or base64 form of any synthetic credential, that redaction is idempotent and agrees with `guard`, that an unconfigured token-shaped string makes `guard` raise `LeakBlocked` and call `on_leak` with no value in the error, and that `RedactingFilter` emits no credential and records a `log` leak.
- Decisions: secrets are synthetic and prefixed `SYN~`, and filler text excludes `S` and `~`, so removal cannot splice a new occurrence.
- Deviations from the design: none. No bug found in `redaction.py`; no source change.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 188 passed, 1 skipped.
- Follow-ups: none. Nothing committed.

## Task 5.4 - Write property test for event mapping (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 2.2, 2.3, 2.4 (Property 11)
- What changed: added `tests/property/test_event_mapping_property.py`. Two Hypothesis tests (200 and 100 examples) over mixed supported, unsupported and malformed raw events. The first checks totality, one event per input, expected kind, `unmapped` carrying the raw type, `parse_failure` payload at most 10,000 chars, and that input is not mutated. The second pushes through `AttemptEventQueue` with an injected tick Clock and checks delivery order, sequence numbers and non-decreasing receipt times.
- Decisions: "Task State unchanged" is checked as input non-mutation, because the mapper has no access to Task State.
- Deviations from the design: none. No mapper bug found; no source changes.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 188 passed, 1 skipped.
- Follow-ups: none. Nothing committed.

## Task 6.1 - Implement Runtime process startup and shutdown (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 7.10, 9.2, 9.3, 9.5, 4.2
- What changed: added `src/pixie_runtime/runtime.py` (`InstanceLock` flock on `run/runtime.lock`, `Runtime.start/serve/shutdown`, `run_runtime` returning 0, 1, 75 or 78) and `src/pixie_runtime/sdnotify.py` (`READY=1` datagram to `$NOTIFY_SOCKET`, no-op when unset). Startup order: lock, config, `Store.open` (4.4 schema check), new uuid4 `instance_id`, startup steps, `READY=1`. SIGTERM/SIGINT set `shutting_down` (`claims_allowed` false). Tests in `tests/unit/test_runtime_startup.py`.
- Decisions: `add_startup_step` / `add_shutdown_step` hooks let 6.2, 10.x (reconciliation, attempt interruption in 10.5) plug in. Shutdown steps run only if startup completed. Other startup failures return exit 1.
- Deviations from the design: none. Reconciliation, socket bind, Worker and Scheduler are not started here (later tasks).
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 197 passed, 1 skipped.
- Follow-ups: `cli.py` has no `pixie runtime` entry yet; `python -m pixie_runtime.runtime` is the entry point for the unit file (17.1). Nothing committed.
## Task 6.4 - Implement prompt assembly and instruction isolation (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 3.2, 3.3, 3.9, 3.16, 1.12; Decision D2, Operator decision 17b-1
- What changed: added `src/pixie_runtime/prompts.py` (fresh instruction read, `InstructionsUnavailable` with category `instructions_unavailable`, working-directory checks, first-prompt builder in design order, `prepare_execution` with `explicit`/`codex_home`/`inline` strategies, redaction via `Redactor.guard`, `ISOLATION_THREAD_CONFIG` = `project_doc_max_bytes=0`) and `tests/unit/test_prompts.py` (12 tests).
- Decisions: spike strategy `explicit` is used as recorded; `none` or `codex_home` without a home path degrades to `inline`. Empty instructions count as unavailable. `enforce_git_check=False` exists for a development home inside the checkout (design asserts the Git rule only in production mode).
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 209 passed, 1 skipped.
- Follow-ups: `ExecutionRequest` has no thread-config field, so the adapter (task 8.1) must apply `prompts.ISOLATION_THREAD_CONFIG` to the thread config. The Worker (6.5) must catch `InstructionsUnavailable`, fail the Task and notify. Nothing committed.
## Task 6.3 - Implement task, result and unread-result services (2026-11-28)
- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 8.1, 8.10, 11.12, 12.4, 12.7, 13.4, 14.6
- What changed: added `src/pixie_runtime/tasks.py` (`TaskService.create/get/list/resume`, `TaskDefaults.from_config`, `InvalidArgument{field}`, `NotFound`) and `src/pixie_runtime/results.py` (`ResultService.list/get/mark_read/unread_count`, `write_result_file`, `insert_result` for the Worker). Tests in `tests/unit/test_task_result_services.py` (17 cases). Plain classes over the Store; the 6.2 registry can call them directly.
- Decisions: create validates before any write and inserts the Task, its Results_Location and a `task_created` Event in one transaction. `project_dir` is stored as its realpath and must be an existing directory. `kind=chat` requires a Conversation and a root in `projects.allowed_roots` (J-14). `resume` allows only `blocked` to `queued` (terminal gives `TERMINAL`). `mark_read` is idempotent and keeps the first `read_at`; `get` and `list` never mark read. Results carry their Delivery rows. `result.md` is written atomically, 0600, cut at 10 MB. Results_Location directory is created by `write_result_file`, not at task creation.
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 226 passed, 1 skipped. Properties 27 and 29 are separate optional tasks, not written here.
- Follow-ups: `resume` does not yet check the `retry_review` Approval (5.15); add with the approvals service. `tasks.get` returns the Task row only; attempts and events for `tasks show` come with later tasks. Nothing committed.

## Task 6.2 - Implement the RPC server, protocol and single client interface (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 10.1, 10.2, 10.5, 12.3, 20.1, 20.2, 20.3, 20.4, 20.7
- What changed: added `src/pixie_runtime/protocol.py` (NDJSON framing, error codes, constants), `src/pixie_runtime/server.py` (`RpcServer` on `run/runtime.sock`, dir 0700 / socket 0600, `SO_PEERCRED` abort for a foreign uid before reading, `hello{client_type, protocol}` required first, method registry `register(name, handler, mutating=)`, `events.subscribe/unsubscribe` and `publish` push, voice/audio/transcription/speech prefix rejection, 10 s commit deadline in `RequestContext.deadline`, output redaction, `runtime.status`, `attach(runtime)`), and `src/pixie_runtime/client.py` (`RuntimeClient`, `call_once`, `RuntimeUnavailable` within 5 s). `runtime.py`: async startup/shutdown step hooks, `rpc_server` attribute, `run_runtime` attaches the server. Tests: `tests/unit/test_rpc.py`, `tests/integration/test_rpc_runtime.py`.
- Decisions: `client_type` also accepts `doctor` (read-only Doctor_Script client). Unknown methods return `UNSUPPORTED_OPERATION` with `reason=unknown_method`. Unexpected handler exceptions return `INTERNAL_ERROR` (type name only), not in the design list. Mutating handlers that exceed 10 s, or raise `CommitDeadlineExceeded`, return `NOT_REGISTERED`; other Store errors give `STORE_ERROR`. Requests on one connection run concurrently; a disconnect does not cancel in-flight handlers (10.4). Socket bound before READY=1; accepting starts in `serve`.
- Deviations from the design: none beyond the `INTERNAL_ERROR` code and `doctor` client type above.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 254 passed, 1 skipped. Property 31 (task 6.14) not written here.
- Follow-ups: 6.3/6.6 services register via `runtime.rpc_server.register(...)` and must pass `ctx.deadline` to `Store.run_async`. `runtime.auth_status` comes with the adapter auth work. `runtime.status` reports the supported schema version (equal to the Store version once startup passed). Nothing committed.

## Task 6.10 - Write property test for task creation validation (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 8.1 (Property 27)
- What changed: added `tests/property/test_task_creation_validation.py` (Hypothesis, 100 examples, tagged Property 27). It calls `TaskService.create` with project_dir and/or profile set to None or "" and checks that `InvalidArgument` names the missing field and that no `tasks` row exists afterwards.
- Decisions: when both values are missing, either field name is accepted (the service reports project_dir first). Each example uses its own temp dir, Store and fixed Clock.
- Deviations from the design: none. No change to `tasks.py` was needed.
- Tests: `uv run pytest tests/property`: 13 passed.
- Follow-ups: none

## Task 6.7 - Implement the Task_CLI core commands (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.8, 13.10, 10.3, 10.5
- What changed: `src/pixie_runtime/cli.py` now has `status`, `tasks list|show|submit`, `results latest|list|show` and `approvals list`, all through `RuntimeClient`. Exit codes 0, 1 (not found, malformed args, Runtime errors), 69 (Runtime unavailable). Empty lists print `no records`. New `src/pixie_runtime/rpc_tasks.py` registers `tasks.list|get|submit` (submit mutating, passes `ctx.deadline`), `results.list|get`, `approvals.list` and maps domain errors to protocol codes. `runtime.py` `run_runtime` calls `attach_task_methods` (3 lines). Tests: `tests/integration/test_task_cli.py`.
- Decisions: `tasks submit` fills `project_dir` from `projects.default` when omitted; `--profile` is required (no default invented). `tasks.get` returns the Task plus attempts, last 50 events, pending approval count and the Result. `approvals.list` is a read-only query of the existing `approvals` table (pending by default); no approvals service was added. `pixie status` combines `runtime.status` and the pending approval count; worker state, stall reason, auth gate and model fields wait for the services that own them. Argument errors exit 1 (not argparse's 2).
- Deviations from the design: `status` shows fewer fields than the design list (above). `tasks cancel|resume` and other commands belong to later tasks.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 259 passed, 1 skipped.
- Follow-ups: 6.16 validates the 1,000-Task read under 2 s. Nothing committed.

## Task 6.5 - Implement the Worker with leases and result persistence (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 2.5, 2.6, 2.9, 7.1, 7.2, 7.9, 14.1, 14.2, 2.11
- What changed: added `src/pixie_runtime/leases.py` (claim in one transaction with 60 s lease and model/effort, `extend_lease`, `record_refs` write-ahead mapping, `end_attempt`, gates `auth_required` and `fault`, `retry_safety`, `create_retry_review`) and `src/pixie_runtime/worker.py` (`Worker`, `plan_sandbox` stand-in, `attach_worker` using `add_async_startup_step` and `add_async_shutdown_step`, `claims_allowed` bound to the Runtime). Tests in `tests/unit/test_worker.py` (16 cases, fake adapter, injected Clock and sleeper).
- Decisions: Attempt repeatability is derived from the design (no preauthorisation, known profile, no `external_action_begin`); the stored `tasks.repeatable` flag (default 0 in `TaskService.create`) is ignored, otherwise every network failure would go to review. `message_delta` is published but not stored. A leak found in a prompt fails the Task as `policy_violation`. `permission_unenforceable` and `instructions_unavailable` go through `running` (queued cannot reach `blocked`/`failed`), with no backend submit. Failed finishes also get a Result row. Network backoff (2, 4, 8 ... up to 60 s) is held in memory per Task. Adapter errors classify by an optional `category` attribute on the exception.
- Deviations from the design: none. Network failure follows the Operator ruling: re-queue if retry-safe and retries remain, `blocked` with `retry_review` when an external action is recorded, else `failed` (`network`) after max retries.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 16 worker tests pass; at the last run 3 failures remained in `tests/integration/test_conversations_rpc.py` (task 6.6 files, in progress, not touched).
- Follow-ups: `run_runtime` does not call `attach_worker` yet (no real adapter until 8.1). `retry_safety` lives in `leases.py`; 10.x may move it to `recovery.py`. Not covered here: Approval Service, timeout accounting, cancellation, watchdog, recovery. A graceful stop leaves the live Attempt for 10.5. `plan_sandbox` should be replaced by `permissions.py`. The Notifier is a callback (`notify`) until `notifications.py` exists. Nothing committed.
## Task 6.6 - Implement the conversation lane and slash commands (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 3.9, 10.6, 11.1, 11.3, 11.4, 11.5, 11.6, 11.7, 11.8, 11.10, 12.1, 12.2, 12.3, 12.4, 12.7, 12.8
- What changed: new `src/pixie_runtime/conversations.py` (`ConversationService`, `parse_slash`, `register_conversation_methods`, `attach_conversations`, `excerpts_from_context`) registering `conversations.create|list|get|latest_resumable|resume|messages|send_turn|cancel_turn|create_task|command`; `runtime.py` `run_runtime` gets 3 lines calling `attach_conversations`. Lane: per-Conversation FIFO, global slots from `chat.max_concurrent_turns`, `queued`/`position` in the `send_turn` reply plus `turn_queued` push events, `message_delta` streaming, partial replies stored as `partial` (checkpointed at most once per Clock second), thread resume else last N messages with a `context_fallback` event and `context_warning` push, cancel touches only the turn, restart recovery marks unfinished turns `failed(interrupted)`. `delegate` builds the Task context (request, message ids, excerpt snapshot; default delegating message plus six before) and builds "Accepted T-n" only after the Store returned the committed Task. Slash: `/new /resume /task /tasks /status /results /quit` (`register_command` lets later tasks add the rest). Tests: `tests/unit/test_conversations.py` (25), `tests/integration/test_conversations_rpc.py` (3).
- Decisions: chat turns run read-only with approval policy `never`; any approval request is declined and logged as `chat_approval_declined`. `/task` defaults to profile `read-only`. Default selection uses user and assistant messages only (system and task_update entries skipped). `context_json` also carries an `excerpts` snapshot so the Worker needs no Conversation lookup. For `/task` the request is stored as the delegating user message in its own transaction before the Task transaction, so a rejected Task leaves that message but no Task and no confirmation. If thread resume fails at submit, one retry without resume uses the seeded fallback. Chat turns get instructions explicitly when the backend strategy is `explicit`, else inline on a new thread only. The conversation scratch dir is `<home>/conversations/C-<id>`. No host tools are passed to chat turns yet.
- Deviations from the design: none. Host tools (`create_task` etc., hosttools.py) are not part of this task; `delegate` is the structured operation they will call.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 303 passed, 1 skipped.
- Follow-ups: no real adapter is attached to the Runtime yet, so `conversations.send_turn` answers UNSUPPORTED_OPERATION until something sets `runtime.adapter` (or `attach_conversations(runtime, adapter)` is used). `RpcServer.methods` raises TypeError (`frozenset | dict` with `_BUILTIN`) in `server.py`; not touched here. `/schedule /confirm /proposals /discard /approve /deny /cancel` are left to their tasks via `register_command`. Nothing committed.

## Task 6.13 - Write property test for unread results (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 11.12 (Property 29: Unread results)
- What changed: added `tests/property/test_unread_results.py`. Hypothesis (100 examples) runs random sequences of add Result, `get` by id and by task, `list`, `list(unread_only)` and `mark_read` against `ResultService`, with a fresh temp dir, Store and injected tick Clock per example. After each step it checks that `unread_count` equals the Results not explicitly marked read, that the unread list and per-Result `read` flag match the model, and that only `mark_read` changes read state.
- Decisions: none. The test adds Results through `TaskService.create` and `insert_result`.
- Deviations from the design: none. No source changes.
- Tests: `uv run pytest tests/property`: 17 passed.
- Follow-ups: none

## Task 6.11 - Write property test for chat-to-task registration integrity (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 12.1, 12.2, 12.3, 12.4, 12.6, 12.7, 12.8, 13.4 (Property 16)
- What changed: added `tests/property/test_chat_task_registration.py`. Hypothesis (100 examples) drives sequences of intents over two Conversations with `ConversationService` and the fake adapter: valid `delegate`, `/task`, empty/bad-dir/bad-profile requests, ambiguous chat text, an unregistered `/schedule` command and a model reply claiming "Accepted T-999", each optionally with a commit failure injected through a `TaskService` subclass. Checks that acceptance messages and `task_accepted` events match committed Task ids exactly, every Task has one valid originating Conversation, failures and invalid or ambiguous intents add no Task, and no Schedule or proposal rows ever exist.
- Decisions: the commit failure is injected before the write (nothing partial); `/schedule` is not registered yet, so ambiguous scheduling is covered by that rejected command and by plain chat text, both creating no Schedule.
- Deviations from the design: none. No source changes.
- Tests: `uv run pytest tests/property`: 17 passed.
- Follow-ups: once `/schedule` exists (Schedule_Proposal tasks), extend the test with ambiguous scheduling input against the real command. The 10 s "late commit" timeout is not simulated here.

## Task 6.14 - Write property test for voice operations rejected without side effects (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 20.7 (Property 31)
- What changed: added `tests/property/test_voice_rejection_property.py`. Hypothesis (100 examples) starts a real `RpcServer` on a Unix socket in a temp dir and sends methods in the `voice`, `audio`, `transcription` and `speech` namespaces (case variants, leading space, bare namespace, arbitrary suffixes and JSON params) through `RuntimeClient`. Each must fail with `UNSUPPORTED_OPERATION`. A full SQL dump of a seeded Store, the server's method registry and a temp Vault directory are unchanged afterwards. An example test checks that voice-namespace methods cannot be registered.
- Decisions: Scheduler state is not separately checked (no scheduler exists yet); it lives in the Store dump. Uses a fixed Clock and no sleeps.
- Deviations from the design: none. No source changes.
- Tests: `uv run pytest tests/property`: 17 passed.
- Follow-ups: `RpcServer.methods` (server.py) computes `frozenset | dict` and should raise TypeError; not touched here and not used by this test.

## Task 6.12 - Write property test for turn ordering and client detachment (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 10.4, 11.8, 13.3, 20.4 (Property 28)
- What changed: added `tests/property/test_conversation_turn_ordering.py`. Test 1 (100 examples) sends turns in random order across three Conversations with `ConversationService`, the fake adapter, and 1 to 3 concurrent turns. It checks that turns of one Conversation start in arrival order, that each finishes before the next starts, that the concurrency bound holds, and that stored `seq` matches arrival. Test 2 (100 examples) runs a real Runtime and RPC server with two clients. Both clients get identical `tasks.*` and `conversations.*` answers. Client A then disconnects at a random point, sometimes with a `tasks.submit` or `conversations.send_turn` still in flight. Accepted Tasks keep State, request and recorded events, and accepted turns complete.
- Decisions: queries are compared after turns settle, because turns legitimately advance between two queries. Settling uses loop yields and the service's private `_running`/`_waiting`, and the server's `_tasks` as a barrier; no real sleeps.
- Deviations from the design: none. No source changes.
- Tests: `uv run pytest tests/property`: 19 passed.
- Follow-ups: none
## Task 6.8 - Implement the Chat_Client (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 11.1, 11.2, 11.3, 11.4, 11.7, 11.9, 11.10, 11.11, 11.12
- What changed: new `src/pixie_runtime/chat.py` (`ChatSession` logic, `ChatUI` protocol, `PromptToolkitUI`, `run_chat`, `main`); `pixie chat` subcommand in `cli.py` (2 small additive edits); `prompt-toolkit==3.0.53` added with `uv add` (lock updated); `results.mark_read` RPC added to `rpc_tasks.py` (mutating); `server.py` `RpcServer.methods` fixed (`frozenset(_BUILTIN)`, the known frozenset | dict TypeError). Tests: `tests/unit/test_chat.py`, `tests/integration/test_chat_client.py`.
- Decisions: V-2 prompt_toolkit used via `PromptSession.prompt_async` inside `patch_stdout`. Unreachable Runtime exits 69; no tty exits 1. Added client-side `/result <task id>` (shows, then marks read) and `/stop` (calls `conversations.cancel_turn`); `/results` only lists. Resume offer defaults to no. Task updates are rendered from `task.event` (Worker) and `task_update` push events; `message_delta` kinds are skipped.
- Deviations from the design: none. `results.mark_read` had no RPC, so one was added (12 needs "read only after viewing").
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 316 passed, 1 skipped. The real-terminal check was not run (Operator's).
- Follow-ups: nothing publishes Task state-change events yet besides the Worker's `task.event`; `/approve`, `/deny`, `/cancel` come from later tasks (the Runtime answers an unknown-command error until then). Operator reminder: run `V2_LOG=/tmp/v2-pt.log uv run python pt_client.py` in `spikes/v2-prompt-toolkit` in a real terminal. Nothing committed.
## Task 6.15 - Write test for instruction presence and isolation (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 3.2, 3.16 (Property 25)
- What changed: added `tests/property/test_instruction_isolation.py` (3 Hypothesis tests, 100 examples each). (1) `prepare_execution` under `explicit`/`codex_home`/`inline` with a fake repo checkout (`.git`, `AGENTS.md`, `CLAUDE.md` canaries) and a Project_Directory holding an `AGENTS.md` canary: instructions delivered by the strategy and before the Task request, `project_doc_max_bytes=0` in `thread_config`, no canary text, cwd outside repo, Git work tree and Project_Directory. (2) Unsafe working directories (repo, project, outside the home, Git work tree) raise `UnsafeWorkingDirectory`. (3) The Worker with the fake adapter and the default config (git check on): the `ExecutionRequest` carries the instructions per strategy and a safe cwd.
- Decisions: temp dirs per example via `tempfile`; the Worker test drives `asyncio.run` inside the Hypothesis test; instruction text uses plain words so the Redactor never fires.
- Deviations from the design: none. No source changes.
- Tests: `uv run pytest tests/property`: 23 passed.
- Follow-ups: `ExecutionRequest` has no field for `thread_config`, so the Worker path cannot show `project_doc_max_bytes=0` reaching the adapter. The test checks it at `prepare_execution`. The real Codex adapter task must apply `ISOLATION_THREAD_CONFIG` itself or `ExecutionRequest` needs a field; not changed here.

## Task 6.17 - Write test for Task context minimality and thread-as-context (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 2.10, 3.9 (Property 26)
- What changed: added `tests/property/test_task_context_minimality.py` (1 Hypothesis test, 100 examples). It drives a chat turn, adds random user/assistant/system/empty messages, then delegates with the default selection or explicit `message_ids`. It checks the stored Task context holds only `request`, `message_ids`, `excerpts`, and that the selection is the delegating message plus six before it (user/assistant, non-empty) or the chosen ids. It runs the Worker with the fake adapter: no `resume_thread_ref`, a new thread distinct from the chat thread, and only selected message texts in the prompt. A later chat turn is submitted with `resume_thread_ref` equal to the stored chat thread and a prompt of the new text only.
- Decisions: tests use unique fixed-width tokens as message text; no source changes.
- Deviations from the design: none.
- Tests: `uv run pytest tests/property`: 23 passed.
- Follow-ups: the second clause of Property 26 (restored thread, external action counted done only with a recorded Event or verification result) is recovery logic and is not covered here. The Worker has no resume path yet (`resumes` in `claim_next` is unused and `resume_thread_ref` is never set), so "thread reference used on resume" is tested for the chat lane only.
## Task 6.16 - Write unit tests for Task_CLI and Chat_Client (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 11.1, 11.2, 11.9, 11.10, 11.11, 13.1, 13.5, 13.6, 13.8
- What changed: added `tests/unit/test_cli_chat_requirements.py` (27 tests): 5 s default connect limit, silent-peer and refused-socket unreachable errors (exit 69, no Conversation), Conversation id shown first, queued indicator (position, unknown position, cleared on start), `/status` while a reply streams, delta rendering, resume offer accept/decline, Task update rendering, 1,000-Task read under 2 s through CLI/RPC, submit exit codes, malformed/failed commands leave the Store unchanged, empty list, unknown id.
- Decisions: `StubClient` replaces `RuntimeClient` for ChatSession logic tests; CLI tests use a real Runtime on a tmp dir. The only real waits are two 0.1 s connect timeouts and the 1,000-Task wall-clock bound. Cancel, approve/deny and resume mutation commands do not exist yet, so only `tasks submit` exit codes are covered.
- Deviations from the design: none. Source fix in `src/pixie_runtime/chat.py` `_queued`: with an unknown position (None) the dedupe check matched the empty default and suppressed the waiting indicator, violating 11.10. It now shows `[waiting]`.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 347 passed, 1 skipped, 1 failed. The failure is `tests/integration/test_end_to_end_slice.py::test_chat_task_survives_disconnect_and_result_is_read_in_a_new_session` (task 6.9, in progress by another agent). The new file passes alone.
- Follow-ups: none for 6.16.

## Task 6.9 - Wire and verify the end-to-end slice with the fake adapter (2026-11-28)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 10.4, 12.2, 13.3, 19.5
- What changed: `src/pixie_runtime/runtime.py` gains `attach_adapter(runtime, adapter, **worker_kwargs)` (conversation lane plus `attach_worker`) and an optional `adapter_factory` parameter on `run_runtime`. The default (None) is unchanged: no adapter, no Worker. New `tests/integration/test_end_to_end_slice.py`: real RPC socket, `run_chat` with a scripted UI, `cli.main`, fake adapter, fixed Clock, tmp dirs. Flow: `/task` confirmation with T-1, client closes, Worker runs the Task, a new chat shows the unread Result, `/result`, a chat question, then `pixie tasks show 1` and `results latest`.
- Decisions: the Worker idle sleeper is injected as a 5 ms yield (no 1 s poll). `enforce_git_check=False` for the temp project. The same fake adapter serves chat turns and the Worker.
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 348 passed, 1 skipped.
- Follow-ups: task 8.1 supplies the real adapter factory for `run_runtime`. `run_runtime` itself is not run in the test (it needs the main thread for signals); the test uses `attach_adapter`, which `run_runtime` calls. Nothing publishes a wake on submit, so the Worker starts a new Task on its poll interval (1 s in production). Nothing committed.
## Task 6.18 - Thread config on ExecutionRequest and derived tasks.repeatable (2026-11-30)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 3.16, 1.12, 7.5, 7.6; decision 17b-1
- What changed: `ExecutionRequest.thread_config` (default empty) in `src/pixie_runtime/adapter/base.py`, with a docstring saying a real adapter must apply every entry and fail the execution if it cannot (task 8.1 consumes it). `worker.py` fills it from `prepared.thread_config`. `TaskService.create` in `tasks.py` now sets `tasks.repeatable` from `leases.task_is_repeatable`; `repeatable` is `bool | None`, and an explicit False can only narrow the derived value. Migration v0001 untouched.
- Tests: `tests/unit/test_worker.py` adds a Task/Attempt `repeatable` agreement test (read-only, workspace-write, global preauthorisation) and a Worker thread_config test. `tests/property/test_instruction_isolation.py` (Property 25) now asserts `thread_config` on the Worker path. The fake adapter already records whole requests, so it records the field. No existing tests needed changes.
- Decisions: Task insert uses 0 and the same transaction updates it once the id is known, because the rule needs the Task id for task-scoped preauthorisations. The Attempt flag at claim time stays authoritative for `retry_safety`.
- Deviations from the design: none.
- Tests run: `uv run pytest tests/unit tests/property tests/integration`: 353 passed, 1 skipped.
- Follow-ups: the chat path (`conversations.py` `ExecutionRequest`) does not set `thread_config`, so chat turns do not carry decision 17b-1 yet. This was out of scope for 6.18; the Operator may want it added before 8.1. Nothing committed.

## Task 6.19 - Apply the isolation config to chat turns (2026-11-30)

- Status: done
- Spec: pixie-phase0-runtime
- Requirements: 3.16, 3.2, 1.12; decision 17b-1
- What changed: `src/pixie_runtime/conversations.py` `_request` now sets `thread_config=ISOLATION_THREAD_CONFIG`, imported from `prompts.py` (not duplicated). `tests/unit/test_conversations.py` adds an example test with the fake adapter that first and resumed chat turns carry `project_doc_max_bytes=0`. Worker path untouched.
- Decisions: chat already delivers Agent_Instructions itself: `explicit` capability goes to `ExecutionRequest.instructions`, otherwise the text is prepended to the prompt on non-resumed turns. I kept that logic and did not route chat through `prepare_execution`, because that API needs `PromptParts` (Task request, project directory, results location, profile) and builds a Task-shaped prompt.
- Deviations from the design: none.
- Tests: `uv run pytest tests/unit tests/property tests/integration`: 354 passed, 1 skipped. Property 25 not extended; the example test covers the chat path.
- Follow-ups: gap: chat does not use the `codex_home` strategy; a `codex_home` capability degrades to inline injection in chat (same as `prepare_execution` does when no codex_home is given). Chat also skips `check_working_directory` via `prepare_execution` (it calls it directly). Nothing committed.
