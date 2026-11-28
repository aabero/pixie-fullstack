# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Migration 0001: the whole Phase 0 schema (design: Store, Tables).

Times are INTEGER epoch milliseconds (UTC). Enumerations are CHECK constrained.
"""

from __future__ import annotations

NAME = "initial_schema"

SQL = """
CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at INTEGER NOT NULL,
    checksum TEXT NOT NULL
);

CREATE TABLE runtime_state (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT,
    codex_thread_ref TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at INTEGER NOT NULL,
    last_active_at INTEGER NOT NULL
);

CREATE TABLE turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    seq INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('queued','running','complete','failed','cancelled')),
    codex_turn_ref TEXT,
    error TEXT,
    enqueued_at INTEGER NOT NULL,
    started_at INTEGER,
    ended_at INTEGER,
    UNIQUE (conversation_id, seq)
);

CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    seq INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user','assistant','system','task_update')),
    content TEXT NOT NULL,
    turn_id INTEGER REFERENCES turns(id),
    status TEXT NOT NULL CHECK (status IN ('complete','partial','failed')),
    created_at INTEGER NOT NULL,
    UNIQUE (conversation_id, seq)
);

CREATE TABLE schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('manual','one_off','recurring')),
    cron_expr TEXT,
    run_at INTEGER,
    timezone TEXT NOT NULL,
    missed_policy TEXT NOT NULL DEFAULT 'skip' CHECK (missed_policy IN ('skip','catch_up')),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    next_due_at INTEGER,
    task_template_json TEXT NOT NULL,
    conversation_id INTEGER REFERENCES conversations(id),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('chat','cli','scheduled','manual')),
    request TEXT NOT NULL,
    context_json TEXT,
    conversation_id INTEGER REFERENCES conversations(id),
    schedule_id INTEGER REFERENCES schedules(id),
    project_dir TEXT NOT NULL,
    profile TEXT NOT NULL CHECK (profile IN ('read-only','workspace-write')),
    results_dir TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN
        ('queued','running','awaiting_approval','blocked','succeeded','failed','cancelled')),
    repeatable INTEGER NOT NULL DEFAULT 0 CHECK (repeatable IN (0,1)),
    retries_used INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 0,
    timeout_s INTEGER NOT NULL,
    error_category TEXT,
    error_message TEXT,
    persistence_error TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    finished_at INTEGER,
    CHECK (kind <> 'chat' OR conversation_id IS NOT NULL)
);

CREATE TABLE occurrences (
    schedule_id INTEGER NOT NULL REFERENCES schedules(id),
    due_at INTEGER NOT NULL,
    task_id INTEGER REFERENCES tasks(id),
    status TEXT NOT NULL CHECK (status IN ('enqueued','skipped_missed')),
    created_at INTEGER NOT NULL,
    PRIMARY KEY (schedule_id, due_at)
);

CREATE TABLE schedule_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    kind TEXT NOT NULL CHECK (kind IN ('one_off','recurring')),
    cron_expr TEXT,
    run_at INTEGER,
    timezone TEXT NOT NULL,
    missed_policy TEXT,
    task_template_json TEXT NOT NULL,
    preview_json TEXT,
    preview_hash TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','consumed','discarded','expired')),
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    consumed_at INTEGER,
    schedule_id INTEGER REFERENCES schedules(id),
    CHECK (status <> 'consumed' OR schedule_id IS NOT NULL)
);

CREATE TABLE attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    seq INTEGER NOT NULL,
    instance_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN
        ('claimed','running','awaiting_approval','finished','stale','interrupted')),
    outcome TEXT CHECK (outcome IS NULL OR outcome IN
        ('succeeded','failed','cancelled','timed_out','interrupted','stale')),
    error_category TEXT,
    lease_expires_at INTEGER,
    heartbeat_at INTEGER,
    started_at INTEGER,
    ended_at INTEGER,
    backend_kind TEXT,
    backend_version TEXT,
    backend_pid INTEGER,
    backend_pid_start TEXT,
    codex_thread_ref TEXT,
    codex_turn_ref TEXT,
    model TEXT,
    reasoning_effort TEXT,
    budget_ms INTEGER,
    active_ms INTEGER NOT NULL DEFAULT 0,
    resumes_attempt_id INTEGER REFERENCES attempts(id),
    repeatable INTEGER NOT NULL DEFAULT 0 CHECK (repeatable IN (0,1)),
    shutdown INTEGER NOT NULL DEFAULT 0 CHECK (shutdown IN (0,1)),
    reconciled_at INTEGER,
    UNIQUE (task_id, seq)
);

CREATE UNIQUE INDEX one_active_attempt ON attempts ((1))
    WHERE state IN ('claimed','running','awaiting_approval');

CREATE TABLE attempt_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id INTEGER NOT NULL REFERENCES attempts(id),
    thread_ref TEXT,
    turn_ref TEXT,
    started_at INTEGER NOT NULL
);

CREATE TABLE events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    task_id INTEGER REFERENCES tasks(id),
    attempt_id INTEGER REFERENCES attempts(id),
    conversation_id INTEGER REFERENCES conversations(id),
    type TEXT NOT NULL,
    payload_json TEXT
);

CREATE TABLE cancellation_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    requested_at INTEGER NOT NULL,
    requested_by TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','resolved')),
    resolved_at INTEGER,
    resolution TEXT
);

CREATE TABLE approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    attempt_id INTEGER NOT NULL REFERENCES attempts(id),
    kind TEXT NOT NULL CHECK (kind IN ('backend_operation','protected_vault_edit','retry_review')),
    operation_json TEXT NOT NULL,
    operation_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','granted','denied','withdrawn')),
    created_at INTEGER NOT NULL,
    decided_at INTEGER,
    decided_by_client_type TEXT,
    consumed_at INTEGER
);

CREATE TABLE preauthorizations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_json TEXT NOT NULL,
    operation_hash TEXT NOT NULL UNIQUE,
    scope_task_id INTEGER REFERENCES tasks(id),
    created_at INTEGER NOT NULL
);

CREATE TABLE results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL UNIQUE REFERENCES tasks(id),
    status TEXT NOT NULL,
    summary TEXT,
    result_path TEXT,
    artifacts_json TEXT,
    output_ref TEXT,
    created_at INTEGER NOT NULL,
    read_at INTEGER
);

CREATE TABLE deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    result_id INTEGER NOT NULL REFERENCES results(id),
    channel TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','delivered','failed','skipped')),
    attempted_at INTEGER,
    last_error TEXT
);

CREATE INDEX idx_tasks_state_created ON tasks (state, created_at);
CREATE INDEX idx_tasks_conversation ON tasks (conversation_id);
CREATE INDEX idx_events_task ON events (task_id, id);
CREATE INDEX idx_approvals_status ON approvals (status);
CREATE INDEX idx_results_created ON results (created_at DESC);
CREATE INDEX idx_occurrences_schedule_due ON occurrences (schedule_id, due_at);
CREATE INDEX idx_proposals_status_expires ON schedule_proposals (status, expires_at);

CREATE TRIGGER tasks_terminal_state_guard
BEFORE UPDATE OF state ON tasks
WHEN OLD.state IN ('succeeded','failed','cancelled') AND NEW.state IS NOT OLD.state
BEGIN
    SELECT RAISE(ABORT, 'terminal task state cannot change');
END;

CREATE TRIGGER events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TRIGGER events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;
"""
