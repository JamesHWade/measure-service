"""Versioned SQLite schema for persisted NMR verification, owned 1D/2D spectra, and multimodal constraints."""

from __future__ import annotations

import sqlite3

NMR_SCHEMA_VERSION = 3


_DDL_STATEMENTS: tuple[str, ...] = (
    """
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
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS nmr_sessions_owner_order
      ON nmr_sessions(owner, created_at, id)
    """,
    """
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
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS nmr_evaluations_session_order
      ON nmr_evaluations(owner, session_id, created_at, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS nmr_comparisons (
      id TEXT PRIMARY KEY,
      session_id TEXT REFERENCES nmr_sessions(id),
      owner TEXT NOT NULL,
      request_sha256 TEXT NOT NULL,
      response_sha256 TEXT NOT NULL,
      result_payload TEXT NOT NULL,
      provenance_payload TEXT NOT NULL,
      created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS nmr_comparisons_owner_order
      ON nmr_comparisons(owner, session_id, created_at, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS nmr_1d_spectra (
      id TEXT PRIMARY KEY,
      owner TEXT NOT NULL,
      specimen_id TEXT,
      title TEXT NOT NULL,
      nucleus TEXT NOT NULL,
      solvent TEXT NOT NULL,
      frequency_mhz REAL NOT NULL,
      source_sha256 TEXT NOT NULL,
      curve_sha256 TEXT NOT NULL,
      parser_declaration TEXT,
      processing_settings TEXT NOT NULL,
      excluded_intervals TEXT NOT NULL,
      ppm_axis TEXT NOT NULL,
      intensity TEXT NOT NULL,
      created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS nmr_1d_spectra_owner_order
      ON nmr_1d_spectra(owner, created_at, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS nmr_peak_revisions (
      id TEXT PRIMARY KEY,
      spectrum_id TEXT NOT NULL REFERENCES nmr_1d_spectra(id),
      owner TEXT NOT NULL,
      revision_number INTEGER NOT NULL,
      parent_revision_id TEXT,
      inspection_id TEXT,
      source_kind TEXT NOT NULL,
      rationale TEXT NOT NULL,
      peaks_payload TEXT NOT NULL,
      peaks_sha256 TEXT NOT NULL,
      created_at TEXT NOT NULL,
      UNIQUE(spectrum_id, revision_number)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS nmr_peak_revisions_spectrum_order
      ON nmr_peak_revisions(owner, spectrum_id, revision_number, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS nmr_window_inspections (
      id TEXT PRIMARY KEY,
      spectrum_id TEXT NOT NULL REFERENCES nmr_1d_spectra(id),
      owner TEXT NOT NULL,
      ppm_lo REAL NOT NULL,
      ppm_hi REAL NOT NULL,
      request_sha256 TEXT NOT NULL,
      result_sha256 TEXT NOT NULL,
      result_payload TEXT NOT NULL,
      created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS nmr_window_inspections_spectrum_order
      ON nmr_window_inspections(owner, spectrum_id, created_at, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS nmr_2d_planes (
      id TEXT PRIMARY KEY,
      owner TEXT NOT NULL,
      specimen_id TEXT NOT NULL,
      aliquot_id TEXT,
      material_label TEXT,
      title TEXT NOT NULL,
      experiment TEXT NOT NULL,
      f2_nucleus TEXT NOT NULL,
      f1_nucleus TEXT NOT NULL,
      sign_convention TEXT NOT NULL,
      solvent TEXT NOT NULL,
      status TEXT NOT NULL,
      source_sha256 TEXT NOT NULL,
      plane_sha256 TEXT NOT NULL,
      parser_declaration TEXT,
      payload TEXT NOT NULL,
      created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS nmr_2d_planes_owner_specimen
      ON nmr_2d_planes(owner, specimen_id, created_at, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS nmr_modality_evidence (
      id TEXT PRIMARY KEY,
      owner TEXT NOT NULL,
      specimen_id TEXT NOT NULL,
      aliquot_id TEXT,
      material_label TEXT,
      modality TEXT NOT NULL,
      status TEXT NOT NULL,
      source_sha256 TEXT NOT NULL,
      evidence_sha256 TEXT NOT NULL,
      payload TEXT NOT NULL,
      created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS nmr_modality_evidence_owner_specimen
      ON nmr_modality_evidence(owner, specimen_id, modality, created_at, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS nmr_multimodal_evaluations (
      id TEXT PRIMARY KEY,
      owner TEXT NOT NULL,
      specimen_id TEXT,
      request_sha256 TEXT NOT NULL,
      response_sha256 TEXT NOT NULL,
      confidence_tier TEXT NOT NULL,
      abstain INTEGER NOT NULL CHECK(abstain IN (0, 1)),
      result_payload TEXT NOT NULL,
      provenance_payload TEXT NOT NULL,
      created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS nmr_multimodal_evaluations_owner_order
      ON nmr_multimodal_evaluations(owner, created_at, id)
    """,
)


def ensure_nmr_schema(con: sqlite3.Connection) -> None:
    """Create owner-scoped NMR tables using execute() so BEGIN IMMEDIATE stays active."""
    for stmt in _DDL_STATEMENTS:
        con.execute(stmt)
