# Inspect a campaign or recover a decision

Use the current campaign view to see what a planner proposes and what was
reported. To answer *why did we request review before the correction?*, use
the decision saved at that time. Current results alone cannot answer it.

[Compare the original decision and the correction in Suppose](decision-replay-walkthrough.md).

## Recover the original review offline

From an installed checkout, run the [history example](../examples/decision_history.py).

```sh
python examples/decision_history.py
```

The [saved output](reference-data/decision-history.json) is one run with
synthetic IDs. The original method aimed for 8 min and the simulator ran a
9 min method. B's resolution was 1.6 and C was missing. The planner fixture
selected review with 12 min left. After reprocessing, B's resolution fell to
zero, below the minimum of 1.5. The two observations share one attempt.
The first assessment stays `unknown` and the second is `not_accepted`.
Both observations are simulator outputs. Neither qualifies as a physical
measurement.

Setup writes a temporary measurement registry and saves a synthetic planner
response plus a separate receipt before recording the correction. Each of
two inspections starts fresh stdio processes for a read-only planner fixture
and the installed measurement service. The script checks that both reports
agree and that the registry, receipt and planner file (including pending
actions and remaining minutes) stay byte-identical. The fixture tests process
restart and record selection. It cannot demonstrate remote authorization.

### What to retain at decision time

The [version 1 example](measurement-replay.md) remains a portable simulated
review. The [version 2 reader](../src/measure_service/decision_client.py)
requires an explicit decision revision and ordered inputs that bind both
sets of conditions. It rejects version 1 responses. A client cannot recover
these extra fields by looking up today's campaign.

| Record | Fields and checks |
| --- | --- |
| Receipt | Independently retain the planner, campaign ID and revision, intent revision, action ID, decision ID and revision, and SHA-256 of the complete decision. |
| Decision | `measurement-decision/2`, matching scope, policy, one origin, distinct alternatives, choice, reason and remaining minutes. Zero and unknown (`null`) differ. These are planner declarations. |
| Evidence | One [observation snapshot](observation-evidence.md) with contract ID, snapshot ID and digest, and 1–50 members in canonical observation ID order. Each member retains the attempt ID and revision plus input, evidence and assessment digests. |
| Inputs | In planner order, include each observation ID once with its experiment ID and the experiment and attempt input digests. Preserve this order independently of snapshot membership order. |

The decision digest uses the service's compact, key-sorted UTF-8 JSON
encoding (`measure_service.storage.sha256`). Keep it outside the planner
reply. The digest checks consistency with a trusted receipt. Each service
must separately authorize the caller. Never select an endpoint or credentials
from the reply.

Pass an authorized async `read_decision(scope)` function and a separately
initialized measurement MCP session to `collect_decision_evidence`. The example
shows how to connect them. Enable the methods, experiments and observations
groups on that service. To inspect the structural schema locally, run

```sh
python -c 'import json; from measure_service.decision_client import MeasurementDecision; print(json.dumps(MeasurementDecision.model_json_schema(), indent=2))'
```

The reader checks the requested scope and receipt before making measurement
calls. It then verifies the snapshot, contract, observations, selected attempt
revisions, method programs and experiment designs. The returned lists follow
snapshot order. An attempt's `latest_revision` is live context. Use the selected
`revision` and retained digests when comparing history. The reader checks
stored records only. It does not run the analysis again.

Reads can be retried with the same receipt. A denied read, unsupported version,
missing member, different origin or changed digest ends the inspection. There
is no substitution of newer evidence. The decision is limited to 64,000 bytes
of canonical JSON and each measurement reply to 65,536 bytes.

## Inspect a current BO-MCP campaign

Use a trusted deployment of the [public BO-MCP REST API](https://github.com/AccelerationConsortium/bo-mcp/tree/main/packages/bo-mcp-api).
Configure `MEASURE_BO_API_KEY` in the process environment and replace the
example URL and campaign UUID with ones you are authorized to read.

```sh
python examples/inspect_bo_campaign.py \
  --base-url https://planner.example/api/v1/ \
  --campaign-id 00000000-0000-4000-8000-000000000001
```

The [command](../examples/inspect_bo_campaign.py) prints the current iteration,
counts, batch size and `historical_decision_supported: false`. It uses HTTPS
(HTTP is allowed on loopback), sends one API key, ignores environment proxy
settings and refuses redirects. It omits settings, identifiers and individual
values from the summary.

The [Python client](../src/measure_service/bo_campaign_client.py) returns
the endpoint, selected configuration fields, suggestions with provenance
and results. Keep these details within the authorized session. Proposed and
reported parameter values may differ. An unlinked result stays unlinked.
A reported uncertainty is a standard deviation in the corresponding objective's
units. Missing uncertainty stays unknown.

The client issues GET requests for `campaigns/{id}`, `campaigns/{id}/config`,
`suggestions/{id}` and `results/{id}` twice. Matching reads can detect visible
changes but cannot guarantee an atomic snapshot. Retry after concurrent
updates finish. The client rejects either list at 500 rows because the upstream
cap makes truncation ambiguous. Each uncompressed response is limited to
4,000,000 bytes and the service's JSON bounds, including 10,000 nodes.
Large records can reach a limit earlier.

These routes provide current state. The adapter cannot infer an intent
revision, historical policy choice or measurement snapshot from the iteration,
timestamps or matching parameter values. It exposes no operation to suggest,
submit results, reserve budget or dispatch experiments. The default tests use a simulated
HTTP transport. Use the following check for the real REST server on loopback.

### Verify two accounts and restart locally

Use separate environments for the API and measurement service. With the
service installed and a fresh checkout of public BO-MCP on its current
`main` branch in `../bo-mcp`, run on macOS or Linux:

```sh
(cd ../bo-mcp && uv sync --locked --package bo-mcp-api --no-dev)
export MEASURE_BO_API_PYTHON="$(cd ../bo-mcp && pwd)/.venv/bin/python"
python examples/qualify_bo_campaign.py
```

The [check](../examples/qualify_bo_campaign.py) creates two users, a campaign
with a six-observation cap and two initial suggestions in a disposable SQLite
store. It reports zero strength with standard deviation 0.3 for one suggestion
and leaves the other pending. These are synthetic values. Setup makes writes.
Inspection uses GET only. The second user must authenticate successfully and
be denied all four campaign reads. After restarting the API process, the
script checks both users again, compares both views and verifies that the
SQL dump still matches the one after setup.

The report names the installed versions. Each package digest covers sorted
relative Python file names, a zero byte after each name and the binary
SHA-256 of each file. A clean tracked source directory also supplies its Git
revision. These are observations of the installed code. A hosted proxy,
historical decisions, acquisition optimization and evidence delivery each
need separate checks.

### Check a review receipt with a second planner

A planner can support a historical review link independently of a current
campaign read. The public BO-MCP API above does not supply this extension.
When an owner links a reviewed question to a campaign, keep the returned
receipt separately. Compare its `review_sha256` with the SHA-256 of the exact
UTF-8 review string you supplied. Keep the original string and the trusted
planner address with the receipt.

Use [inspect_bo_review](../src/measure_service/bo_campaign_client.py) with a
client configured for that address. For example, inside an async function
with an authorized `client`, the original `review_json` and the saved
`receipt` dictionary:

```python
import hashlib
from measure_service.bo_campaign_client import inspect_bo_review

if hashlib.sha256(review_json.encode("utf-8")).hexdigest() != receipt["review_sha256"]:
    raise ValueError("Different reviewed design")
matched = await inspect_bo_review(client, receipt)
```

For a version 2 receipt, the client requests
`GET campaigns/{campaign_id}/reviews/{receipt_id}`. It checks the committed
status, campaign, proposal ID, request digest and entire receipt. Several
reviews can refer to the same intent, including the initial version 1.
Linking changes neither the objective nor the campaign version. A retry
reads the same proposal. A missing or pending receipt cannot prove approval.

For a legacy version 1 receipt only, the client issues one GET to
`campaigns/{campaign_id}/intent`. The response
must identify the campaign and `spec.sha256`. Its `versions` array must have
one stored row at the retained `intent_version` and one use of the retained
`receipt_id`. That row must contain the exact `review_receipt` object.
A newer version may coexist. The client returns only the matching receipt.
Missing support, denied access, ambiguous history and changes to any of these
fields end the read. There is no fallback to the current intent.

| Field | Meaning |
| --- | --- |
| `version`, `operation` | `reviewed-design-receipt/2` (legacy `/1`) and `link_review` |
| `campaign_id`, `spec_sha256` | Campaign UUID and digest of its specification |
| `intent_version`, `campaign_version` | Versions the owner reviewed for a v2 link, or the new versions created by a legacy link |
| `receipt_id` | Identifier of that write |
| `review_id`, `review_sha256` | Content ID of the local review and digest of the exact request |

A link records which question an owner reviewed. It gives no permission
to run a method. To identify the evidence behind a decision, use the
separate decision reader above.

### Verify one saved link through a hosted planner

Use a separate reader for an HTTPS deployment that accepts the visitor’s
`Authorization: Key` credential. The operator configures a fixed API root
including the content path. A saved record cannot set that address. If the
host uses a private certificate authority, pass the path to its PEM bundle
as `ca_file` when creating the reader.

```python
from measure_service.bo_campaign_client import HostedReviewReader

reader = HostedReviewReader("https://planner.example/content/example/api/v1/")

async def verify_link(receipt, original_bytes, visitor_key):
    return await reader.verify(receipt, original_bytes, visitor_key=visitor_key)
```

Supply the version 2 receipt as a dictionary and the exact UTF-8 bytes of
the original review. Get the key from the current visitor’s session. Keep
it out of the record and any exported files. A digest mismatch stops the
check locally. Otherwise the reader opens a fresh client for one GET to
the receipt route above. It ignores environment proxies, refuses redirects
and returns only the matching receipt. It never requests campaign settings.

A refusal or failed connection leaves current access unconfirmed. Clear
any previous live result before trying again. A retry repeats only the GET.
An offline copy remains readable but cannot confirm current membership.
The direct client above still uses its original API key and root.
