# Choose one NMR experiment without seeing the results

This example runs one blind choice on synthetic data. The service states how
often each 2D experiment would point to each candidate structure. Someone else
picks an experiment. The service then opens that plane and no other.

It needs the optional `nmr` dependencies. It uses no network, instrument or
service database.

```sh
.venv/bin/python -m pip install '.[nmr]'
.venv/bin/python examples/nmr_blind_step.py offer examples/nmr_blind_step_case.json > offer.json
```

Write `choice.json`. Replace both digests with the SHA-256 of the offer file and
of the file that records the starting beliefs:

```json
{
  "version": "nmr-blind-choice/1",
  "offer_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "belief_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "experiment": "HMBC",
  "policy": "Equal prior, unit loss, ignore minutes",
  "reason": "Largest expected loss reduction"
}
```

Then open the chosen plane:

```sh
.venv/bin/python examples/nmr_blind_step.py reveal offer.json choice.json examples/nmr_blind_step_sealed.json outcomes
```

The command prints the path of the outcome file. The [case](../examples/nmr_blind_step_case.json)
is public. The [sealed file](../examples/nmr_blind_step_sealed.json) holds the
planes and the answer, so whoever makes the choice should not read it.

## The files

| File | Written by | Contents |
| --- | --- | --- |
| `nmr-blind-offer/1` | This service | Structures, experiments, minutes, assumptions, counts and a SHA-256 commitment for each hidden plane |
| `nmr-blind-choice/1` | The planner | `offer_sha256`, `belief_sha256`, `experiment`, `policy` and `reason` |
| `nmr-blind-outcome/1` | This service | `offer_sha256`, `choice_sha256`, `status`, `outcome`, the score of each structure and the opened plane |

Each digest covers the exact bytes of a file. `belief_sha256` names the starting
beliefs recorded before the choice. The service checks its form and cannot check
the file it names. An `experiment` of `none` opens nothing and has no outcome.

`counts[experiment][structure][outcome]` comes from simulated planes. Divide by
`n_planes` to estimate the probability of that outcome if the structure is the
true one. The offer contains no prior, loss or recommendation.

## How a plane becomes an outcome

The service scores the plane against every structure with the scorer used by
`measurement_nmr_verify_multimodal`. The outcome is the best structure if it
leads by at least `margin` points. Otherwise it is `unresolved`. The simulated
and hidden planes go through the same rule.

- An acquired plane with no peaks is `completed` and `unresolved`. Its
  probability is part of the table.
- A failed run has status `failed` and no outcome. The table does not model
  failures and assumes they are unrelated to the structure.

An exact retry returns the saved outcome. A different choice for the same offer
fails if it uses the same output folder. A person with the sealed file can still
read it or use another folder, so the blinding depends on who holds that file.

## What the numbers mean

The detection rates, false peak rates and times are illustrative. The shift
errors, 0.4 ppm for 1H and 4.5 ppm for 13C, round the RMS error of the
`physics_fallback` engine on 29 other synthetic textbook-shift cases. Real
spectra have not been used to check any of them.

The table is not conditioned on a 1D spectrum. Shift errors affect 1D and 2D
data alike, so a prior taken from a 1D fit would count the same error twice.

Use this example to test the exchange between programs. Choosing experiments for
real samples needs rates measured on held-out spectra, as described in
[measurement planning](measurement-planning.md).
