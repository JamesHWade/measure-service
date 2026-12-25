"""Versioned SQLite schema for persisted NMR structure verification sessions."""

from __future__ import annotations

import sqlite3

NMR_SCHEMA_VERSION = 1


def ensure_nmr_schema(con: sqlite3.Connection) -> None:
    """Create owner-scoped NMR verification tables without modifying observed evidence tables."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS nmr_sessions (
      id TEXT PRIMARY KEY,
      owner TEXT NOT NULL,
      title TEXT NOT NULL,
      formula TEXT NOT NULL,
      solvent TEXT NOT NULL,
      request_sha256 TEXT NOT NULL,
      engine TEXT NOT NULL,
      blind_isolation INTEGER NOT NULL CHECK(blind_isolation IN (0, 1)),
      spec_payload TEXT NOT NULL,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS nmr_sessions_owner_order
      ON nmr_sessions(owner, created_at, id);

    CREATE TABLE IF NOT EXISTS nmr_evaluations (
      id TEXT PRIMARY KEY,
      session_id TEXT NOT NULL REFERENCES nmr_sessions(id),
      owner TEXT NOT NULL,
      request_sha256 TEXT NOT NULL,
      response_sha256 TEXT NOT NULL,
      engine TEXT NOT NULL,
      confidence_tier TEXT NOT NULL,
      abstain INTEGER NOT NULL CHECK(abstain IN (0, 1)),
      result_payload TEXT NOT NULL,
      provenance_payload TEXT NOT NULL,
      created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS nmr_evaluations_session_order
      ON nmr_evaluations(owner, session_id, created_at, id);

    CREATE TABLE IF NOT EXISTS nmr_comparisons (
      id TEXT PRIMARY KEY,
      session_id TEXT REFERENCES nmr_sessions(id),
      owner TEXT NOT NULL,
      request_sha256 TEXT NOT NULL,
      response_sha256 TEXT NOT NULL,
      result_payload TEXT NOT NULL,
      provenance_payload TEXT NOT NULL,
      created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS nmr_comparisons_owner_order
      ON nmr_comparisons(owner, session_id, created_at, id);
    """)
