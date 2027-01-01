# Bench protocol: fixed against ramp–hold–ramp–hold gradient

**Status: planned. No injection has been made.** Everything predicted here comes
from archived Sample7C runs and simulation. Someone at an instrument has to run
it.

The [offline study](lc-method-discovery-results.md) predicts that a
ramp–hold–ramp–hold gradient separates Sample7C about 1 min faster than the best
three-ramp gradient. This protocol tests three things:

1. Does each gradient separate all seven compounds, injection after injection?
2. Is the faster one still faster when it runs?
3. Was Experiment 124 a good gradient that the model wrongly rejects?

On a new column it needs 16 to 21 hours of instrument time: 1.5 for the clock, 7
to 12 for scouting, 1 for blanks and 6.5 for the comparison.

## The gradients

| Gradient | Time (min) | Acetonitrile (%) | Cycle (min) | Predicted resolution, 5–95% | Chance of 1.5 |
| --- | --- | --- | --- | --- | --- |
| Three ramps | 0, 6.65, 7.31, 9.13 | 15.9, 34.7, 83.9, 83.9 | 20.38 | 1.72–3.26 | 99% |
| Ramp–hold–ramp–hold | 0, 0.68, 4.98, 7.29, 8.36 | 15.9, 28.5, 28.5, 95.8, 95.8 | 19.61 | 1.72–3.11 | 99% |
| Experiment 124 | 0, 0.50, 9.25, 12.52 | 8.6, 28.0, 59.6, 78.1 | 23.77 | 0.13–1.82 | 15% |

Three ramps is the best of the study's seven fixed shapes. Those seven together
got the same search effort as ramp–hold–ramp–hold. The predicted difference is
0.77 min per cycle. The ranges come from `measure_separation_probability()` and
include the early peak described below.

Cycle time includes 2 min of flush, 7.25 min of return and re-equilibration, and
2 min for the autosampler. That is the 11.25 min the study assumed.

### The early peak

**These aren't the gradients from the first study.** That study assumed an
unnamed early peak that stays at 0.92 min. In the archive it moves with the
starting solvent, from 0.87 to 0.97 min. Six archived runs that started at 17.5%
to 19.5% acetonitrile, close to the first study's gradients, showed it next to
terpyridine. Its measured resolution there was 1.43 to 2.05, against a limit of
1.5. A bench test of those gradients could have turned on this small peak and not
on the shape of the gradient.

So this search calibrates the early peak like the seven named compounds. It also
works to a resolution of 1.8 instead of 1.5 in all 64 of its draws. Each gradient
must then pass 95% of quadratic draws and 90% of Neue–Kuss draws, instead of 90%
and 80%. We tried margins of 1.5, 1.7 and 1.8. Counting the calibrated peak, the
first study's gradients pass 77% and 82% of simulated draws. The new ones pass
96% and 98%, and take 0.5 and 0.7 min longer.

**It could still be close.** The model expects this peak to be 0.07 min wide at
these starts. The two nearest archived runs, starting at 15.7% and 16.4%, showed
0.14 min and measured resolutions of 1.98 and 1.67. At that width, these gradients
would reach about 1.75. Both start alike, so the peak can't tell them apart. The
blank decides whether it counts, as described [below](#the-comparison).

## Before the comparison

### 1. Record the system

Write down the instrument, column (chemistry, size, particle, serial number),
temperature, detector wavelength and data rate, tubing, and mobile-phase
preparation. The archive gives water and acetonitrile, each with 0.1% formic
acid, 0.4 mL/min, and 2 µL injected in acetonitrile. It doesn't give the column
or its temperature.

Retention doesn't carry over from one column to another. **The gradients above
only apply to the column that produced the archive.** On any other column, use
steps 2 to 4 to find new ones. The rest of the protocol stays the same.

### 2. Measure the clock

- **Hold-up time.** Inject an unretained marker such as uracil or thiourea three
  times at 50% acetonitrile. Use the mean apex time and its standard error.
- **Tubing.** Replace the column with a zero-volume union and inject the marker
  again. The scripts count tubing as part of the hold-up time. If it is more than
  a tenth of it, stop and set a detector delay in `measure` first.
- **Dwell time.** With the union in place, add 0.1% acetone to solvent B and run a
  linear gradient three times. The delay in the detector trace is the dwell time.

The archive can't replace this step. Its retention data do not determine the
hold-up time ([measure #360](https://github.com/JamesHWade/measure/pull/360)).

### 3. Scout

Run the ten archived scouting gradients that start below 23.6% acetonitrile and
seven of the others. [`scouting.csv`](reference-data/lc-bench/scouting.csv) lists
all 30, with these 17 first. Assign peaks by UV spectrum, mass or single-compound
injections, never by predicted time.

`measure` fits the dwell time from these runs. **If it differs from the measured
dwell time by more than 0.1 min, stop and find out why.**

### 4. Choose the gradients and freeze them

[Search for both gradients](#commands) at a resolution of 1.8. If any search finds
nothing, lower the target by 0.1 and search for both again, down to 1.5. Both
gradients must come from the same target.

Then check each one with both retention laws, as the study did. Each must pass 95%
of quadratic draws and 90% of Neue–Kuss draws. If either misses, run the other 13
scouting gradients and search again.

**Expect to need all 30 runs, and possibly the lower target.** We rehearsed this
step on the archive, three searches for each gradient, taking the hold-up time as
0.50 min:

| Scouting runs | Target | Found | Quadratic draws passed | Neue–Kuss draws passed | Accepted |
| --- | --- | --- | --- | --- | --- |
| 17 | 1.8 | 6 of 6 | 97–98% | 67–70% | 0 of 6 |
| 30 | 1.8 | 0 of 6 | – | – | – |
| 30 | 1.7 | 6 of 6 | 96–98% | 97–99% | 6 of 6 |

With 17 runs the search trusted its own model too much. Those gradients pass only
88–92% of quadratic draws from the 30-run model, and the second law caught it.
With 30 runs, a few of the 64 draws have a very wide early peak, and no search
reached 1.8 on all of them. We added the lower target after seeing that.

Commit the new `protocol.json`, predictions and run order before the first
scored injection. Fix the integration settings then too.

## The comparison

Inject one blank of the sample solvent with each gradient. Then run six blocks
of three injections, in the order in
[`injections.csv`](reference-data/lc-bench/injections.csv). Each block has the
three gradients in a different order, so all six orders are used once.

- Record every peak that the integration reports, named or not. Call an unnamed
  peak `blank` if the blank for that gradient shows it within 0.05 min, and
  `unnamed` otherwise. Decide this before the first scored injection.
- Leave a compound's time and width blank if it is merged or missing. It then
  counts as unresolved.
- Mark an injection invalid only for an instrument fault, and give the reason.
  Decide this before looking at the separation. Keep its row. Rerun it at the end
  of its block as a new row that names the one it replaces.

## The rule

The score of an injection is the lowest resolution of any neighboring pair that
includes a named compound: 1.18 × the time difference ÷ the sum of the two widths
at half height. Peaks called `blank` don't count. The report also gives every
score with them included.

| Result | When |
| --- | --- |
| Pass | mean − 3.006 × standard deviation is at least 1.5 |
| Fail | three or more of the six injections are below 1.5 |
| Inconclusive | anything else, including fewer than six valid injections |

A pass means 95% confidence that at least 90% of injections would reach 1.5, if
resolution varies normally between injections. Three failures in six would
happen less than 2% of the time for a gradient that good.

- **Both pass:** use the one with the shorter measured cycle.
- **One passes:** use that one.
- **Neither passes:** adopt neither.

Six injections are enough if scatter is what the archive suggests. Five repeats
of one archived gradient varied by about 2% in the resolution of its closest named
pair, and by 4% for an early unnamed peak. At 2%, a true mean of 1.7 almost always
passes. At 4%, it passes about half of the time, and 1.8 passes 90% of the time.

Experiment 124's gradient is also the drift check. If any compound's time moves
by more than 0.05 min across the six blocks, the report says so. In the archive,
repeats stayed within 0.02 min.

## What it can show

- A pass applies to this sample on this column. It doesn't show that
  ramp–hold–ramp–hold gradients are better in general. In
  [88 new simulated cases](lc-fixed-shape-results.md), adding that shape to the
  seven fixed ones saved a median of 0.00 min.
- Experiment 124's archived resolution was 2.75, from one run. `measure` gives it
  a 15% chance of reaching 1.5. If it passes six times, the model is too
  pessimistic there. If it doesn't, the archived run may have been lucky.
- Three gradients are too few to say how well predicted chances match real ones.

## Commands

These need Python 3.13 with the study's packages, and R with `measure` at
[#361](https://github.com/JamesHWade/measure/pull/361) or later. Planning and
scoring need only the Python standard library.

```sh
cd scripts/lc_discovery
BENCH=../../docs/reference-data/lc-bench
WORK=/tmp/lc-bench
CASE=$WORK/cases/sample7c
```

**On a new column.** Put the scouting runs in `$CASE/methods.csv` and
`$CASE/peaks.csv`, with the columns that `prepare_bench.R` writes. Include the
early peak as `unnamed early peak` if the runs show one. Here the measured
hold-up time is 0.52 min with a standard error of 0.004.

```sh
Rscript export_bench.R $WORK/cases 0.52 0.004 $WORK/models.json
echo '{}' > $WORK/truth.json
python study.py laws $BENCH/search.json $WORK
python study.py search $BENCH/search.json $WORK
python study.py verify $BENCH/search.json $WORK
```

If a row in `verified-verification.json` has `"found": false`, lower both numbers
under `search_rules` in `search.json` by 0.1 and repeat the last two commands.
Otherwise the file lists three searches for each gradient. Copy the shortest one
that is `accepted` into `protocol.json`, then predict and plan:

```sh
Rscript predict_bench.R $CASE 0.52 0.004 $BENCH/protocol.json $BENCH
python bench.py plan $BENCH/protocol.json $BENCH
```

**After the runs.** Keep the filled tables in their own folder, because `plan`
writes empty ones.

```sh
python bench.py score $BENCH/protocol.json RECORD_FOLDER
```

**To reproduce the gradients above**, start from the archive. It has no measured
hold-up time, so the search uses the five clocks that the first study assumed.

```sh
Rscript prepare_bench.R $CASE
Rscript export_models.R $WORK/cases $WORK/models.json
```

Continue with `study.py` as above, then predict with a hold-up time of 0.50 and
a standard error of 0.05.

The searches may not repeat to the last digit. We froze the gradients, then ran
these commands again with a later build of `measure`. Its fits differed by about
1 part in 10⁸. The three ramp–hold–ramp–hold searches came out the same. The
three-ramp searches gave 20.34, 20.37 and 20.38 min, where they had given 20.38,
20.44 and 20.63 min. The frozen gradient is the 20.38 min one in both. We kept it
instead of choosing again after a rerun. That favors the faster gradient by
0.04 min of the 0.77 min predicted.

## Files

| File | Contents |
| --- | --- |
| [`protocol.json`](reference-data/lc-bench/protocol.json) | Frozen gradients, design, seed and rule |
| [`search.json`](reference-data/lc-bench/search.json) | Search settings for the two gradients |
| [`pump.csv`](reference-data/lc-bench/pump.csv) | Pump tables with flush and re-equilibration |
| [`scouting.csv`](reference-data/lc-bench/scouting.csv) | Pump tables for scouting a new column |
| [`injections.csv`](reference-data/lc-bench/injections.csv) | Run order, with columns to fill in |
| [`peaks.csv`](reference-data/lc-bench/peaks.csv) | Empty peak table |
| [`predicted-resolution.csv`](reference-data/lc-bench/predicted-resolution.csv) | Predicted resolution and chance of reaching 1.5 |
| [`predicted-peaks.csv`](reference-data/lc-bench/predicted-peaks.csv) | Predicted times, widths and ranges |

Sample7C data come from Haddadnia and others (2026),
[Zenodo 22109729](https://doi.org/10.5281/zenodo.22109729), CC BY 4.0.
