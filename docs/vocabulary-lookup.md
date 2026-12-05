# Vocabulary annotations and term lookup

Stored records (`dataset`, `acquisition`, `analysis`, and `result`) can carry
optional, explicitly declared identifiers from published analytical
vocabularies. Nothing is inferred from titles, column names, or file names:
every stored term records its vocabulary name, checked release version, and
declarer (`declared_by`). Unannotated records remain valid and simply do not
appear in term lookups.

## Recognized vocabularies

`measurement_registry_capabilities` and `measurement_capabilities` both publish
the deployment's recognized vocabularies under `vocabularies`:

| Vocabulary | Full name | License | Default version | Owner | Identifier pattern |
| --- | --- | --- | --- | --- | --- |
| `chmo` | Chemical Methods Ontology | CC BY 4.0 | `2024-06-01` | `core` | `^CHMO:[0-9]{7}$` |
| `qudt` | QUDT Quantities, Units, Dimensions and Data Types | CC BY 4.0 | `2.1.40` | `core` | `^(quantitykind\|unit):[A-Za-z][A-Za-z0-9._-]*$` |
| `ucum` | Unified Code for Units of Measure | UCUM License | `2.1` | `core` | Printable ASCII, no whitespace, balanced `{}` / `[]` |
| `afo` | Allotrope Foundation Ontology | CC BY 4.0 | `2024-09` | `core` | `^AF[EOPQRX]_[0-9]{7}$` |
| `prov` | W3C PROV Ontology | W3C Software and Document License | `2013-04-30` | `core` | `^prov:[A-Za-z][A-Za-z0-9_-]*$` |
| `psi-ms` | HUPO PSI-MS Controlled Vocabulary | CC BY 4.0 | `4.1.150` | `pack` | `^MS:[0-9]{7}$` |
| `nmrcv` | nmrCV NMR Controlled Vocabulary | CC BY 4.0 | `1.1.0` | `pack` | `^NMR:[0-9]{7}$` |
| `local` | Explicit local term namespace | Local declaration | `local` | `core` | `^local:[a-z0-9][a-z0-9._-]*$` |

At registration (`measurement_register_dataset`) or annotation append
(`measurement_annotate_record`), unrecognized vocabularies and malformed
identifiers are rejected with a validation error. Prefer an explicit
`local:<slug>` identifier over an approximate published match.

## Design decisions

1. **Exact-match lookup only**: `measurement_lookup_by_term` matches exact
   `(vocabulary, term_id)` pairs (with optional `record_kind`, `element`, and
   `vocabulary_version` filters). Parent/child ontological traversal is
   intentionally omitted so the service does not bundle third-party ontology
   graphs or run a reasoner at request time.
2. **Append-only annotation revisions on immutable records**: Base records
   (`datasets`, `acquisitions`, `analyses`, `experiment_results`) remain
   immutable and retain their original numerical `input_sha256`. Initial terms
   supplied to `measurement_register_dataset` are recorded at
   `annotation_revision = 1`. Later additions through
   `measurement_annotate_record` require an `idempotency_key` and append
   `annotation_revision = latest + 1` without rewriting earlier revisions.
3. **Principal-scoped isolation without existence leaks**: Lookup queries are
   scoped strictly to the authenticated caller (`owner`). No global or
   cross-principal totals are returned. A second principal querying a term that
   only another principal has annotated receives the exact same empty page
   (`matches: []`, `returned_count: 0`, `has_more: false`, `next_offset: null`)
   as for an unknown term. When project sharing ([project-sharing-design.md](project-sharing-design.md))
   is introduced, lookup scope can widen explicitly to authorized project
   memberships without changing the response schema.
4. **No built-in JSON-LD export**: Responses return canonical structured JSON.
   External catalogs that require JSON-LD or site-specific RDF schemas can
   project the `(vocabulary, term_id, vocabulary_version)` triples without
   coupling the service to an external context document.

## Stable catalog identifiers

Each record carries a deterministic `catalog_id` of the form:

```text
measure-service:<record_kind>:<record_id>
```

where `<record_kind>` is one of `dataset`, `acquisition`, `analysis`, or
`result`.

- **Within one store and across exact backup/restore** ([store-recovery.md](store-recovery.md)):
  `catalog_id` is preserved verbatim because the underlying UUID record IDs are
  copied unchanged.
- **Across portable batch snapshot export/import into a new store** ([batch-snapshots.md](batch-snapshots.md)):
  importing into a fresh store allocates new local record IDs (and therefore
  new local `catalog_id` values), while `import_origin` preserves the reference
  to the archived source ID.

## Example lookup payload

```json
{
  "vocabulary": "chmo",
  "term_id": "CHMO:0000630",
  "record_kind": "dataset",
  "element": "technique",
  "offset": 0,
  "limit": 20
}
```

## Limits and scope

- Maximum 64 annotations per registration or append call; maximum 256
  annotations per record; maximum 50 matching records per lookup page.
- No ontology hosting, semantic/free-text search, or inferred vocabulary
  assignment is performed.
