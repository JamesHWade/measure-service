# Which measurement would change the decision?

**Proposed design for [#3](https://github.com/JamesHWade/measure-service/issues/3).**
Start with one read-only replay. Given an analytical result, recover what
the planner knew when it proposed the next experiment. A later correction
must leave that explanation intact.

## Who owns the decision?

For an externally planned study, one planner owns the campaign. The service
can answer what was measured, how it was processed and what a proposed
measurement could reveal. It can also operate without a planner.

| Owner | Record or decision |
| --- | --- |
| Scientist and review client | State the question, alternatives, losses and limits. Review a proposed action and record acceptance or refusal. |
| Optional inquiry client | Retain claims, assumptions, competing hypotheses, reviewed designs and prospective tests. |
| Campaign planner | Version the intent, track beliefs and pending work, compare feasible actions, reserve resources, consume evidence and decide when to stop. |
| Measurement service | Retain specimen and aliquot links, designs, attempts, actual settings, source data, analyses, uncertainty, corrections and immutable evidence. Report feasibility and resource estimates with their basis. |
| Numerical backend | Compute technique-specific predictions, observation distributions, reconstruction and diagnostics. Keep these calculations independent of storage and transport. |
| Qualified execution adapter | Validate a device-specific request, enforce local limits and reconcile actual execution and acquisition identity. |

The [current synthetic campaign](campaign-runtime.md) remains a standalone
benchmark. It has one pending proposal in a two-coordinate isocratic domain.
Its optional public BO-MCP engine fits from ordered consumed evidence. That
process has no shared account, campaign, database or receipt with an external
planner. Preserve the benchmark for regression tests. Never start a shadow
campaign when an external planner is unavailable.

## What crosses the boundary?

These names describe information to exchange. They do not add MCP tools or
require a shared database. Reuse the existing [experiment records](experiments.md)
and [observation snapshots](observation-evidence.md) where their profiles fit.
The current chromatography acceptance rules cannot grade an NMR experiment.

| Concept | Minimum information to retain |
| --- | --- |
| `ScientificQuestion` and `Hypothesis` | Question revision, alternatives, the decision they affect and what would count against each one. Retain unresolved alternatives. |
| `BeliefState` | Planner's model revision, assumptions, ordered evidence references and uncertainty before the choice. Identify any prior use of those observations. |
| `ExperimentalAction` | Campaign and intent revision, action ID, parent action if any, purpose, specimen requirements, technique, settings with units, replicates, feasibility and cost basis. |
| `ObservationModel` | Versioned prediction of possible outcomes given the action and hypothesis, with noise, detection limits, failure modes, calibration domain and unsupported cases. |
| `Evidence` | Source and snapshot digest, design, specimen or aliquot, attempt and revision, actual settings, raw and analysis identities, outcomes, original units, uncertainty or its absence, quality flags and origin. |
| `DecisionPolicy` | Objective or loss, policy version, candidate set, predictions, score components, selected action or abstention, and the alternatives ruled out. |
| `ResourceBudget` and `StoppingRule` | Hard limits and remaining reservations by resource, actual charges, stop thresholds and reason. A child block draws on its parent allocation. |

Validate ownership at each service. Use scoped references with exact
revisions and content digests. A caller's proposal label or a receipt from a
different system grants no access. Distinguish declared costs, assignments
and exposure from instrument readback or validated calibration.

## A first replay with chromatography

1. Freeze a synthetic question and a [predeclared cohort](observation-evidence.md).
   Require detection of A, B and C, resolution of at least 1.5 for A and B,
   and a run within 10 minutes. Record the baseline, candidate method and evidence snapshot.
2. The proposed run is 8 minutes. The actual method specifies 9 minutes.
   Keep both. A reported resolution of 1.6 meets the resolution rule.
   Missing evidence for C still leaves its detection unknown.
   Analytical acceptance, runtime feasibility and optimizer utility have
   separate meanings.
3. Correct the reported resolution to an observed zero. Under this rule
   the corrected result fails even if another required observation is
   unknown. A censored or failed observation would carry its own state.
   Reopen the first snapshot by digest and reproduce the original assessment.
   The read must create no proposal, execution or charge.
4. In a later writable test, deliver the selected snapshot using the expected
   campaign revision, request key and payload digest. Lose the reply after
   the planner commits. Reconcile the original receipt before any new write.
   The same request consumes once. A changed payload under that key conflicts.
   Reject a stale new action. A correction requires an explicit decision about
   refitting. A physical repeat gets a new attempt ID.

Exercise concurrent delivery, a foreign owner and interruption at each
transition. Keep a failed proposal computation separate from a failed physical
attempt, which may have consumed sample or time. An unknown instrument state
requires reconciliation before resubmission.

## Choose a policy for the question

The planner should be able to change the decision rule independently of the
observation model. For optimization, compare feasible improvement in the
declared objective. For discrimination, compare expected information gain
under a calibrated likelihood. For a decision, compare the expected reduction
in loss from measuring with the loss of acting now. Include stopping in the
comparison. A precise estimate of an irrelevant quantity has no decision value.

For example, assume two equally likely structures, unit loss for a wrong
choice, and a synthetic binary observation with 90% sensitivity and 90%
specificity. Choosing now has expected loss 0.5. Following the observation
lowers it to 0.1. A four-minute experiment therefore offers 0.4 expected loss
reduction, or 0.1 per minute. A signal equally likely under both hypotheses
offers zero. These numbers are synthetic. A real observation model must also account for unresolved peaks,
failures and candidates outside the set.

Apply hard limits first. A declared rate policy can divide expected gain by
positive cost in a specified resource. Subtract cost from benefit only with
an explicit conversion to common utility units. Keep minutes, solvent volume
and specimen mass separate otherwise. Record when there is no feasible action,
when expected net benefit is insufficient, and when unsupported calibration
prevents ranking. Abstaining for lack of support is distinct from reaching
the scientific target.

## Where an inquiry client fits

[Suppose](https://github.com/JamesHWade/suppose) can review a single-setting
design for a mean contrast or a two-action decision. Its exact calculation
provides a small reference case for a planner. The following exchange is
proposed. Neither package needs to depend on the other.

- Pass a retained claim revision, model and design IDs, purpose, candidate,
  repeats, original units, costs, reviewer and rationale into a draft. Respect
  a choice of `none`. Recheck feasibility and versions before acceptance.
  Saving the design neither schedules a run nor freezes a prospective test.
- For eligible measured outcomes, map `observation_id`, `condition`, `outcome`,
  `batch`, `specimen` and `observed_at` to the client's existing importer.
  Supply source, protocol, author, units, role and prior exposure separately.
  Keep the exact snapshot, revisions, statuses and conversion record alongside
  the mapping. Never turn a correction into an independent replicate.
- Decline mappings that would lose a bound or failure state. Keep predictions
  and reconstructions out of measured rows. Assessment requires previously
  unseen evidence. A prospective test also needs a prediction frozen before
  the outcome was available.

The public backend evaluation, decision cases and dispatch belong to
[Suppose #21](https://github.com/JamesHWade/suppose/issues/21),
[#22](https://github.com/JamesHWade/suppose/issues/22) and
[#23](https://github.com/JamesHWade/suppose/issues/23).

## Sequence and evidence for advancing

The campaign chooses which question to pursue. Within it, the planner can
compare whole experiments. Within one experiment it may later compare the
next acquisition block with stopping. Each choice must be reproducible
using only evidence available at that point.

| Stage | Evidence required |
| --- | --- |
| 1. Exchange evidence | Pass the read-only correction, access and recovery cases above. See [#4](https://github.com/JamesHWade/measure-service/issues/4), [#6](https://github.com/JamesHWade/measure-service/issues/6) and [#7](https://github.com/JamesHWade/measure-service/issues/7). |
| 2. Optimize an analytical method | Complete one synthetic proposal, attempt, observation and next decision. Compare with fixed baselines at matched budgets, retaining failures and actual costs. See [#5](https://github.com/JamesHWade/measure-service/issues/5), [#8](https://github.com/JamesHWade/measure-service/issues/8) and [#13](https://github.com/JamesHWade/measure-service/issues/13). |
| 3. Distinguish NMR hypotheses | Test held-out [NMR observations](nmr-verification.md) with detection and false-positive models. A verifier rank or consensus vote alone cannot supply a likelihood. Compare with a fixed experiment order and stopping in [#175](https://github.com/JamesHWade/measure-service/issues/175). |
| 4. Replay sparse acquisition | Test masked PARAFAC on suitable multiway data. For NMR non-uniform sampling, reveal time-domain increments from a full reference. Compare decision error, false peaks and time against fixed schedules without consulting hidden values. See [#176](https://github.com/JamesHWade/measure-service/issues/176). |
| 5. Qualify execution | Require separate simulator and named-device tests for limits, lost acknowledgements and recovery under [#9](https://github.com/JamesHWade/measure-service/issues/9). Offline replay sends no commands. |
| 6. Choose across techniques | After blind paired validation, compare FTIR alone, always adding Raman and requesting Raman selectively. Check specimen linkage, errors on unknowns, abstention and added cost under [#136](https://github.com/JamesHWade/measure-service/issues/136). |

## Replay a synthetic measured table

Run this from a checkout with the service installed. Supply the local
`reviewed-design/1` JSON for the six cooler preparations, with strength in MPa.

```sh
.venv/bin/python examples/coating_evidence.py review.json ./deliveries
```

The [example](../examples/coating_evidence.py) creates a disposable SQLite
registry and reads back the original, a retry, a correction, a second reading
and an independent preparation. File 06 deliberately mixes an observed value
with a result below 5,000 kPa. A numeric importer must decline that selection.
Each export contains ordered member bytes and their SHA-256 digests. The
snapshot ID hashes the concatenated lowercase digests in order.

One attempt represents one acquisition. The local specimen register maps
specimens to independent preparations. The result ID changes on reprocessing.
The specimen, reading number and quantity identify the same measurement.
The example constructs its own observation and snapshot IDs. They are distinct
from analytical acceptance records. The owner check runs on registry reads.
The portable file cannot authenticate a lab or confer access. Conditions,
times, raw inputs and uncertainty are synthetic declarations. The review
provides context only. No planner, instrument, campaign or billing call runs.
