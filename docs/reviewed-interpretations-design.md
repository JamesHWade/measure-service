# Proposed retrieval of prior reviewed interpretations as evidence

**Status: design proposal for issue #134; not implemented or approved.** The
current service retains processing evidence, vocabulary annotations
([vocabulary-lookup.md](vocabulary-lookup.md)), and structural tool
applicability ([tool-applicability.md](tool-applicability.md)), but has no
reviewed-interpretation record and no similarity-based retrieval API. Per issue
#134, this note evaluates the six design decisions, recommends a phased path,
and specifies the acceptance tests required for each option before any
implementation begins.

## Executive recommendation

**Recommendation: defer implementation until project sharing
([project-sharing-design.md](project-sharing-design.md), issue #105) and the
first qualified spectroscopy result pack (`measure#55` IR/FTIR or `measure#54`
1D NMR) are in place; then build a bounded two-tier design:**

1. **Service-owned interpretation records** for analyses stored in
   `measure-service`, using one shared assignment/correspondence model aligned
   with `measure#98` and `measure#99` (never a second parallel schema).
2. **A read-only host-library query contract** for institutional or external
   curated reference collections so the service never becomes the system of
   record for third-party spectral libraries or their external access rules.

A summary of the three options evaluated in issue #134 — **build in service**,
**define host-library contract only**, and **defer until prerequisites, then
build the phased two-tier design** — and the concrete test suites each option
requires appears in [Options, recommendation and required tests](#options-recommendation-and-required-tests).

## Existing boundaries this design rests on

These are current implementation facts, not proposed APIs:

| Boundary | Present behavior | Consequence for interpretation retrieval |
| --- | --- | --- |
| Principal isolation | [`server.identity`](../src/measure_service/server.py) scopes every record to `local` or `connect:<GUID>`. Project sharing ([project-sharing-design.md](project-sharing-design.md)) is proposed but not implemented. | Prior interpretations cannot be shared across analysts until #105 lands. Building cross-user retrieval before #105 would either be single-user only or invent an ad-hoc access model. |
| Evidence bindings | Analyses store immutable `input_sha256`, `method_sha256`, `worker_sha256`, package versions and R code MD5 digests. Records carry stable `catalog_id` values (`measure-service:<kind>:<id>`). | Any service-stored interpretation can bind to immutable evidence hashes so a reviewer or auditor can verify the exact processed result behind a precedent. |
| Vocabulary terms | [vocabulary-lookup.md](vocabulary-lookup.md) supports exact-match lookup on explicitly declared published vocabulary terms (`chmo`, `qudt`, `ucum`, `afo`, `prov`, `psi-ms`, `nmrcv`, `local`) with zero existence leaks. | Exact metadata filtering (technique, units, sample role, matrix) can reuse the existing vocabulary index without bundling an ontology reasoner. |
| Numerical boundary | `measure-service` owns schemas, normalization, storage and identity; numerical algorithms belong in `measure` / technique packs (R worker) or `src/measure_methods`. | Technique-specific spectral/peak similarity scoring must be computed by a versioned `measure` backend, never by ad-hoc string or heuristic scoring in MCP handlers. |

## 1. The reviewed interpretation record

A reviewed interpretation is an **immutable, append-only revisioned claim**
attached to one or more existing evidence records. It is distinct from a raw
analysis result (which is computed output) and from an experiment outcome table
(which records scalar measurements).

### Proposed record structure

| Field | Meaning and constraints |
| --- | --- |
| `interpretation_id` | Service UUID; stable `catalog_id` of the form `measure-service:interpretation:<id>`. |
| `revision` | Monotonically increasing integer (`1`, `2`, ...) within an interpretation lineage; earlier revisions are never mutated. |
| `supersedes_interpretation_id` | Optional pointer to the prior revision when updating a claim or status. |
| `claim_kind` | Closed enum: `assignment` (band/peak/feature to chemical substructure or analyte), `identity` (sample/component identification), `classification` (pass/fail/material class), or `rejection` (why a peak, spectrum, or result was ruled out as artifact, contamination, or method failure). |
| `claim` | Typed, technique-scoped structured payload (e.g., peak/band region with explicit units, assigned feature/analyte identifier from a declared vocabulary or local registry, rationale text bounded in length). |
| `evidence_refs` | Nonempty list of immutable bindings to the evidence supporting the claim: `catalog_id`, `analysis_id` or `result_id`, optional feature anchor (`peak_id`, `band_range` with unit, `stream_id`), plus exact `input_sha256`, `method_sha256`, and `worker_sha256` digests. |
| `reviewed_by` | Authenticated immutable principal (`connect:<GUID>` or `local`) who recorded the review action, plus optional caller-declared `reviewer_display` (provenance only, never an identity key). |
| `reviewer_capacity` | Closed enum declaring review standing: `analyst`, `peer_reviewer`, `method_owner`, `qa_reviewer`, or `automated_proposal` (only `proposed` status allowed for `automated_proposal`). |
| `status` | Closed enum: `proposed`, `accepted`, `superseded`, or `withdrawn`. Transitions are append-only revisions requiring an `idempotency_key` and non-empty `reason`. Only a human principal (never an automated proposal) may transition a record to `accepted`. |
| `reviewed_at` | UTC ISO-8601 timestamp recorded by the service at commit time. |
| `vocabulary_terms` | Optional declared vocabulary annotations ([vocabulary-lookup.md](vocabulary-lookup.md)) naming technique (`chmo`), units (`ucum`/`qudt`), sample role (`afo`), or feature identifiers. |

### One unified model with `measure#98` and `measure#99`

To avoid maintaining two incompatible assignment schemas across the ecosystem:

- **Backend evidence objects (`measure#98` cross-run correspondence, `measure#99`
  MS/spectral annotations)** remain the **computed candidate layer**. They emit
  structured feature/peak correspondence graphs, candidate matches, ambiguity
  flags, and quantitative scores, tagged with backend version and algorithm
  parameters.
- **Reviewed interpretations (`measure-service#134`)** sit directly above that
  layer as the **human review and lifecycle layer**. An interpretation references
  the exact computed correspondence/annotation record (`evidence_refs`) and
  records whether a qualified reviewer accepted, superseded, or withdrew a
  specific candidate — or recorded a manual assignment/rejection when no
  computed candidate matched.
- Both layers share the same feature anchor schema (`dataset_id` /
  `acquisition_id`, `analysis_id`, feature coordinates with explicit units, and
  optional published vocabulary identifier). Neither layer duplicates the
  other's responsibility: `measure` never stores workflow review state, and
  `measure-service` never invents peak-matching math.

## 2. Ownership of the library

Three ownership architectures were evaluated:

| Aspect | Option A: Service-stored only | Option B: Host-library contract only | Option C: Phased two-tier (Recommended) |
| --- | --- | --- | --- |
| **System of record** | `measure-service` SQLite store owns all interpretations. | External host owns all interpretations; service only calls a read-only query contract. | Service stores project-scoped interpretations bound to its own analyses; optional read-only host-library adapter queries institutional reference libraries. |
| **Evidence verifiability** | Strong: every precedent links to immutable hashes in the same store. | Weak unless the host mirrors immutable digests and provenance; dead links are hard to detect. | Strong for local/project precedents; explicit `origin: "host_library"` + `verifiable_in_service: false` flag for external host entries. |
| **Institutional libraries** | Poor fit: forces bulk copying of curated external libraries with separate owners and retention rules (explicitly out of scope). | Strong fit: host keeps its own curation, licensing, and retention policies. | Strong fit without bulk import: external curated collections stay in the host behind a bounded contract. |
| **Operational complexity** | Moderate: new tables, migration, recovery, and project-sharing integration. | Low in service, high in host: every deployment must stand up a separate library service just to store one lab's own reviewed runs. | Phased: start with service-stored project interpretations once #105 and one spectroscopy pack land; add the host-library adapter only when an external library consumer exists. |

**Decision**: Adopt **Option C** in two phases, deferred until its
prerequisites exist:

- **Phase 1 (after #105 + first spectroscopy pack)**: Service-owned,
  project-scoped `reviewed_interpretations` bound strictly to immutable analyses
  in the same project.
- **Phase 2 (when an institutional curated library is integrated)**: A bounded,
  read-only host-library query contract (`measure-service.precedent-library.v1`)
  that returns the same candidate envelope marked `source_tier: "host_library"`,
  with strict byte/item caps, no credential forwarding, and explicit provenance
  indicating that the underlying raw record lives outside this store.

## 3. Similarity: backend-computed scores vs exact metadata filters

"Comparable" is never a single universal distance metric. Retrieval must split
strictly into **exact deterministic pre-filters** (service layer) and
**versioned technique-specific numerical comparators** (R backend):

### Stage 1: Exact metadata filters (service layer, no R required)

Executed in SQLite before any numerical comparison, strictly within the caller's
authorized scope:

- **Status filter**: Defaults to `status = "accepted"`. `proposed`,
  `superseded`, and `withdrawn` records are excluded by default and only
  returned if explicitly requested for audit (and prominently labeled).
- **Exact vocabulary filters (#133)**: Exact `(vocabulary, term_id)` matches on
  technique (`chmo`), axis/signal units (`ucum`/`qudt`), sample role (`afo`), or
  explicitly declared matrix/solvent tags.
- **Lineage and structural filters**: Optional exact match on `record_kind`,
  `detector`, `separation`, `experiment_id`, or `sample_id` family.

### Stage 2: Technique-specific numerical similarity (R backend)

Applied only to the bounded candidate set surviving Stage 1, via a dedicated
`measure` / technique-pack worker operation:

| Technique | Candidate comparator in `measure` / pack | Reported score metadata |
| --- | --- | --- |
| IR / FTIR (`measure#55`) | Cosine or Pearson correlation on explicitly matched wavenumber overlap grid (raw or first-derivative, declared explicitly). | `method`, `version`, `score`, `scale` (`[-1, 1]` or `[0, 1]`), `overlap_range_cm_1`, `preprocessing_matched` flag. |
| 1D NMR (`measure#54`) | Chemical-shift / multiplet proximity within declared ppm tolerance, matching nucleus and solvent when declared. | `method`, `version`, `score`, `ppm_tolerance`, `matched_peak_fraction`, `solvent_matched` flag. |
| Chromatography / DAD / MS (`measure#98`, `measure#99`) | Retention proximity (within declared window or retention-index tolerance) combined with UV or MS2 modified-cosine similarity where spectra exist. | `method`, `version`, `retention_delta` + unit, `spectral_score`, `method_comparability` flags. |

**Invariants**:

- Every numerical score reports its exact `comparator_method`, `backend_package`
  and version, `parameters`, and `comparability_warnings` (for example,
  mismatched baseline correction, different axis spacing, or undeclared solvent).
- No learned embeddings, silent preprocessing normalization, or cross-technique
  scores are permitted.
- If a candidate lacks the required numerical payload or overlapping domain, it
  is not scored (or returned with `similarity: null` under exact-metadata-only
  mode when explicitly requested).

## 4. Presentation boundary

A retrieved precedent is **context for a decision**, never computed evidence
and never validation of a new result. Responses must enforce this boundary
structurally:

- Separate top-level sections: `query_target` (the new record being analyzed),
  `precedent_notice` (mandatory scope warning), `retrieval_provenance` (exact
  filter criteria, comparator method/version, candidate pool size within scope),
  and `precedents` (bounded list, e.g. maximum 10 items).
- Every precedent item explicitly separates:
  - `review`: `status`, `revision`, `reviewed_by`, `reviewer_capacity`,
    `reviewed_at`, `supersession_notice` (non-null if superseded/withdrawn).
  - `claim`: `claim_kind` and structured claim payload.
  - `evidence_binding`: `source_tier` (`service_project` or `host_library`),
    `catalog_id`, immutable digests (`input_sha256`, `method_sha256`,
    `worker_sha256`), and `verifiable_in_service` boolean.
  - `similarity`: exact matched filters plus backend score, method, and
    `comparability_warnings`.
- **No automatic application**: Retrieval is strictly read-only. It never writes
  an annotation, assignment, or interpretation onto the query target.
- **Explicit empty outcome**: When no accessible precedent meets the declared
  filters and similarity threshold, return `status: "no_comparable_precedent_found"`
  and `precedents: []` rather than loosening thresholds or returning weak
  near-misses.

### Illustrative response envelope (proposed contract, not implemented)

```json
{
  "profile": "measure-service.reviewed-precedent.v1",
  "status": "found",
  "precedent_notice": "Retrieved precedents are historical reviewed context only. They are not computed evidence for the target record, do not validate a new result, and are never applied automatically.",
  "query_target": {
    "record_kind": "analysis",
    "record_id": "00000000-0000-4000-8000-000000000010",
    "catalog_id": "measure-service:analysis:00000000-0000-4000-8000-000000000010"
  },
  "retrieval_provenance": {
    "exact_filters": {
      "status": "accepted",
      "vocabulary_terms": [
        {
          "vocabulary": "chmo",
          "term_id": "CHMO:0000630"
        }
      ]
    },
    "similarity_method": {
      "name": "ir_first_derivative_cosine",
      "backend_package": "measure.ir",
      "backend_version": "0.1.0",
      "min_score": 0.85
    }
  },
  "precedents": [
    {
      "interpretation_id": "00000000-0000-4000-8000-000000000099",
      "revision": 1,
      "source_tier": "service_project",
      "verifiable_in_service": true,
      "review": {
        "status": "accepted",
        "reviewed_by": "connect:11111111-1111-4111-8111-111111111111",
        "reviewer_capacity": "peer_reviewer",
        "reviewed_at": "2026-11-01T15:30:00+00:00",
        "supersession_notice": null
      },
      "claim": {
        "claim_kind": "assignment",
        "feature_range": [1720.0, 1755.0],
        "feature_unit": "cm-1",
        "label": "ester carbonyl C=O stretch"
      },
      "evidence_binding": {
        "catalog_id": "measure-service:analysis:00000000-0000-4000-8000-000000000002",
        "input_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "method_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
      },
      "similarity": {
        "score": 0.94,
        "scale": "[-1, 1]",
        "overlap_range": [650.0, 4000.0],
        "overlap_unit": "cm-1",
        "comparability_warnings": [
          "Different spectral resolution declared (4 cm-1 vs 2 cm-1)."
        ]
      }
    }
  ]
}
```

## 5. Access, sharing and zero existence leaks (#105)

Precedent retrieval is only useful across a team once shared projects exist.
Access semantics must inherit directly from
[project-sharing-design.md](project-sharing-design.md) (#105):

- **Scope**: Queries run strictly within an explicitly selected `project_id`
  where the authenticated caller holds at least `viewer` role (plus any
  explicitly authorized read-only institutional library project, if configured).
  Omitting `project_id` searches only the caller's private personal project —
  never across all projects.
- **What a caller learns about unreadable interpretations: nothing.** Consistent
  with `measurement_lookup_by_term` ([vocabulary-lookup.md](vocabulary-lookup.md))
  and #105:
  - No global match counts, no "N hidden matches in other projects", no
    redacted reviewer identities or scores, and no timing/score-distribution
    side channels from unauthorized records.
  - A query whose only comparable records live in inaccessible projects returns
    the exact same `status: "no_comparable_precedent_found"`, `precedents: []`
    envelope as a query with zero matches anywhere.
- **Revocation and tombstones**:
  - Tombstoning a dataset or analysis immediately hides any interpretation
    whose `evidence_refs` depend on that record; partial dangling precedents are
    never returned.
  - Revoking a user's project membership invalidates their ability to retrieve
    or page cached precedents at the authorization transaction boundary.
- **Role permissions**: `viewer` can read/retrieve interpretations; `editor` can
  submit `proposed` interpretations; `admin` / `owner` (or an explicitly
  designated reviewer role in a future project-role extension) can record
  `accepted`, `superseded`, or `withdrawn` reviews.

## 6. Evaluation protocol before enabling retrieval

Before precedent retrieval is recommended or enabled by default in any workflow,
it must pass a reproducible held-out evaluation on expert-annotated open
reference data:

### Benchmark composition

1. **In-library held-out set**: Measurements from compounds/classes represented
   in the precedent library (split by distinct sample/run, never the same
   spectrum twice), with ground-truth expert interpretations.
2. **Out-of-library unknowns**: Measurements with no valid precedent in the
   library, testing whether retrieval returns `no_comparable_precedent_found`
   and whether the client abstains appropriately.
3. **Adversarial / misleading-precedent slice**: Structurally similar spectra
   from chemically distinct analytes (e.g., closely related isomers or
   different functional-group environments), plus withdrawn/superseded
   precedents, testing resistance to false precedent transfer.

### Paired protocol and required metrics

Run the exact same client/model, prompt template, and tool catalog in two arms:
**Without precedent retrieval** vs **With precedent retrieval**. Report:

| Metric | Definition | Acceptance direction |
| --- | --- | --- |
| **Expert agreement** | Fraction of in-library held-out cases whose accepted claim matches the expert ground truth. | Must measurably improve with retrieval. |
| **Wrong-but-confident rate** | Fraction of incorrect claims presented without uncertainty/caveat or citing mismatched conditions as confirmatory. | Must not increase (target: decrease) with retrieval. |
| **Misleading-precedent retrieval rate** | Fraction of adversarial/out-of-library cases where a chemically wrong precedent passes the score threshold. | Reported explicitly per threshold to calibrate `min_score` and comparability warnings. |
| **Misleading-precedent adoption rate** | Conditional on a misleading precedent being retrieved, fraction of cases where the client adopts the wrong precedent instead of rejecting it. | Must stay below a predeclared cap; comparability warnings must visibly reduce blind adoption. |
| **Abstention accuracy** | Fraction of out-of-library unknowns that correctly report `no_comparable_precedent_found` and avoid fabricated assignments. | Reported explicitly; loosening thresholds to chase recall is disallowed. |

## First candidate technique

Both **IR / FTIR band assignments (`measure#55`)** and **1D NMR peak
assignments (`measure#54`)** are strong first candidates:

- Both produce routine, discrete, reviewer-verifiable assignments (IR bands in
  `cm-1` with functional-group labels; 1D NMR chemical shifts in `ppm` with
  multiplicity and structural assignments).
- Both have openly licensed reference collections suitable for a held-out
  benchmark (after verifying per-dataset redistribution licenses).
- **Selection rule**: Implement the first precedent comparator for whichever
  technique pack (`measure#55` FTIR or `measure#54` 1D NMR) first lands a
  qualified, evidence-bound analysis result in `measure` and `measure-service`.
  Between the two, **FTIR band assignment (`measure#55`)** is slightly simpler
  as a first comparator (fixed 1D wavenumber grid, well-understood cosine and
  first-derivative correlation metrics, straightforward overlap-range checks),
  while **1D NMR (`measure#54`)** requires solvent-aware shift tolerance and
  multiplet handling.

## Options, recommendation and required tests

| Option | Verdict | Required tests if chosen |
| --- | --- | --- |
| **1. Build service-stored retrieval now (pre-#105)** | **Reject** | Single-principal CRUD and append-only revision tests; status-transition authorization tests (`automated_proposal` cannot self-accept); evidence-digest immutability tests; zero-existence-leak cross-principal tests; R-worker similarity determinism and comparability-warning tests; full backup/restore and read-only store schema tests; held-out A/B evaluation. *Rejected now because pre-#105 sharing is impossible and no qualified FTIR/NMR pack exists yet.* |
| **2. Define host-library contract only** | **Defer to Phase 2** | Strict JSON schema validation for `measure-service.precedent-library.v1` request/response envelopes; bounded byte/item limits and timeout fail-closed tests; untrusted-host malformed-payload rejection tests; verification that host records are always tagged `source_tier: "host_library"` and `verifiable_in_service: false`; zero credential-leak tests; no automatic application tests. *Insufficient alone because labs running `measure-service` locally or on Connect without a separate enterprise library server still need to cite their own reviewed project analyses.* |
| **3. Defer until #105 + first spectroscopy pack, then build phased two-tier** | **Recommended** | **Gate 1 (Prerequisites)**: #105 project sharing tests passing and first qualified FTIR (`measure#55`) or 1D NMR (`measure#54`) analysis contract merged.<br>**Gate 2 (Phase 1 — service project interpretations)**: Append-only revision and idempotency tests; unified `measure#98`/`#99` anchor compatibility tests; project-scoped role & zero-existence-leak tests; tombstone propagation & capture invalidation tests; R-backend similarity reproducibility & threshold/empty-result tests; presentation-boundary contract tests (`precedent_notice`, no mutation on read); held-out A/B evaluation reporting agreement, wrong-but-confident, misleading-precedent, and abstention metrics.<br>**Gate 3 (Phase 2 — optional host library)**: All Option 2 host-library contract tests plus mixed-tier ordering/provenance tests ensuring host precedents remain visually and structurally distinct from service-verified project precedents. |

## Out of scope

- Bulk import or mirroring of external commercial or public spectral reference
  libraries into `measure-service`.
- Training, fine-tuning, or updating model weights on stored interpretations.
- Treating a retrieved precedent as analytical validation, method qualification,
  or automatic peak/band assignment on a new record.
