# Match peaks across runs

A peak at 4.0 min in one run and 4.1 min in the next may be the same compound,
or two compounds that swapped order. `measurement_correspond_peaks` links peaks
from several runs into tracks and shows the evidence for each link. It needs R
and the `batches` [tool group](tool-catalog.md#tool-groups).

## Example: two peaks that swap order

Pass the arguments below as `spec`. In run 2 the first two peaks have changed
places. Each `uv_spectrum` lists the response at the same four wavelengths.

```json
{
  "observations": [
    {"run_id": "run-1", "feature_id": "P1", "location": 4.0, "area": 100, "uv_spectrum": [0.1, 0.9, 0.4, 0.1]},
    {"run_id": "run-1", "feature_id": "P2", "location": 5.2, "area": 200, "uv_spectrum": [0.1, 0.2, 0.9, 0.5]},
    {"run_id": "run-1", "feature_id": "P3", "location": 7.0, "area": 150, "uv_spectrum": [0.8, 0.3, 0.1, 0.1]},
    {"run_id": "run-2", "feature_id": "P1", "location": 4.1, "area": 210, "uv_spectrum": [0.1, 0.2, 0.9, 0.5]},
    {"run_id": "run-2", "feature_id": "P2", "location": 5.3, "area": 95, "uv_spectrum": [0.1, 0.9, 0.4, 0.1]}
  ],
  "rt_sigma": 2.0,
  "min_uv_cosine": 0.95
}
```

| Track | Run 1 | Run 2 | Status |
| --- | --- | --- | --- |
| `TRK-001` | P1, 4.0 min | P2, 5.3 min | `matched`, similarity 0.94 |
| `TRK-002` | P2, 5.2 min | P1, 4.1 min | `matched`, similarity 0.95 |
| `TRK-003` | P3, 7.0 min | none | `singleton` in run 1, `missing` in run 2 |

Now remove the spectra and `min_uv_cosine`. P1 pairs with P1 and P2 with P2,
because retention time is the only evidence left. Both links score 0.999 and
read `matched`, and both are wrong. A high score says that the peaks look alike
on the evidence supplied. It does not identify a compound.

## Settings that change the answer

| Setting | Effect |
| --- | --- |
| `rt_sigma` | Width of the retention-time comparison, in the unit of `location`. Default 0.25 |
| `rt_max_diff` | Refuses links farther apart than this. No limit by default |
| `min_uv_cosine` | Refuses links between spectra less similar than this. Off by default |
| `min_similarity` | Lowest combined score that can link two peaks. Default 0.65 |
| `ambiguity_margin` | Leaves a peak unresolved when a second candidate scores this close to the best. Default 0.05 |
| `cross_method_policy` | By default, peaks from different `method_id` values need spectra or a `predicted_location` to match |

Defaults are not tuned to your method. Set `rt_sigma` from the retention drift
you see between replicate injections.

## Read the result

- `assignments` has one row per supplied peak. A peak with close competing
  candidates is `unresolved_ambiguous` and gets no track.
- `matrix` has one row per track and run. A missing peak and an unresolved
  alternative both have null area. Check `assignment_status` to distinguish
  them. A supplied area of zero remains zero.
- `edges` lists every candidate link, including the refused ones, with the
  separate retention and UV scores and the reason.
- `reference_matches` compares tracks with `reference_standards`, if you supply
  any. Standards never influence which peaks are linked.

## Save an assignment with a batch

`measurement_correspond_peaks` previews a match without storing it. To keep
the evidence, call `measurement_save_batch_correspondence` with the same
`spec`, the `batch_id` and `manifest_sha256` from
`measurement_get_chromatogram_batch`, and a new `idempotency_key`. The service
checks the frozen inputs and runs the same R calculation. It accepts no
caller-supplied result.

Use the batch injection ID as each observation's `run_id`. Include at least
two injections with the same axis unit. A run must select exactly one batch
item, so a repeated injection ID across channels is ambiguous and the save
fails. You can use a subset of the batch. A run with no supplied peaks
is outside the comparison. A missing cell describes an included run.

The service records the batch method and the selected dataset, trace, sample,
channel, role and units for each run. You supply the peak locations, areas,
method labels and any spectra. The service cannot verify that you picked
those peaks from the traces or that a proposed match identifies a compound.
Use the trace axis unit for locations and widths. For a signal in mAU and
time in minutes, report areas in mAU·min. The batch can still be pending.

The response keeps the normalized `spec`. Its `result` contains the same
tables as the preview, both digests, the worker fingerprint and package versions.
Keep its `correspondence_id`. Only the owner can read or correct the batch.

- Retry the same request with the same key to reopen the original record
  without R, even after a correction. Changing the request under that key fails.
- To correct a match, supply the complete revised `spec` with a new
  `assignment_revision` label, the current ID in `supersedes_correspondence_id`,
  a `reason` and a new key. Only one correction can replace the same revision.
- Use `measurement_list_batch_correspondences` with `batch_id` to see all
  revisions, oldest first. Read any one with
  `measurement_get_batch_correspondence` and its `correspondence_id`. Both
  reads work without R. Saving advances the assignment history alone.

## Reopen the original after a correction

With the [R backend installed](quickstart.md), run the
[synthetic example](../examples/archive_correspondence.py) from the checkout.

```sh
MEASURE_MCP_R="$(command -v R)" python examples/archive_correspondence.py
```

Peak A/x at 5.00 min has two candidates at 4.99 and 5.01 min. Correcting
B/z to 5.40 min leaves one match. The example restarts the service, retries
the original save, exports a [self-contained archive](batch-snapshots.md)
and restores it in a new temporary store. It checks both revisions against
the original inputs and results with R disabled. Look for
`"peak_x": ["unresolved_ambiguous", "matched"]`, `"original_area": 0` and
`"missing": null` in the output.

## Limits

One call takes 2 to 500 peaks and up to 100 reference standards. Spectra need
2 to 512 points on the same wavelengths. The service checks that their lengths
agree, but cannot check the wavelengths.

A batch can keep 16 assignment revisions, each up to 1,000,000 bytes of
canonical UTF-8 JSON including the peak inputs and results. A large comparison
can exceed that limit even within the peak count limit. Saving then fails
without truncating the evidence. Mass spectra are not accepted yet.
