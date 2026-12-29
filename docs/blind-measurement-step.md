# Open one blind measurement after it is approved

This example runs one blind choice on synthetic data. The service states how
often each experiment would give each outcome under each hypothesis. A planner
picks an experiment and a campaign owner approves the pick. The service checks
that approval with the planner, then opens that result and no other.

An approval here opens one synthetic file. It does not authorize an instrument
run, reserve any specimen or record any spending.

| Case | Hypotheses | Experiments | Resources | Needs |
| --- | --- | --- | --- | --- |
| [Batch B-42](../examples/batch_identity_case.json) | Three products | HRMS, FTIR, Raman, 13C NMR | mg, minutes | The base install |
| [NMR isomers](../examples/nmr_blind_step_case.json) | Four structures | HSQC, HMBC, NOESY | minutes | The `nmr` extra |

## Run it

Write the offer. This step uses no network:

```sh
python examples/blind_measurement_step.py offer examples/batch_identity_case.json > offer.json
```

Someone else then freezes starting beliefs, writes `choice.json` and has the
owner approve a review that contains the exact offer, beliefs and choice. Keep
that `review.json` and the receipt the planner returned.

Open the approved result. Use the key of a campaign member and a planner address
you trust, over HTTPS or loopback, ending in `/api/v1/`:

```sh
BO_MCP_API_KEY="$MEMBER_KEY" python examples/blind_measurement_step.py reveal \
  offer.json choice.json examples/batch_identity_sealed.json outcomes/ \
  --review review.json --receipt receipt.json \
  --planner-url http://127.0.0.1:8010/api/v1/
```

The command prints the path of the outcome file. An approved choice of `none`
prints `No experiment was chosen. Nothing was opened.` and writes no file.

Each case has a sealed file beside it with the hidden results and the answer.
Whoever makes or approves the choice should not read it.

## What is checked before the sealed file is read

1. The choice names this offer's SHA-256 and an experiment offered as feasible,
   or `none`.
2. The review's bytes match `review_sha256` in the receipt.
3. The planner returns the same receipt with status `committed`. The request does
   not follow redirects.
4. The review names the campaign, specification and intent version in the receipt.
   It contains the exact bytes of the offer and the choice, and the starting
   beliefs that the choice names.
5. This output folder has no outcome for another choice from the same offer.

A failed check stops the command with a message, before it reads the sealed file.
An exact retry checks the approval again and returns the saved outcome without
opening anything. The service does not check resource limits, which belong to
the planner's policy.

These checks cover the command. A person who has the sealed file can still read
it or use another output folder, so the blinding depends on who holds that file.

## The files

Each digest covers the exact bytes of a file, so don't reformat one.

| File | Written by | Contents |
| --- | --- | --- |
| `blind-measurement-offer/1` | This service | Question, hypotheses, experiments with their resources and possible outcomes, counts, assumptions and a SHA-256 commitment for each hidden result |
| `blind-measurement-choice/1` | The planner | `offer_sha256`, `belief_sha256`, `experiment`, `policy` and `reason` |
| `blind-measurement-outcome/1` | This service | `offer_sha256`, `choice_sha256`, `review_sha256`, `receipt_id`, `experiment`, `status`, `outcome`, `details` and the opened entry |

`counts[experiment][hypothesis][outcome]` divided by its row total estimates the
probability of that outcome if the hypothesis is true. The offer contains no
prior, loss or recommendation.

A run with status `completed` has one of the outcomes offered for that
experiment. A run with status `failed` has none. The counts do not model failed
runs and assume that failure is unrelated to the hypothesis.

These files replace the `nmr-blind-*/1` versions, which are no longer read.

## Where the outcomes come from

`assumptions.reading` in the case says how a hidden result becomes an outcome.

With `declared_label`, the counts are written in the case and the sealed entry
already holds the outcome. Batch B-42 uses this. Its counts are invented, and a
script drew its hidden results from those counts for a randomly chosen product.

With `nmr_2d_plane`, the counts come from simulated planes and the sealed entry
holds a peak list. The service scores the plane against every structure with the
scorer used by `measurement_nmr_verify_multimodal`. The outcome is the best
structure if it leads by at least `margin` points, and `unresolved` otherwise.
The simulated and hidden planes go through the same rule. An acquired plane with
no peaks is `completed` and `unresolved`.

## What the numbers mean

Nothing here is calibrated on real measurements. In the NMR case, the detection
rates, false peak rates and times are illustrative. The shift errors, 0.4 ppm for
1H and 4.5 ppm for 13C, round the RMS error of the `physics_fallback` engine on
29 other synthetic textbook-shift cases.

The NMR counts are not conditioned on a 1D spectrum. Shift errors affect 1D and
2D data alike, so a prior taken from a 1D fit would count the same error twice.

Use this example to test the exchange between programs. Choosing experiments for
real samples needs rates measured on held-out data, as described in
[measurement planning](measurement-planning.md).
