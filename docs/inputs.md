# Input formats

There are two ways in. A local service can read instrument files from folders
its operator has approved. Every service accepts data supplied in tool
arguments. The service never fetches a URL or resolves an uploaded asset.

## Instrument files in approved folders

List folders in `MEASURE_MCP_IMPORT_DIRS`, a JSON array of absolute paths, and
restart the local service:

```sh
MEASURE_MCP_IMPORT_DIRS='["/data/sec-runs"]' measure-service
```

`measure-service-client config` writes the same setting from `--import-dir`,
which you can repeat.

`measurement_list_local_files` lists runs, newest first. Names start with the
folder's own name, such as `sec-runs/2026-12/ps-100k.arw`.
`measurement_register_local_files` reads the named files into one dataset. The
numbers come from the file, not from text the model copied. Each file is one
injection and each detector channel is one trace.

- **Vendor files** need no layout. Reading uses `measure::measure_read_chromatogram()`
  and the R package chromConverter, which covers Agilent ChemStation and
  OpenLab, Waters `.arw`, Shimadzu, Chromeleon, Varian and Allotrope files.
  Pass `wavelengths_nm` for diode-array data.
- **JCAMP-DX spectra** (`.jdx`, `.jcamp` or `.dx`) need neither a layout nor
  chromConverter. `measure::measure_read_jcamp()` reads infrared and
  one-dimensional NMR spectra.
- **Text exports** need `text`, with the axis column and signal columns by name
  or by position. Preambles and unit rows are skipped. Text inside the data is
  an error, not a gap.

Agilent OpenLab runs also end in `.dx`. The service looks inside the file: a ZIP
archive goes to the vendor reader and text to the JCAMP-DX reader. This needs a
`measure` that has `measure_file_format()`. With an older one, every `.dx` file
goes to the vendor reader.

Stored axes increase. If a file runs from high to low, as many infrared and NMR
spectra do, the service reverses the axis and signal together and changes no
values. The response then gives `axis_order` as `reversed`, and the source record
keeps it. An axis that changes direction or repeats a value is refused.

The dataset keeps each file's name and SHA-256 digest. A file that changes
while it is read is refused. If a unit is missing, supply `axis_unit` or
`signal_unit`. A unit that disagrees with the file is an error.

Only the listed folders can be read. Absolute paths, `..`, and links that lead
elsewhere are refused. Both tools are unavailable over HTTP. Without the setting
they return an error that names it.

## Data in tool arguments

| Input | Tool | Mapping |
| --- | --- | --- |
| Numeric arrays | `measurement_register_dataset` | A title and a list of traces |
| One axis and signal | `measurement_register_csv` | Axis column, signal column, trace metadata |
| Shared axis, several signals | `measurement_register_wide_csv` | Axis column and a signal-column/metadata entry per channel |
| Row groups with independent axes | `measurement_register_long_csv` | Axis/signal columns, group columns and explicit group-value/metadata entries |

Delimited tools accept comma, tab or semicolon; the caller selects the
delimiter. They do not guess columns, units, detector type or group identity.
Extra unmapped columns are ignored. Extra row fields, missing selected numeric
values, duplicate headers and unmapped row groups are rejected. Rows within
each trace must already be in increasing axis order; only
[file imports](#instrument-files-in-approved-folders) reverse a decreasing axis.
No sorting, interpolation, imputation or resampling occurs during registration.

## Native acquisition bundles

Use `measure::write_measure_acquisition()` to export a linked acquisition. Pass
a `files` object to `measurement_register_acquisition`. Each key is a native
member name and each value is the exact UTF-8 text of that file, including its
line endings. Supply `manifest.dcf` and all twelve tables in its declared
delimiter. The member texts can total up to 4,000,000 UTF-8 bytes. Empty
tables retain their headers. The R reader checks the native
manifest, table hashes and relationships before registration.

If the acquisition includes a parser declaration, supply both
`parser-manifest.dcf` and `parser.csv` (or `parser.tsv` for tab-separated
tables). The service accepts exactly 13 members without this pair and 15
with it. All members count toward the same 4,000,000-byte total. Changing
the declaration changes the acquisition digest.

The R reader checks the declaration hash, profile and version. A declared
source digest must agree with a known hash for the same source ID. The
inspection and the XIC and DAD provenance include the parser name, version,
source format, profile, source digests, omissions and assumptions. This
projection can occupy up to 32 KiB of the 64 KiB inspection budget. The
stored files retain the full declaration. These checks establish internal
consistency. Keep the source file to verify the parser's interpretation.

Keep the returned `acquisition_id` to inspect the same input later with
`measurement_get_acquisition`. An identical submission under the same owner
returns that acquisition again. Sample, source and unit fields retain the
declarations in the bundle.

For a centroid XIC, pass the acquisition ID, stream ID, polarity, integer MS
level and inclusive `mz_min` and `mz_max` to `measurement_extract_ms_trace`.
The installed `measure::measure_ms_trace()` calculates one value per selected
scan in scan-index order. A missing scan and a saturated selection both have
a null intensity and retain their distinct statuses. An acquired empty scan
has a measured sum of zero. The result records the R package and worker used.

Use the returned trace ID and evidence digest to page through `points` or
`source_rows` with `measurement_read_ms_trace`. Join by `scan_id`. The
one-based `point_index` identifies a centroid within its scan. `source_row`
retains the original row number when the acquisition declared one. Fetching
the same extraction again returns the original retained result.

### Reading a diode-array detector plane

Use `measurement_read_dad_plane` with an owned acquisition ID, an array ID
and `time_axis` (1 or 2). The other native dimension supplies wavelength.
Acquisition inspections include a bounded preview of array IDs when space
permits. The array count covers the entire acquisition. The native arrays
table supplies every ID, including those absent from an older inspection.

The response contains each supplied coordinate once, in native row order,
with its detector value, one-based point index, optional source row and
saturation flag. A missing coordinate contributes no row. A null detector
value belongs to an observed coordinate. The declared units accompany each
view. For a region, supply `time_range`, `wavelength_range`, or both as
two numbers in the corresponding axis units. Both endpoints are included.
Equal endpoints select an exact time or wavelength. For example,
`"time_range": [1, 3], "wavelength_range": [245, 255]` selects their intersection.

A region returns `measure-dad-region/1` with the requested bounds, the total
native point count and all matching observations in native order. Point indices
still refer to the full array. An empty match has zero points. A whole-array
read returns `measure-dad-plane/1`. Each read accepts up to 4,096 selected
cells and a 2 MB evidence document. Narrow the bounds if either limit is exceeded. Reading the array uses the current R worker and leaves the original
acquisition intact. Its evidence digest covers the view and worker provenance.

For a restricted deployment, `dad` enables the plane reader. Registration and
inspection use the existing `ms` tool group.

## Trace metadata

Every trace declares `trace_id`, `sample_id`, `injection_id`, `channel`,
`separation`, `detector`, `axis_unit` and `signal_unit`. Separation is one of
`LC`, `GC`, `CE`, `SEC` or `other`. Optional fields are `sample_type`,
`batch_id` and `run_order`; the default sample type is `unknown`.

Trace IDs are unique within a dataset. An injection/channel pair must also be
unique. Channels belonging to one injection must agree on sample ID, sample
type, batch, run order and separation. Distinct injections can share a sample
ID. Registration records these assertions; it does not verify laboratory IDs
or synchronize detector clocks.

A complete single-signal request to `measurement_register_csv`:

```json
{
  "title": "LC scouting injection",
  "csv_text": "time,uv\n0,0\n1,2\n2,0\n",
  "axis_column": "time",
  "signal_column": "uv",
  "metadata": {
    "trace_id": "uv-254",
    "sample_id": "sample-01",
    "injection_id": "injection-01",
    "channel": "uv-254",
    "separation": "LC",
    "detector": "UV",
    "axis_unit": "min",
    "signal_unit": "mAU"
  }
}
```

For wide input, replace `signal_column` and `metadata` with `channels`, for
example `[{"column": "uv", "metadata": ...}]`, supplying a complete metadata
object for each signal. For long input, supply `group_columns` and `groups`;
each group's `values` is an ordered list of strings matching the corresponding
row fields. Groups may have different axis values and lengths. See the live
[MCP schemas](tools.md) for exact argument shapes.

## Limits and retained data

| Item | Limit |
| --- | --- |
| Traces per dataset | 32 |
| Points per trace | 3–50,000 |
| Total points per dataset | 150,000 |
| Raw delimited text | 4,000,000 UTF-8 bytes |
| Normalized dataset | 4,000,000 serialized UTF-8 bytes |
| Analysis array page | 1,000 entries |
| Source-text page | 1,000 characters |

Axis and signal arrays must have equal lengths and finite numeric values.
Axes must be strictly increasing and unique. Registering an irregular grid is
allowed; some preprocessing methods operate in sample-index space and return
an irregular-grid warning. Unit strings are declarations, not a unit-conversion
system. SEC accepts axis units `min` or `mL`.

Delimited registration retains the original text, exact UTF-8 SHA-256 digest
and explicit column/group mapping separately from the canonical numeric
record. Structured registration retains the normalized dataset, not the exact
JSON formatting of the request. `measurement_inspect_dataset` returns metadata
without arrays. `measurement_read_source` pages retained text using character
offsets; its digest covers the complete original text. It errors for structured
input because no original delimited text exists.

A repeated dataset-registration call creates a new ID. Input digests support
comparison; they do not make registration idempotent.

### Local import consistency

The service checks file sizes and hashes each source before and after reading.
For a vendor run this includes every detector file, even if only some channels
are requested. A changed file set, a changed digest or a reader digest that
disagrees aborts the entire import. Wait for the export to finish before retrying.
