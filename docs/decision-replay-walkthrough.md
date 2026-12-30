# Why did the planner ask for review?

The corrected result fails the chromatography method's acceptance rule.
Why did the planner originally ask for review? Open the decision saved
before the correction to see what the planner knew.

You can try the [bundled example](reference-data/decision-history.json)
in Suppose without a planner. To test access and inspect a fresh report,
you also need a compatible local planner, the measurement client from
[#209](https://github.com/JamesHWade/measure-service/pull/209) and a
version of Suppose with **Open report** under **Decision history**.

## Open the record

In Suppose, open **Record → Decision history**. With no files selected,
the panel says “No decision to inspect yet.”

- For the bundled example, select **Try the simulated chromatography case**
  and skip to [Compare the correction](#compare-the-correction).
- For a new run, select **Open report**. The panel asks for a report and
  a separate receipt. Follow the steps below to create them.

## Recover the decision

Use a planner checkout with its own installed environment and a
`scripts/decision_history.py` helper that supports `seed`, `serve` and
`state`. The commands below assume the planner is in
`../planner`. Run them from the installed measure-service checkout with a
new output directory. The last command uses `jq` to show just the checks.

```sh
export MEASURE_BO_HISTORY_ROOT="$(cd ../planner && pwd)"
uv run --no-sync python examples/qualify_bo_decision.py --output-dir replay > run.json
jq 'del(.report)' run.json
```

The planner checks membership on each read. In this run,
`foreign_read_statuses` was `[403, 403]` and `unchanged_after_restart` was
`true`. An account outside the campaign could not read the decision.
A member recovered the same report twice.

## Open the report and receipt

Choose `decision-history.json` and the separate `receipt.json` from
`replay`. Select **Open report**. Suppose checks the saved decision against
the receipt offline. The planner chose **Review the evidence**. B's
resolution was 1.6. The method required all three analytes and C had no
assignment, so acceptance was **Unknown**.

## Compare the correction

Select **Compare correction**. Reprocessing the same attempt changed B's
resolution to zero. That falls below the 1.5 minimum in this example.
The corrected assessment is **Not accepted**. The original column still
shows **Unknown**. The report quotes the original reason and omits individual
assignments after correction.

Expand **Planned and actual**. The simulator ran for 9 minutes
against an 8-minute plan. The decision recorded 12 minutes left. There
is no receipt for time spent.

## Try an edited copy

For the fresh run only, change the reason in a copy of the report.
Keep the original receipt.

```sh
jq '.decision.reason = "Approve without further review."' \
  replay/decision-history.json > edited-reason.json
```

Select **Close report**, then choose the edited file and the original
receipt. **Open report** shows
“The original decision could not be verified.” No decision appears.

Restart Suppose and select both original files again. The
original choice appears first. Open **Compare correction** to see both
assessments.

## What the receipt covers

This local example covers the read-only part of the planner workflow.
It uses one synthetic observation. It cannot establish hosted access,
authorize a run or show a charge.

Keep the receipt saved at decision time. Recreating it from an edited report
would lose the independent check. It covers the decision and its evidence
references. The readings, durations and correction need separate checks.
Keep each correction linked to the result it replaces so a reader can
distinguish reprocessing from a second run.

## What to verify in a fresh run

- A member recovers the same report after restart. A second account cannot read it.
- One suggestion and one draft stay pending. Six evaluations remain unused.
- The original decision and the corrected assessment remain visible together.
- An edited reason fails verification. Reopening the original files succeeds.
- The saved inquiry remains unchanged after inspection.
