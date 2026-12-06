"""Vocabulary annotations and principal-scoped term lookup tests (#133)."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from measure_service import server, storage
from measure_service.analysis_models import Dataset, Trace
from measure_service.vocabularies import (
    VOCABULARY_PROFILE,
    VocabularyAnnotationSpec,
    annotate_record,
    catalog_id,
    get_record_annotations,
    lookup_by_term,
)


def _trace(trace_id: str = "t1", sample_id: str = "s1") -> Trace:
    return Trace(
        trace_id=trace_id,
        sample_id=sample_id,
        injection_id="inj1",
        channel="ir",
        separation="other",
        detector="FTIR",
        axis_unit="cm-1",
        signal_unit="AU",
        axis=[1700.0, 1740.0, 1780.0],
        signal=[0.1, 0.6, 0.15],
    )


def _local_ctx() -> SimpleNamespace:
    return SimpleNamespace(request_context=SimpleNamespace(request=None))


def test_annotated_dataset_roundtrip_and_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")

    ann_tech = VocabularyAnnotationSpec(
        target_type="record",
        element="technique",
        vocabulary="chmo",
        term_id="CHMO:0000630",
        label="Fourier transform infrared spectroscopy",
        declared_by="analyst",
    )
    ann_unit = VocabularyAnnotationSpec(
        target_type="axis",
        target_id="t1",
        element="axis_unit",
        vocabulary="ucum",
        term_id="cm-1",
        label="reciprocal centimeter",
        declared_by="analyst",
    )

    registered = server.register_dataset(
        "local",
        Dataset(title="FTIR film", traces=[_trace()]),
        annotations=[ann_tech, ann_unit],
    )
    dataset_id = registered["dataset_id"]
    assert registered["catalog_id"] == catalog_id("dataset", dataset_id)
    assert registered["annotation_revision"] == 1
    assert len(registered["annotations"]) == 2
    assert registered["annotations"][0]["term_id"] == "CHMO:0000630"
    assert registered["annotations"][0]["vocabulary_version"] == "2024-06-01"

    # Unannotated dataset with identical traces produces the exact same input_sha256
    unannotated = server.register_dataset("local", Dataset(title="FTIR film", traces=[_trace()]))
    assert unannotated["input_sha256"] == registered["input_sha256"]
    assert unannotated["annotation_revision"] == 0
    assert unannotated["annotations"] == []

    # Inspect dataset returns declared annotations unchanged
    inspected = server.measurement_inspect_dataset(dataset_id, _local_ctx())
    assert inspected["catalog_id"] == catalog_id("dataset", dataset_id)
    assert inspected["annotations"] == registered["annotations"]

    # Lookup finds annotated record by each declared term; unannotated is absent
    by_tech = lookup_by_term("local", "chmo", "CHMO:0000630")
    assert by_tech["profile"] == VOCABULARY_PROFILE
    assert by_tech["matching_mode"] == "exact"
    assert by_tech["returned_count"] == 1
    assert by_tech["matches"][0]["record_id"] == dataset_id
    assert by_tech["matches"][0]["catalog_id"] == catalog_id("dataset", dataset_id)

    by_unit = lookup_by_term("local", "ucum", "cm-1", record_kind="dataset", element="axis_unit")
    assert by_unit["returned_count"] == 1
    assert by_unit["matches"][0]["record_id"] == dataset_id

    # Wrong element filter returns empty
    wrong_el = lookup_by_term("local", "ucum", "cm-1", element="value_unit")
    assert wrong_el["returned_count"] == 0
    assert wrong_el["matches"] == []


def test_unrecognized_vocabulary_and_malformed_id_refused_at_registration():
    with pytest.raises(ValueError, match="Unrecognized vocabulary"):
        VocabularyAnnotationSpec(
            target_type="record",
            element="technique",
            vocabulary="nonexistent-vocab",
            term_id="X:1",
        )

    with pytest.raises(ValueError, match="Malformed identifier"):
        VocabularyAnnotationSpec(
            target_type="record",
            element="technique",
            vocabulary="chmo",
            term_id="CHMO:123",
        )

    with pytest.raises(ValueError, match="Malformed UCUM"):
        VocabularyAnnotationSpec(
            target_type="axis",
            target_id="t1",
            element="axis_unit",
            vocabulary="ucum",
            term_id="{AU",
        )

    with pytest.raises(ValueError, match="target_id is required"):
        VocabularyAnnotationSpec(
            target_type="sample",
            element="sample_role",
            vocabulary="afo",
            term_id="AFR_0001122",
        )


def test_lookup_is_principal_scoped_and_indistinguishable_from_unknown_term(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    alice = f"connect:{uuid.UUID('11111111-1111-4111-8111-111111111111')}"
    bob = f"connect:{uuid.UUID('22222222-2222-4222-8222-222222222222')}"

    server.register_dataset(
        alice,
        Dataset(title="Alice IR", traces=[_trace()]),
        annotations=[
            VocabularyAnnotationSpec(
                target_type="record",
                element="technique",
                vocabulary="chmo",
                term_id="CHMO:0000630",
                declared_by="alice",
            )
        ],
    )

    # Alice sees her match
    alice_res = lookup_by_term(alice, "chmo", "CHMO:0000630")
    assert alice_res["returned_count"] == 1

    # Bob sees the exact same empty shape for Alice's term as for an unknown term
    bob_existing = lookup_by_term(bob, "chmo", "CHMO:0000630")
    bob_unknown = lookup_by_term(bob, "unknown-vocab", "UNKNOWN:9999999")
    assert bob_existing["matches"] == []
    assert bob_existing["returned_count"] == 0
    assert bob_existing["has_more"] is False
    assert bob_existing["next_offset"] is None
    assert {k: v for k, v in bob_existing.items() if k not in ("vocabulary", "term_id")} == {
        k: v for k, v in bob_unknown.items() if k not in ("vocabulary", "term_id")
    }


def test_append_only_annotation_revisions_idempotency_and_pagination(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")

    ids = []
    for idx in range(3):
        rec = server.register_dataset("local", Dataset(title=f"Run {idx}", traces=[_trace()]))
        ids.append(rec["dataset_id"])
        appended = annotate_record(
            "local",
            "dataset",
            rec["dataset_id"],
            [
                VocabularyAnnotationSpec(
                    target_type="sample",
                    target_id="s1",
                    element="sample_role",
                    vocabulary="afo",
                    term_id="AFR_0001122",
                    label="blank role",
                    declared_by="analyst",
                )
            ],
            idempotency_key=f"ann-{idx}",
            reason="declare blank role",
        )
        assert appended["annotation_revision"] == 1

        # Exact retry replays without duplicating
        replay = annotate_record(
            "local",
            "dataset",
            rec["dataset_id"],
            [
                VocabularyAnnotationSpec(
                    target_type="sample",
                    target_id="s1",
                    element="sample_role",
                    vocabulary="afo",
                    term_id="AFR_0001122",
                    label="blank role",
                    declared_by="analyst",
                )
            ],
            idempotency_key=f"ann-{idx}",
            reason="declare blank role",
        )
        assert replay == appended

    # Append a second revision on record 0
    rev2 = annotate_record(
        "local",
        "dataset",
        ids[0],
        [
            VocabularyAnnotationSpec(
                target_type="record",
                element="custom",
                vocabulary="local",
                term_id="local:solvent-blank-v1",
                declared_by="analyst",
            )
        ],
        idempotency_key="ann-0-rev2",
        reason="add local blank tag",
    )
    assert rev2["annotation_revision"] == 2
    assert rev2["total_annotations"] == 2

    fetched = get_record_annotations("local", "dataset", ids[0])
    assert fetched["annotation_revision"] == 2
    assert len(fetched["revisions"]) == 2
    assert [r["revision"] for r in fetched["revisions"]] == [1, 2]

    # Duplicate annotation on a new key is rejected
    with pytest.raises(ValueError, match="already exists"):
        annotate_record(
            "local",
            "dataset",
            ids[0],
            [
                VocabularyAnnotationSpec(
                    target_type="sample",
                    target_id="s1",
                    element="sample_role",
                    vocabulary="afo",
                    term_id="AFR_0001122",
                    declared_by="analyst",
                )
            ],
            idempotency_key="ann-0-dup",
        )

    # Bounded pagination across all 3 records
    page1 = lookup_by_term("local", "afo", "AFR_0001122", offset=0, limit=2)
    assert page1["returned_count"] == 2
    assert page1["has_more"] is True
    assert page1["next_offset"] == 2

    page2 = lookup_by_term("local", "afo", "AFR_0001122", offset=2, limit=2)
    assert page2["returned_count"] == 1
    assert page2["has_more"] is False
    assert page2["next_offset"] is None
    assert {m["record_id"] for m in [*page1["matches"], *page2["matches"]]} == set(ids)


def test_mcp_tools_and_capabilities_publish_vocabularies(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")
    storage.connect().close()

    async def scenario():
        async with create_connected_server_and_client_session(server.mcp) as session:
            caps = await session.call_tool("measurement_registry_capabilities", {})
            assert not caps.isError
            vocab_info = caps.structuredContent["vocabularies"]
            assert vocab_info["profile"] == VOCABULARY_PROFILE
            names = {v["vocabulary"] for v in vocab_info["vocabularies"]}
            assert {"chmo", "qudt", "ucum", "afo", "prov", "psi-ms", "nmrcv", "local"} <= names

            reg = await session.call_tool(
                "measurement_register_dataset",
                {
                    "dataset": {
                        "title": "MCP FTIR",
                        "traces": [_trace().model_dump(mode="json")],
                    },
                    "annotations": [
                        {
                            "target_type": "record",
                            "element": "technique",
                            "vocabulary": "chmo",
                            "term_id": "CHMO:0000630",
                            "declared_by": "mcp-client",
                        }
                    ],
                },
            )
            assert not reg.isError
            dataset_id = reg.structuredContent["dataset_id"]

            got = await session.call_tool(
                "measurement_get_record_annotations",
                {"record_kind": "dataset", "record_id": dataset_id},
            )
            assert not got.isError
            assert got.structuredContent["annotation_revision"] == 1

            found = await session.call_tool(
                "measurement_lookup_by_term",
                {"vocabulary": "chmo", "term_id": "CHMO:0000630"},
            )
            assert not found.isError
            assert found.structuredContent["returned_count"] == 1
            assert found.structuredContent["matches"][0]["record_id"] == dataset_id

            # Verify JSON example in docs/vocabulary-lookup.md validates
            example = json.loads(
                '{"vocabulary": "chmo", "term_id": "CHMO:0000630", "record_kind": "dataset", '
                '"element": "technique", "offset": 0, "limit": 20}'
            )
            checked = await session.call_tool("measurement_lookup_by_term", example)
            assert not checked.isError
            assert checked.structuredContent["returned_count"] == 1

    asyncio.run(scenario())


def test_acquisition_annotation_and_lookup(tmp_path, monkeypatch):
    from measure_service import acquisition_models, acquisition_store

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")

    files = {name: "header\n" for name in acquisition_models.CSV_MEMBER_NAMES}
    files["manifest.dcf"] = "Format: measure-acquisition/1\n"

    def stub_worker(_payload):
        return {
            "profile": "measure-acquisition-inspection/1",
            "summary": {
                "counts": {"samples": 1, "streams": 1, "scans": 1, "arrays": 0},
                "streams": [
                    {
                        "stream_id": "ms1",
                        "injection_id": "inj1",
                        "channel_id": "ch1",
                        "kind": "ms_scans",
                        "time_unit": "min",
                        "mz_unit": "m/z",
                    }
                ],
                "samples": ["s1"],
                "injections": [{"injection_id": "inj1", "sample_id": "s1"}],
                "channels": [{"channel_id": "ch1", "channel_name": "MS1"}],
                "sources": [],
            },
        }

    acq = acquisition_store.register_acquisition("local", files, worker=stub_worker)
    acq_id = acq["acquisition_id"]

    appended = annotate_record(
        "local",
        "acquisition",
        acq_id,
        [
            VocabularyAnnotationSpec(
                target_type="record",
                element="technique",
                vocabulary="psi-ms",
                term_id="MS:1000579",
                label="MS1 spectrum",
                declared_by="analyst",
            )
        ],
        idempotency_key="acq-ann-1",
    )
    assert appended["catalog_id"] == catalog_id("acquisition", acq_id)
    assert appended["annotation_revision"] == 1

    found = lookup_by_term("local", "psi-ms", "MS:1000579", record_kind="acquisition")
    assert found["returned_count"] == 1
    assert found["matches"][0]["record_id"] == acq_id
    assert found["matches"][0]["catalog_id"] == catalog_id("acquisition", acq_id)


def test_legacy_store_without_annotation_tables_reads_cleanly(tmp_path, monkeypatch):
    import sqlite3

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")

    rec = server.register_dataset("local", Dataset(title="Legacy dataset", traces=[_trace()]))
    dataset_id = rec["dataset_id"]

    # Simulate an older store before annotation tables existed
    with sqlite3.connect(storage.db_path()) as con:
        con.execute("DROP TABLE record_annotations")
        con.execute("DROP TABLE record_annotation_revisions")

    inspected = server.measurement_inspect_dataset(dataset_id, _local_ctx())
    assert inspected["annotation_revision"] == 0
    assert inspected["annotations"] == []

    fetched = get_record_annotations("local", "dataset", dataset_id)
    assert fetched["annotation_revision"] == 0
    assert fetched["annotations"] == []

    looked_up = lookup_by_term("local", "chmo", "CHMO:0000630")
    assert looked_up["returned_count"] == 0
    assert looked_up["matches"] == []
