# Offline LC method discovery: a flexible structure did not pay off

**Everything here is simulated. No result is measured evidence, and no method
below is claimed to be better on an instrument.** The design behind the study
is in [Search over method structures](inverse-measurement-design.md).

We asked whether a search that may add segments and holds finds shorter LC
methods than tuning the usual gradient shapes. At equal computing budgets it
saved a median of **0.19 min per injection cycle** (95% interval 0.01 to 0.35),
about 1% of a 15.5 min cycle. We had set 1.0 min as the least that would
justify the extra complexity. By that rule the answer is no.

Two other results matter more for future work:

- **The search exploits its model.** Programs tuned to the best-fit model
  looked acceptable, but only 2 of 69 survived a check against plausible
  parameter errors.
- **Searching harder did not improve decisions.** Seven times the budget found
  shorter fixed gradients, but more of them failed in the simulated laboratory.

![Cycle time of the best fixed gradient and the flexible structure for 21 cases. Most pairs nearly coincide; five differ by more than 0.7 minutes.](reference-data/lc-method-discovery/cycle-by-case.png)

*Median accepted program per case at the larger budget. One visible dot means
the two coincide. Two cases with too few accepted programs are omitted.*

## What was frozen

The [declaration](reference-data/lc-method-discovery/declaration.json) fixed the
cases, seeds, limits, budgets, metrics and decision rule in commit `308772d`,
before any verification world was generated. Twelve development worlds, five of
them searchable, had been used to choose the number of parameter draws, the
penalty weight and the main optimizer. Export, figure and table code was added after the searches. It
changes no rule.

**Cases.** One case uses the archived MoSeS Sample7C scouting data that ships
with `measure`. It informed development, so it is not blind, and its true
optimum is unknown. The other cases are synthetic laboratories. Each perturbs
the seven Sample7C analytes and follows a retention law, column clock and
extra-column width that no search model contains. We drew 48. Only 22 could be
calibrated from the 30 scouting gradients at the nominal clock and two
alternatives, so those 22 were searched.

**Task.** Resolve all seven analytes from each other, and from a fixed unnamed
peak seen near 0.92 min in the archive, with resolution of at least 1.5. Every
band must leave before the gradient ends. Cycle time is gradient time plus
11.25 min, the archive's median gap between runs.

**Structures.** Seven fixed families were tuned separately: isocratic, ramp,
hold–ramp, ramp–hold, hold–ramp–hold, two ramps and three ramps. The flexible
structure has six segments and contains all seven. Fixed families shared one
total budget, equal to the flexible search's budget.

**Acceptance.** A search saw 32 parameter draws. Its program was simplified,
rounded to 0.01 min and 0.1% acetonitrile, then checked with 500 unseen draws.
Acceptance needs 90% of quadratic-law draws and 80% of Neue–Kuss draws to pass,
with the nominal fit used inside its calibrated range. In a synthetic
laboratory, an accepted program is a *false accept* if fewer than 90% of
simulated injections there pass.

## Fixed against flexible

Each row covers 69 searches: 23 cases, three repeats.

| Search | Program evaluations | Accepted | False accepts | Median cycle, min | Median segments |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed families, 1× budget | 4,127 | 66 | 1 of 63 | 15.97 | 2 |
| Flexible, 1× budget | 4,260 | 63 | 7 of 60 | 15.39 | 4 |
| Fixed families, 7× budget | 28,194 | 62 | 7 of 59 | 15.49 | 3 |
| Flexible, 7× budget | 28,470 | 63 | 8 of 60 | 15.25 | 4 |

| Comparison | Cases | Median saved, min (95% interval) | Change in accepted share | Declared verdict |
| --- | ---: | ---: | ---: | --- |
| Fixed to flexible, both 7× | 21 | 0.19 (0.01 to 0.35) | +0.01 | Below the 1.0 min limit |
| Fixed to flexible, both 1× | 21 | 0.51 (0.36 to 1.13) | −0.04 | Below the limit, and less safe |

Intervals resample cases. The median hides a real spread. Flexible programs
saved 1.96 min in World 18, 1.22 min in World 09 and 0.98 min in Sample7C. In
17 of 21 cases they saved less than 0.8 min. Solvent follows cycle time: at
0.4 mL/min the median saving is about 0.08 mL per injection, and about 0.4 mL
for Sample7C.

The assumed peak at 0.92 min often sets the limit. Without it, the median
saving at the 1× budget was 0.27 min (0.08 to 0.43).

### What the flexible search found

Simplification cut the median flexible program from six segments to four while
adding at most 0.2 min. The usual result was a short ramp, a near-isocratic
hold, a steep ramp and a final hold. Sample7C shows the pattern.

![Two simulated Sample7C programs. The flexible program ramps quickly to 27% acetonitrile, holds near 30%, then ramps steeply. The fixed three-ramp program climbs slowly from 19% to 34% before its steep ramp.](reference-data/lc-method-discovery/sample7c-programs.png)

*Shortest program from each search at the larger budget. Both are simulated.*

That pattern can be tuned directly as a fixed ramp–hold–ramp–hold family. This
is an observation made after the search, so it needs its own test.

## Does the search exploit the model?

Yes, whenever the model leaves room.

![Share of unseen parameter draws passed, by the number of draws the search used. Medians are 29% for one, 69% for eight and 97% for 32.](reference-data/lc-method-discovery/optimism.png)

| Test | Found | Accepted | Reading |
| --- | ---: | ---: | --- |
| Search on the best fit only | 69 | 2 | Median program passed 29% of unseen draws |
| Search on 8 draws | 69 | 12 | Median 69% |
| Search on 32 draws | 65 | 63 | Median 97% |
| Coarse 0.1 min integration, planted on purpose | 69 | 6 | 29 programs fell below 1.5 once integrated accurately |
| No calibrated-range limit | 69 | 23 | `measure` flagged extrapolation in 44 programs and rising retention with stronger solvent in 7 |

**Numerical error is not a hidden source of gain in the main searches.**
`measure` reproduced the resolution of all 132 fixed and flexible 7× programs
within 1e-12. A column model that does not use the width equation changed
critical resolution by at most 0.10 across the 44 programs checked.

**Shared model error does get through.** All 62 false accepts across every
search came from three worlds (21, 26 and 41). Draws around a wrong model
cannot reveal what the model leaves out. In the two 7× searches, 9 of 49
programs that passed 90–95% of draws failed in the simulated laboratory,
against 1 of 25 that passed at least 98%. We looked at this split after the
fact.

**Drift matters more than structure.** Moving hold-up time by −5% without
recalibrating left 48% of fixed and 45% of flexible programs at resolution 1.5
or better. A 2% increase in solvent-strength slope left 53% and 41%. Widths 25%
larger left 95% of both.

**The calibrated-range limit did not earn its cost here.** Without it, 58 of 66
programs passed in the simulated laboratories. With it, 55 of 62 did. These
worlds are smooth, so this does not show that extrapolation is safe.

## Which search components helped?

Every row is compared with the flexible 1× search, which uses SciPy's
differential evolution. A component needed to save 0.25 min or gain 0.10 in
accepted share. Rows marked "Same" also use exact gradients, so they change two
things. So does the warm start: it refines the best fixed program with
restarted L-BFGS-B, not with differential evolution. That row cannot say
whether a warm start helps on its own.

| Change | Median saved, min (95% interval) | Change in accepted share | Kept |
| --- | ---: | ---: | --- |
| Random sampling instead | −0.61 (−0.99 to −0.44) | +0.01 | No |
| Multistart Nelder–Mead | −0.09 (−0.52 to 0.00) | +0.01 | No |
| Exact gradients, multistart L-BFGS-B | −0.16 (−0.26 to −0.04) | +0.04 | No |
| Same, gradients charged at half price | −0.06 (−0.27 to 0.00) | −0.01 | No |
| Same, no screening of starts | −0.30 (−0.45 to −0.12) | +0.03 | No |
| Same, starts screened on the best fit | −0.17 (−0.34 to −0.06) | +0.01 | No |
| Same, successive halving | −0.20 (−0.31 to −0.13) | +0.04 | No |
| Warm start from the best fixed program, then L-BFGS-B | −0.20 (−0.28 to −0.16) | +0.04 | No |
| Allow composition to fall | 0.00 (−0.02 to 0.07) | 0.00 | No |

None earned its place at this size: 13 parameters and a simulator that scores a
program under 32 draws in about half a millisecond. Prune and reoptimize is
worth keeping. It does not shorten the method, but it returns one that a person
can read and enter.

### Bayesian optimization

Bayesian optimization, through the public BO-MCP engine, was limited to 128
programs, eight cases and two repeats. Every strategy was compared at that
budget, before simplification. Positive numbers favor Bayesian optimization.

| Strategy at 128 programs | Median saved by BO, three ramps, min | Median saved by BO, flexible, min |
| --- | ---: | ---: |
| Random sampling | 1.16 | 2.75 |
| Differential evolution | 1.00 | 1.19 |
| Nelder–Mead | −0.22 | 0.75 |
| Exact gradients | 0.38 | 0.99 |

It made the best use of a small number of programs on the flexible structure.
It also took about 146 s per search, of which 0.3 s was simulation. Differential
evolution with the full 1× budget took about 2 s and found flexible programs a
median of 2.7 min shorter. So Bayesian optimization suits physical injections
or a slow simulator, which is the job BO-MCP already has. These cases vary
widely, and gaps between strategies ranged from −8.8 to +7.2 min.

## Decision quality

Suppose owns the real preference. As an illustration, we charged 60 min when no
method was accepted, and an extra penalty when an accepted method failed. Mean
loss in the 22 synthetic laboratories, in minutes:

| Penalty for a failed release | Fixed 1× | Flexible 1× | Fixed 7× | Flexible 7× |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 18.7 | 20.9 | 21.7 | 20.9 |
| 60 | 19.5 | 26.2 | 27.0 | 26.9 |
| 240 | 22.2 | 45.3 | 46.1 | 48.7 |

The least thorough search made the best decisions at every penalty. The longer
searches pushed programs up to the acceptance limit. Some then fell just short
and others passed but failed in the laboratory. The difference rests on a few
worlds, so treat its size as uncertain. A better remedy than searching less is
a stricter margin, which this study did not test.

## Archived runs, including Experiment 124

We put the 12 archived held-out gradients with all seven targets through the
same acceptance rule. This is a regression control on known outcomes, not a
validation set.

- **Experiment 124 is still falsely rejected.** Its measured resolution was
  2.75. The model predicts 0.89, and 17% of draws pass.
- **Experiment 147 is also falsely rejected.** It passed when measured and
  passes every draw, but three analytes lie outside their calibrated range.
- Experiments 195 and 196 are correctly accepted.
- The other eight are correctly rejected. Seven separate the targets from each
  other but not from the peak at 0.92 min. Experiment 187 misses both.

There were no false accepts, but four passing runs are too few to say how often
the rule would reject a good method.

## Limits

- The synthetic worlds resemble Sample7C and share its scouting plan. They do
  not cover temperature, pH, overload, tailing or changes in column chemistry.
- Hold-up and dwell times are assumed, not measured.
- **The early peak doesn't stay at 0.92 min.** In six archived runs that started
  at 17.5% to 19.5% acetonitrile, it sat between 0.91 and 0.96 min. Its measured
  resolution from terpyridine there was 1.43 to 2.05. The Sample7C programs start
  in that range, so they may not clear it. Calibrate this peak before running
  them. The synthetic laboratories have the same fixed peak that the searches
  assumed, so the comparisons between searches still stand.
- Three cases reached programs within 0.1 min of the 3.0 min lower limit, so
  no structure could save much there.
- Three repeats per case show large differences between searches, not small
  ones.

## Next steps

1. **Measure before searching further.** Run Sample7C with the best fixed and
   the best flexible program, in random order and replicated, after measuring
   hold-up and dwell time and calibrating the early peak. Freeze the predictions
   and the acceptance rule first. This tests a predicted 1 min difference and the
   false rejection problem together.
2. **Fix false rejection and false acceptance in the model.** Estimate the
   clock with the retention parameters, and decide what the calibrated-range
   limit should be. `measure_retention_clock_fit()` now does the first, but the
   archived runs cannot determine the hold-up time. Someone still has to measure
   it.
3. **Predict acceptance as a probability.** A resolution from the best fit is
   not safe to optimize. `measure_separation_probability()` now does this, and
   reports peaks outside the calibrated range next to the probability.
4. **Test one ramp–hold–ramp–hold family** against the current fixed families
   on new worlds, with a stricter acceptance margin declared first. Done: it
   [did not earn its place](lc-fixed-shape-results.md).
5. **Do not add** a differentiable simulator, neural surrogate or structure
   search to the packages on this evidence. Reconsider for a problem with many
   more parameters or a much slower simulator.

## Reproduce it

The study needs R with `measure` 0.0.1.9004 and Python 3.13. The searches took
about 9 minutes with nine workers, and the Bayesian optimization baseline about
20 minutes with four.

```sh
cd scripts/lc_discovery
STUDY=../../docs/reference-data/lc-method-discovery
WORK=/tmp/lc-method-discovery
uv venv && uv pip install jax==0.12.2 scipy==1.18.1 numpy==2.6.0 matplotlib
source .venv/bin/activate

Rscript prepare_anchor.R $WORK/cases
python study.py worlds $STUDY/declaration.json $WORK
Rscript export_models.R $WORK/cases $WORK/models.json
python study.py laws $STUDY/declaration.json $WORK
python study.py search $STUDY/declaration.json $WORK
python bo_baseline.py $STUDY/declaration.json $WORK  # also needs bo-engine
python study.py verify $STUDY/declaration.json $WORK
python select_programs.py $STUDY/declaration.json $WORK
python stress.py $STUDY/declaration.json $WORK $WORK/stress.json $WORK/stressed.json
Rscript recheck.R $WORK/cases $WORK/recheck.csv $WORK/space.json $WORK/rechecked.csv
python report.py $STUDY/declaration.json $WORK $WORK/stressed.json $STUDY
python figures.py $STUDY $STUDY
```

`bo_baseline.py` uses the public
[BO-MCP](https://github.com/AccelerationConsortium/bo-mcp) `bo-engine` package
at commit `56d590b9`.

| File | Contents |
| --- | --- |
| [`declaration.json`](reference-data/lc-method-discovery/declaration.json) | Frozen design |
| [`results.json`](reference-data/lc-method-discovery/results.json) | Every aggregate, comparison, stress test and control |
| [`programs.csv`](reference-data/lc-method-discovery/programs.csv) | One row per search with its final program and checks, including failures |
| [`arms.csv`](reference-data/lc-method-discovery/arms.csv) | Summary by search |
| [`nominal-fits.csv`](reference-data/lc-method-discovery/nominal-fits.csv) | Calibrated coefficients for every searched case |
| [`control.csv`](reference-data/lc-method-discovery/control.csv) | Archived runs |

Sample7C data come from Haddadnia and others (2026),
[Zenodo 22109729](https://doi.org/10.5281/zenodo.22109729), CC BY 4.0.
