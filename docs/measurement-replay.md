# Which evidence informed the decision?

A scientist reviews a nine-minute chromatography run. A revised analysis later
changes the reported resolution of B from 1.6 to zero. The two reports describe
one attempt. The original decision should still show the evidence the scientist
had at the time.

## Replay the correction

From an installed checkout, run the [replay](../examples/measurement_replay.py).

```sh
python examples/measurement_replay.py
```

Setup writes a temporary SQLite store over stdio MCP. It freezes the first
snapshot and a synthetic review decision before writing the correction. A fresh
server then reads both snapshots, their observation records, the experiment
and the selected attempt revision. The example checks that the database bytes
are unchanged by the reads. Each run generates new local IDs.

| Check | Original | After reprocessing |
| --- | --- | --- |
| Intended / actual method | 8 / 9 min | 8 / 9 min |
| Within the 10 min limit | Yes | Yes |
| Meets the 5 min preference | No | No |
| Resolution of B, minimum 1.5 | 1.6 | 0 |
| Evidence for required C | Missing | Missing |
| Analytical acceptance | Unknown | Not accepted |

The original decision requests review of C. After correction, B alone fails
the resolution criterion even though C remains unknown. The corrected result
names its predecessor. Both retain the same attempt ID and revision, while the
result, observation and snapshot IDs change. Neither version supplies a physical
measurement. The actual method is a simulator declaration.

### Use the response in another client

Read the [portable report](reference-data/measurement-replay.json) without a
server. Validate its `decision` object against the
[version 1 example schema](../examples/measurement_decision.schema.json).
The report includes summaries of both observations. Its IDs refer to a temporary
example store and cannot be resolved in a different installation.

Compare the requested planner, campaign, revisions, action and decision against
the returned scope. Resolve the referenced snapshot from the measurement
service. Compare its ID, digest, contract and complete member list in the
service's canonical order. Keep any separate model training order explicitly.
An authorized reader needs the original snapshot even when a newer analysis
is available. The [observation contract](observation-evidence.md) describes the
identity and origin rules.

This narrow schema describes a simulated review. The choice, reason and
12 remaining minutes are fixture inputs. This example checks references against
a known scope. It cannot authenticate a planner, grant access, reserve resources
or prove delivery to an external campaign.

For a separate planner process and an independently retained decision digest,
[inspect the campaign or recover the original decision](planner-inspection.md).
The read-only example also checks the intended and actual settings.

## When would another measurement be worth its cost?

Run the [coating example](../examples/coating_decision.py) with the installed
`measure_methods.coating_reference` module. It uses only the Python standard
library for the calculation and runs independently of the chromatography example.

```sh
python examples/coating_decision.py
```

The [fixture](../examples/coating_decision.json) records the posterior and
16 reference benefits from the [Suppose example](https://github.com/JamesHWade/measure-service/issues/8).
Compare strength at 160 °C and 140 °C after 60 minutes. The four alternatives
use one or six independent preparations at either temperature. Six preparations
are available. A tie offers a choice of one alternative.

| Purpose | Penalty for 160 °C | Cost per alternative | Expected result |
| --- | --- | --- | --- |
| Estimate the difference | — | 0 MPa² | Either six-preparation option |
| Estimate the difference | — | 0.12 MPa² | Stop |
| Choose a protocol | 7 MPa | 0.01 MPa equivalent | Stop |
| Choose a protocol | 8 MPa | 0.01 MPa equivalent | Either six-preparation option |

The estimated difference is about 7.991 MPa. With a penalty of 8 MPa the choice
is close enough that another measurement could change it. The script checks
variance reduction for estimation and numerically integrates the reduction in
expected decision loss for this fixed Student-t example. It compares gross
benefits within 1e-9 in the stated units, subtracts each total cost once and
compares recommended IDs as a set. Zero available preparations gives a separate
infeasibility reason. No choice here authorizes an experiment.
