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
- `matrix` has one row per track and run. A track with no peak in a run reads
  `missing`, and its area is null, not zero.
- `edges` lists every candidate link, including the refused ones, with the
  separate retention and UV scores and the reason.
- `reference_matches` compares tracks with `reference_standards`, if you supply
  any. Standards never influence which peaks are linked.

## Limits

One call takes 2 to 500 peaks and up to 100 reference standards. Spectra need
2 to 512 points on the same wavelengths. The service checks that their lengths
agree, but cannot check the wavelengths.

The caller supplies the peaks. The tool does not read them from stored analyses,
and it does not store the result. Keep the response, which carries input and
evidence digests, package versions and your `assignment_revision` label. Mass
spectra are not accepted yet. The tests use synthetic peaks.
