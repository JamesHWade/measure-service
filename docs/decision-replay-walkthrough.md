# Why did the planner ask for review?

In Suppose, reopen the linked investigation, choose **History** and select
the decision. Suppose checks your access and shows the original choice
alongside any verified correction. You don't need to find a report or a
receipt. The host [links the investigation to the campaign](planner-inspection.md#show-history-in-a-linked-investigation).

In the simulated chromatography case, the planner chose **Review the
evidence**. B's resolution was 1.6, above the 1.5 minimum. The method
required all three analytes and C had no assignment, so acceptance was
**Unknown**.

Reprocessing the same attempt changed B's resolution to zero. C was still
missing, but B alone ruled out acceptance. The corrected assessment is
**Not accepted**. The original choice and its reason stay visible.
Open **Evidence references** to see which result the correction replaced.

If the correction can't be verified, you can still inspect the original.
**Refresh history** checks access again. If access is denied, Suppose
clears the live view.

## Record the next decision

In a linked investigation with recording enabled, open the original decision
in **History**. Once the correction is verified, the campaign owner can
record a new choice.

1. Under **Next choice**, select **Revise the method**.
2. Give a reason, such as “B's corrected resolution is zero. C still has
   no assignment.”
3. Choose **Preview decision**. Check the campaign, choice, reason and
   corrected evidence references. Every campaign member can read them
   once recorded. **Cancel** leaves History unchanged.
4. Choose **Confirm and record decision**. Reopen **History** and select
   each revision.

Revision 1 still explains why the planner requested review at 1.6. Revision 2
uses the corrected value of zero as its starting evidence. Both describe
the same simulated run, planned for 8 minutes and completed in 9. Revision 1
keeps its 12 minutes remaining. Revision 2 leaves that time unknown because
there is no spending receipt. Recording a choice starts no work and leaves
the investigation unchanged.

If another decision or campaign change intervenes, check the latest History
before preparing a new choice. If confirmation is uncertain, check whether
the reviewed revision already appears. A [host can check or retry the same
draft](planner-inspection.md#record-a-reassessment) without adding a duplicate.

## Review one decision offline

Choose **Save investigation for offline review** while viewing the decision.
Open that file with **Reopen a saved record** and select **History**.
If you see the live list, choose **View saved offline copy**. The copy
can detect accidental edits. It can't establish current access or prove
that someone didn't replace both the decision and its enclosed receipt.

## Try the example without a linked investigation

Open **Record → Inspect a local decision report**. Choose **Try the
simulated chromatography case** to see the [bundled example](reference-data/decision-history.json),
then [compare the correction](#compare-the-correction).

The remaining steps are for testing a fresh local run and its verification
checks. They use a separate report and receipt.

## Create a fresh local report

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

In **Record → Inspect a local decision report**, choose
`decision-history.json` and the separate `receipt.json` from `replay`.
Select **Open report**. Suppose checks the saved decision against the
receipt offline. The first view shows the choice before the correction.

## Compare the correction

Select **Compare correction**. Check that B changed from 1.6 to zero and
that **Unknown** stays visible beside **Not accepted**. The local report
quotes the original reason and omits individual assignments after correction.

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

The local file example covers the read-only part of the planner workflow.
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
