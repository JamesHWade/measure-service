# One more gradient shape: ramp–hold–ramp–hold did not earn a place

**Everything here is simulated. No result is measured evidence, and no method
below is claimed to be better on an instrument.**

The [first study](lc-method-discovery-results.md) noticed, after its search,
that flexible gradient programs often reduced to ramp–hold–ramp–hold (RHRH). We
tested that on new synthetic laboratories: does adding RHRH to the seven fixed
families help when the total budget stays the same?

**No.** Across 88 new worlds, adding RHRH saved a median of **0.00 min per
injection cycle** (95% interval 0.00 to 0.05). We had set 0.25 min as the least
that would justify it. It raised the share of accepted searches by 0.011
(−0.034 to 0.061), against a limit of 0.10. Neither search released a program
that failed in the simulated laboratory. Both benefits are settled below their
limits, so the seven families stay as they are.

Two other results matter for future work:

- **The pattern is common, but it rarely helps.** RHRH gave the shortest program
  in 114 of 231 successful searches. In half of the worlds, adding it changed
  cycle time by 0.05 min or less. A few worlds saved more than a minute, and how
  many depended on the random draws.
- **A stricter pass rate does not fix a wrong model.** On the same programs, the
  stricter rule removed 3 of 18 false accepts and rejected 452 more good
  programs.

![Cycle time saved in each simulated world for five comparisons. Most worlds sit near zero when RHRH is added, and the median is far below the 0.25 minute limit.](reference-data/lc-fixed-shape/saved-by-case.png)

*Each dot is one world. Black marks show the median and its 95% interval.*

## What was frozen

The [declaration](reference-data/lc-fixed-shape/declaration.json) fixed the
worlds, seeds, budgets, acceptance rule, metrics and decision rule in commit
`70da85f`, before any new world was generated. The seeds of the first study were
used only for development.

**Worlds.** We drew 180 worlds from the first study's recipe. The 30 scouting
gradients could calibrate 88 of them, and only these decide. A separate transfer
group uses a wider recipe: five to eight analytes, and larger spreads in
retention, column clock, efficiency and peak width. We drew 80 and could
calibrate 22. The archived Sample7C case is reported on its own because the
pattern was first seen there.

**Searches.** RHRH has seven free parameters, the same as three ramps. Seven or
eight families shared one total budget, so each family got less when RHRH was
added. Every search used the same differential evolution, with three repeats per
world. The task, limits and simplification match the first study.

**Decision rule.** RHRH had to save 0.25 min of median cycle time or gain 0.10
in accepted share, with at most 0.05 more runs releasing a failing program. The
first study asked 1.0 min of a new structure and 0.25 min of a search component.
RHRH adds no parameters over three ramps and no new optimizer, so we used the
smaller limit. It is also just above the 0.2 min that simplification may give
back. A part counts as settled only when its whole interval lies on one side of
its limit. Intervals resample worlds.

**Margin.** Development worlds showed that the number of parameter draws in the
search matters more than the pass rate demanded afterward:

| Search draws | Resolution asked of each draw | Accepted at 95% | False accepts | Good programs rejected | Mean loss, min |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 32 (first study) | 1.50 | 13 | 1 | 9 | 40.9 |
| 32 | 1.55 | 18 | 2 | 5 | 35.0 |
| 32 | 1.60 | 20 | 3 | 4 | 34.1 |
| 64 | 1.50 | 21 | 1 | 3 | 28.0 |
| **64** | **1.55** | **24** | **0** | **1** | **21.0** |
| 64 | 1.60 | 23 | 0 | 1 | 22.6 |
| 128 | 1.50 | 24 | 0 | 0 | 21.2 |

*Seven fixed families at the larger budget, one search in each of 27 development
worlds. Loss is 60 min when no method is accepted, otherwise the cycle time plus
60 min if the method fails.*

We chose 64 draws at resolution 1.55. Acceptance then needs 95% of 500 unseen
quadratic-law draws and 90% of Neue–Kuss draws at resolution 1.5, up from 90%
and 80%. The program must also stay inside its calibrated range, as before.

## Adding RHRH

Each row covers 264 searches: 88 worlds, three repeats. Program evaluations
averaged 28,200 at the 7× budget and 4,100 at 1×.

| Search | Found | Accepted | False accepts | Median cycle, min |
| --- | ---: | ---: | ---: | ---: |
| Seven families, 7× budget | 224 | 196 | 0 | 15.76 |
| Seven families and RHRH, 7× | 231 | 199 | 0 | 15.76 |
| Flexible structure, 7× | 227 | 193 | 0 | 15.62 |
| Seven families, 1× budget | 218 | 204 | 0 | 16.42 |
| Seven families and RHRH, 1× | 217 | 204 | 0 | 16.27 |
| Three ramps alone, 1× | 211 | 180 | 0 | 15.76 |
| RHRH alone, 1× | 219 | 194 | 0 | 15.83 |
| Flexible structure, 1× | 220 | 189 | 0 | 15.71 |
| Flexible, warm start, 1× | 217 | 189 | 0 | 16.01 |

Medians in this table cover different worlds, because each search solved its own
set. The comparisons below pair them by world. Ten worlds gave no program in any
search.

| Comparison | Worlds | Median saved, min (95% interval) | Change in accepted share | Result |
| --- | ---: | ---: | ---: | --- |
| **Add RHRH to seven families, 7×** | **63** | **0.00 (0.00 to 0.05)** | **+0.011 (−0.034 to 0.061)** | **Does not earn its place** |
| Add RHRH to seven families, 1× | 66 | 0.00 (−0.06 to 0.01) | 0.000 (−0.034 to 0.034) | Does not earn its place |
| RHRH alone instead of three ramps, 1× | 59 | 0.00 (−0.01 to 0.09) | +0.053 (0.004 to 0.106) | Inconclusive |
| Flexible instead of seven families, 7× | 60 | 0.15 (0.02 to 0.27) | −0.011 (−0.072 to 0.049) | Inconclusive |
| Flexible instead of seven and RHRH, 7× | 63 | 0.05 (0.02 to 0.08) | −0.023 (−0.068 to 0.019) | Does not earn its place |
| Warm start for flexible, 1× | 59 | −0.16 (−0.24 to −0.12) | 0.000 (−0.057 to 0.053) | Does not earn its place |

Only the first row decides. The others use the same limits for description. A
world counts when both searches had at least two accepted repeats.

**A median could hide a few large gains, so we declared a check for them.** The
mean saving was 0.07 min (−0.02 to 0.15). Ten of 63 worlds saved at least
0.25 min and three lost that much. One saved more than a minute and one lost
more than a minute. Half of the worlds changed by 0.05 min or less.

**The shape itself is common.** It was the most frequent final shape of the
flexible search, 63 of 227 programs. But a shallow ramp can do nearly the same
job as a hold, and the three-ramp family already allows that. RHRH as the only
shape was accepted a little more often than three ramps as the only shape. That
advantage disappeared once the other families were available.

**The warm start hurts.** In the first study this arm also changed the optimizer.
Here both searches use differential evolution, and the best fixed program enters
the first population. Spending half the budget on fixed families cost more than
the better start returned.

## Old and new acceptance rules on the same programs

Counts cover every search, so programs from one world are not independent.

| Worlds | Search margin | Found | Good | Rule | Accepted | False accepts | Good rejected |
| --- | --- | ---: | ---: | --- | ---: | ---: | ---: |
| Primary | This study | 1,984 | 1,983 | First | 1,973 | 1 | 11 |
| | | | | Stricter | 1,748 | 0 | 235 |
| Primary | First study | 464 | 441 | First | 369 | 0 | 72 |
| | | | | Stricter | 195 | 0 | 246 |
| Transfer | This study | 366 | 357 | First | 366 | 9 | 0 |
| | | | | Stricter | 354 | 9 | 12 |
| Transfer | First study | 96 | 88 | First | 91 | 8 | 5 |
| | | | | Stricter | 47 | 6 | 47 |

*Good means that at least 90% of 500 simulated injections in the true laboratory
pass.*

With this study's search margin, all nine false accepts in the transfer group
came from one world, and the stricter rule kept every one. Those programs passed
at least 95% of unseen draws. In the laboratory, one passed only 39% of
injections. All draws surround the same wrong model, so asking more of them to
agree does not reveal the error.

The full new pipeline cost a median of 0.05 min (0.04 to 0.08) against the first
study's pipeline. In the primary worlds it bought no safety that we can measure,
because the old pipeline made no false accept there either. With another draw
seed, described below, the old pipeline made 2 in 216 and the new one still made
none.

## Transfer worlds

Adding RHRH saved a median of 0.01 min (0.00 to 0.06) in the 13 transfer worlds
that both searches solved. Accepted share changed by −0.030 (−0.091 to 0.000).
The result agrees with the primary group, but it rests on few worlds. Only 28%
of the drawn worlds could be calibrated, so the group leans toward easier ones.

Each transfer world draws its analytes from the seven archived ones with
replacement, then varies each draw on its own. In 20 of the 22 searched worlds,
at least two analytes are variants of the same archived one. So these worlds
change the number of analytes more than the range of chemistry.

In Sample7C, two of three searches with RHRH were accepted, at a median of
19.0 min. None of three without it were. The pattern was first seen in that
case, so it is not new evidence.

## The draw seed matters more than we expected

*This check was added after we saw the results.*

Every world uses the same random numbers for its search draws, as in the first
study. In the 46 worlds with four or five usable clocks, our new seed happened
to neglect the shortest hold-up time, 0.45 min. With five clocks it got 2 of the
first 32 draws and 8 of 64, where about 6 and 13 are expected. The same gap
repeats across those worlds, so resampling worlds cannot show its effect.

We therefore repeated three of the searches in the 88 primary worlds with the
development seed, which covers the clocks more evenly. Nothing else changed.

| Adding RHRH to seven families, 7× | Frozen seed | Development seed |
| --- | ---: | ---: |
| Worlds compared | 63 | 70 |
| Median saved, min | 0.00 (0.00 to 0.05) | 0.01 (0.00 to 0.06) |
| Change in accepted share | +0.011 (−0.034 to 0.061) | +0.030 (0.000 to 0.064) |
| Mean saved, min | 0.07 (−0.02 to 0.15) | 0.29 (0.13 to 0.49) |
| Worlds saving at least 1 min | 1 | 6 |
| Worlds losing at least 1 min | 1 | 0 |
| False accepts, both searches | 0 | 0 |

**The declared answer is the same with either seed.** The rare large gains are
not settled. With the development seed, six worlds saved between 1.4 and 5.1 min.
All six had long methods without RHRH, about 18 min per cycle or more, against a
median of 15.8 min. That is another observation made after the fact.

## Independent checks

- **`measure` package:** it reproduced the critical resolution of all 1,334
  rechecked programs within 1e-12 and found every one feasible. It flagged
  extrapolation in one. As in the first study, it also marked nearly all of them,
  1,332, as outside the hull of the scouting compositions.
- **Column model:** a finite-band model that does not use the width equation
  changed critical resolution by at most 0.10 across 182 programs. None fell
  below 1.5.
- **Drift:** moving hold-up time by −5% without recalibrating left 55% of
  programs at resolution 1.5 or better without RHRH and 61% with it. A 2%
  increase in solvent-strength slope left 59% and 55%. Neither shape is clearly
  more robust.
- **Archived runs:** the stricter rule gives the same verdicts as before.
  Experiments 195 and 196 are accepted. Experiments 124 and 147 are still
  falsely rejected.
- **First study:** the extended scripts reproduced 414 of its searches, every
  published table and all three figures exactly.

## Limits

- The worlds resemble one sample and share its scouting plan. They do not cover
  temperature, pH, overload, tailing or changes in column chemistry.
- Searches and worlds share an unnamed early peak that stays at 0.92 min. In the
  Sample7C archive that peak [moves](lc-method-discovery-results.md#limits). The
  comparisons between searches still stand, but the Sample7C programs may not
  clear it.
- A world enters only if it can be calibrated. The result says nothing about the
  92 primary worlds that could not.
- Searches solved different sets of worlds, so cycle times compare the 63 worlds
  that both solved.
- The margin was chosen from one search per development world, all with one draw
  seed.
- Intervals cover the choice of worlds, not the choice of draws.
- Programs near the 3.0 min lower limit cannot always be split into six segments
  of 0.5 min. The warm start then enters at the closest program that can.

## Departures from the declaration

No world, seed, budget, rule or planned run changed after the freeze. The
draw-seed check was added. Drift results are published by group instead of by
program. The main search stopped once at a two-hour time limit and resumed,
keeping its finished rows.

## Next steps

1. **Keep the seven families as the default.** Do not add RHRH or a flexible
   structure on this evidence. If long methods matter, declare a new test on
   those worlds alone.
2. **Work on the model, not the pass rate.** Estimate the column clock with the
   retention parameters, and compare models on held-out scouting runs. That
   targets the error that no pass rate caught. `measure_retention_clock_fit()`
   now does the first part, if the scouting runs can determine the clock.
3. **Give each case its own search draws**, or repeat a study over several draw
   seeds.
4. **Measure.** The open question from the first study is still whether the
   predicted programs work on an instrument.

## Reproduce it

Set up R, Python and the archived case as in the
[first study](lc-method-discovery-results.md#reproduce-it). Bayesian
optimization is not used here.

```sh
cd scripts/lc_discovery
STUDY=../../docs/reference-data/lc-fixed-shape
WORK=/tmp/lc-fixed-shape
export LC_STUDY_WORKERS=5

Rscript prepare_anchor.R $WORK/cases
python study.py worlds $STUDY/declaration.json $WORK
Rscript export_models.R $WORK/cases $WORK/models.json
python study.py laws $STUDY/declaration.json $WORK
python study.py search $STUDY/declaration.json $WORK --resume
python study.py verify $STUDY/declaration.json $WORK
python select_programs.py $STUDY/declaration.json $WORK
python stress.py $STUDY/declaration.json $WORK $WORK/stress.json $WORK/stressed.json
Rscript recheck.R $WORK/cases $WORK/recheck.csv $WORK/space.json $WORK/rechecked.csv
python report.py $STUDY/declaration.json $WORK $WORK/stressed.json $STUDY
python figures.py $STUDY $STUDY
```

The searches took about 2.5 hours with five single-threaded workers.
`--resume` keeps finished rows if a search is interrupted. The draw-seed check
took another hour. Its commands are at the top of `draw_seed.py`, and its seed
is 11.

| File | Contents |
| --- | --- |
| [`declaration.json`](reference-data/lc-fixed-shape/declaration.json) | Frozen design, with the development evidence behind it |
| [`results.json`](reference-data/lc-fixed-shape/results.json) | The decision, every comparison by group, acceptance rules, drift and checks |
| [`programs.csv`](reference-data/lc-fixed-shape/programs.csv) | One row per search with its final program and checks, including failures |
| [`arms.csv`](reference-data/lc-fixed-shape/arms.csv) | Summary by group and search |
| [`nominal-fits.csv`](reference-data/lc-fixed-shape/nominal-fits.csv) | Calibrated coefficients for every searched case |
| [`control.csv`](reference-data/lc-fixed-shape/control.csv) | Archived runs under the stricter rule |
| [`draw-seed-check.json`](reference-data/lc-fixed-shape/draw-seed-check.json), [`.csv`](reference-data/lc-fixed-shape/draw-seed-check.csv) | The post hoc check |

Sample7C data come from Haddadnia and others (2026),
[Zenodo 22109729](https://doi.org/10.5281/zenodo.22109729), CC BY 4.0.
