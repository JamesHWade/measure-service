# Inspect a campaign or recover a decision

Use the current campaign view to see what a planner proposes and what was
reported. To answer *why did we request review before the correction?*, use
the decision saved at that time. Current results alone cannot answer it.

[Compare the original decision and the correction in Suppose](decision-replay-walkthrough.md).

## Show history in a linked investigation

When someone opens History, the host lists decisions for the linked
campaign. Selecting a row retrieves the original choice, reason and evidence.
The [local adapter](../src/measure_service/decision_history.py) looks for a
correction in the same registry. The person reviewing the investigation
doesn't need a receipt ID, an exported report or the location of the store.

The host keeps the campaign link and receipts outside the browser. For each
request, run the installed Python with `-I -m measure_service.decision_history`.
Pass the absolute registry directory in `MEASURE_MCP_DATA_DIR`, the trusted
API root ending in `/api/v1/` in `MEASURE_BO_API_ROOT` and the current
member's key in `MEASURE_BO_API_KEY`. Keep these settings private to that
session. Never take them from an investigation file or a browser request.
The registry uses the local stdio identity. Only use a store the visitor
is authorized to read in full.

Send one UTF-8 JSON object (at most 16,384 bytes) on stdin, close the stream
and read one JSON object from stdout. Both operations require the linked
campaign UUID in `campaign_id`.

| Request | What the host receives |
| --- | --- |
| `op: "list"`, `cursor` omitted, null or the previous page's opaque string | One member GET to `campaigns/{campaign_id}/measurement-decisions` returns `measurement-decision-index/1`, the campaign ID, up to 20 `items` and `next_cursor` (null at the end). Each item contains a receipt and previews of the choice and reason. |
| `op: "read"`, `receipt` with the selected scope and digest | A fresh [exact revision read](#read-a-decision-with-a-planner-member-key) returns `measurement-history/1` with the verified `report` and `correction_status`. Use the decision in this report for the explanation. |

Keep the receipt saved at decision time. Check each page against saved
receipts by campaign, decision ID and revision. Reject any change to the
scope or digest. The adapter also checks `MEASURE_BO_CAMPAIGN_ID` and
`MEASURE_HISTORY_RECEIPT` when the host supplies them. A newly listed
receipt can pin a selection for the next read. It cannot prove what an
independent caller retained earlier. The adapter stores no session state.

This report covers one chromatography attempt and B's resolution. It
follows the direct result that supersedes B's original result. Exactly one
snapshot must cite that successor for the same contract, experiment and
attempt revision. The reader checks both sets of conditions, evidence origin
and digests. It never selects a correction by timestamp or value.

| `correction_status` | Contents |
| --- | --- |
| `verified` | The [offline report](reference-data/decision-history.json) fields, including the corrected assessment and snapshot. |
| `none` | The original fields only. The original result has no recorded successor. |
| `unavailable` | The verified original fields only. The correction was inaccessible, ambiguous or failed verification. |

The response lists `original_missing_analytes` and, for a verified
correction, `corrected_missing_analytes` alongside the report. Both come
from the observations. A zero measurement remains distinct from missing
evidence.

If the original cannot be verified, the only response is an `error` of
`unavailable` or `mismatch`. Clear any prior live display on failure.
Retrying checks membership again. No read updates the investigation,
planner, registry or receipt.

## Record a reassessment

History stays read-only. A host can also enable the separate
[recording command](../src/measure_service/decision_record.py). A campaign
member can then preview a reassessment. Only the current campaign owner can
record one. The planner appends a decision to History. Recording leaves the
investigation, measurements, campaign settings, suggestions and budget
unchanged. It authorizes no experiment.

Run the installed Python with `-I -m measure_service.decision_record` and
the same three private session settings as History. Send one JSON request
on stdin and read one reply on stdout. Keep the original receipt, preview
and confirmed receipt in the trusted host. The browser supplies the choice
and reason and confirms a particular preview. Never accept a decision
payload, endpoint, path or credential from the browser or a saved file.

### Prepare a preview

Send `op: "prepare"`, `campaign_id`, the original `receipt`, `choice` and
`reason` (1–2,000 characters, with some nonblank text). The command
repeats the authorized History read. It requires a verified direct
correction and a choice from the original alternatives. A separate GET
to `campaigns/{campaign_id}/intent` supplies `campaign_revision` and
`intent.intent_version`. Preparing writes nothing.

The reply contains `version: "measurement-decision-draft/1"`,
`decision_json` and `decision_sha256`. Display the exact proposed decision
and who can read it. Retain the original string and digest for confirmation.
The new decision increments the decision revision by one. It keeps the
decision and action IDs, planner, policy, origin and alternatives. The
corrected snapshot replaces the evidence reference and its observation ID
replaces the original input ID. The experiment and attempt digests stay the
same. Without a spending receipt, `remaining_min` is null.

### Confirm the reviewed draft

Send `op: "record"`, `campaign_id`, `decision_json` and `decision_sha256`.
The command checks the campaign, schema, canonical UTF-8 string (at most
64,000 bytes) and digest. It sends the two reviewed fields in at most one
POST to `campaigns/{campaign_id}/measurement-decisions`. It never regenerates
the draft. The host must bind confirmation to its stored preview. A matching
digest alone cannot establish who reviewed it.

The reply contains `version: "measurement-decision-recorded/1"`, `status`
and `receipt`. Only the first two outcomes carry a receipt.

| Status | Meaning |
| --- | --- |
| `recorded` | The planner created the revision (201) and returned its exact scope and digest. |
| `already_recorded` | An identical retry returned the same receipt (200), or an exact read verified the submitted decision after an interrupted reply. |
| `conflict` | The planner rejected a stale campaign, intent, competing decision or nonsequential revision (409), or the requested revision held different content. Refresh History before preparing another preview. |
| `unknown` | The reply was uncertain and the exact revision could not be verified. Keep the reviewed bytes and check History. Retry only that identical submission. |

As with History, refusals return only `error: "unavailable"` or
`error: "mismatch"`. A decision receipt establishes what campaign members
can read. Evidence delivery, optimizer consumption and spending require
separate records.

## Recover the original review offline

From an installed checkout, run the [history example](../examples/decision_history.py).

```sh
python examples/decision_history.py
```

In the [saved example](reference-data/decision-history.json), B's resolution
of 1.6 met the minimum of 1.5. The policy required all three analytes and
C had no assignment, so the planner fixture requested review with 12 min
left. After reprocessing, B's resolution fell to zero. C was still missing,
but B's failure alone ruled out acceptance. The first assessment stays
`unknown` and the second is `not_accepted`.

Both observations describe the same simulated attempt. The experiment
called for 8 min and the simulator ran for 9 min. That met the 10 min
limit and missed the 5 min preference. The [observation contract](observation-evidence.md)
assesses duration separately from analytical acceptance. Neither observation
qualifies as a physical measurement.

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

## Read a decision with a planner member key

Use [collect_bo_decision_evidence](../src/measure_service/bo_campaign_client.py)
with a planner that retains version 2 decisions. Pass an initialized measurement
session and the saved receipt, a dictionary with only `scope` and
`decision_sha256`. Configure the trusted API root and the member's key
independently.

```python
import httpx
from measure_service.bo_campaign_client import collect_bo_decision_evidence

async def recover(api_root, member_key, measurements, receipt):
    async with httpx.AsyncClient(
        base_url=api_root, headers={"X-API-Key": member_key}, trust_env=False
    ) as client:
        return await collect_bo_decision_evidence(client, measurements, receipt)
```

The API root must end at `/api/v1/` and use HTTPS except on loopback. The
client makes one GET to
`campaigns/{campaign_id}/measurement-decisions/{decision_id}/revisions/{decision_revision}`.
The campaign ID is a canonical UUID. The decision ID is a single segment
of ASCII letters, digits or `._~-`, excluding `.` and `..`. The query carries
`planner`, `campaign_revision`, `intent_revision` and `action_id`. The digest
stays local.

The planner must return the bare `measurement-decision/2` object in at most
64,000 uncompressed bytes. The client rejects redirects and duplicate JSON
fields. It passes the response to `collect_decision_evidence`, which verifies
the scope and digest before asking the measurement service for records.
Read a later correction separately with its own snapshot reference.

A non-200 response raises `BOReadRefused` with the HTTP status. A 404 alone
cannot distinguish a missing route from a private or absent decision.
If access fails or the planner lacks history, stop there. Retrying the
receipt repeats the same GET. The reader never tries current settings,
intent history or review links as substitutes.

### Verify the authenticated replay on loopback

The default tests use a mock HTTP transport. For the
[opt-in check](../examples/qualify_bo_decision.py), use a separate planner
checkout with an installed `.venv/bin/python` and a `scripts/decision_history.py`
helper that supports `seed DIR`, `serve DIR --fd FD` and `state DIR`. A planner
with only the public campaign routes below cannot run this check.
On macOS or Linux, with the measurement service installed and the compatible
planner in `../planner`, run

```sh
export MEASURE_BO_HISTORY_ROOT="$(cd ../planner && pwd)"
python examples/qualify_bo_decision.py --output-dir replay
```

Setup creates disposable stores and accounts. It saves the original decision
under the new campaign ID and revisions, checks its digest and keeps a
separate receipt before recording the correction. The planner serves only
on `127.0.0.1`. Each pass starts fresh planner and measurement processes.
A member must recover the same report twice. Each pass discovers the
correction and compares it with the snapshot retained during setup.
A second account must receive
403 or 404, while an invalid key must receive 401. The check also changes
the requested intent revision and the retained digest independently. Both
reads must fail.

The command compares the planner's campaign, suggestions, results, drafts,
budget and decision digests with the state after setup. One suggestion and
one draft stay pending. Six evaluations remain unused. That allowance is
separate from the 12 min in the decision. The measurement database and
receipt must stay byte-identical.

The new directory contains only `receipt.json` and `decision-history.json`.
The latter has the offline report's shape. Omit `--output-dir` to print the
checks and report without keeping files. This exercise tests a local planner
with a synthetic decision and a local stdio measurement identity. It does
not establish hosted access, evidence delivery or instrument execution.

### Launch a local history client

With the same environment, a planner that also supports the index and
`revoke DIR`, and a checkout with the service installed in `.venv`, run

```sh
.venv/bin/python examples/qualify_bo_decision.py --client \
  "$PWD/.venv/bin/python" -I "$PWD/tests/fixtures/decision_history_host.py"
```

The [test host](../tests/fixtures/decision_history_host.py) opens the list
and reads the selected decision twice with fresh adapter processes. It
requests removal of its own membership, then checks that both operations
fail. The harness compares the same planner records, receipt and registry
before and after the reads.

To exercise a client, replace the arguments after `--client` with the
absolute path to its trusted executable and its arguments. The harness
starts it in a temporary directory with the session settings above,
`MEASURE_HISTORY_PYTHON` (the installed interpreter), the campaign ID and
the independently retained receipt. It removes the stores when the client
exits. Only the test harness accepts a line of `REVOKE` on client stdout
and replies `REVOKED` on stdin. The adapter has no write operation.

### Verify recording and restart on loopback

Use a disposable planner helper that supports `seed DIR --with-owner`,
the intent revision fields and the owner POST. With the same
`MEASURE_BO_HISTORY_ROOT` set above, run

```sh
.venv/bin/python examples/qualify_bo_decision.py --with-owner
```

The [synthetic client](../examples/record_reassessment.py) prepares two
previews, checks that a viewer cannot record one, records the owner's choice
and checks the competing preview for conflict. After restart it resends the
identical draft and checks both revisions as a viewer. Each command starts
a fresh adapter. The harness permits one new decision digest and compares
the remaining planner state, registry and original receipt with setup.

To launch a trusted test client instead, put `--with-owner` before
`--client`. The harness supplies the owner key in `MEASURE_BO_API_KEY`
and the second account's key in `MEASURE_BO_VIEWER_KEY`. A line of
`RESTART` on client stdout restarts the planner. Read `RESTARTED` and the
new loopback API root on one line from stdin before reconnecting. `REVOKE`
still removes the viewer. These controls belong only to the test harness.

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
counts, batch size and `historical_decision_supported: false`. That flag
describes the current-state routes. The command does not probe for a
separate decision endpoint. It uses HTTPS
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
