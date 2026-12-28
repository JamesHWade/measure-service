# Recover a simulation for an external planner

The local worker accepts synthetic trials only. The calling planner authenticates the operator, checks the current goal and decision revisions, reserves capacity and issues an approval. It owns the campaign, accounting and consumption receipts. The worker keeps one attempt journal. It never contacts an instrument or creates another campaign.

The trusted parent starts a fresh process for each message. Use an installed copy of the package, one private persistent journal and fixed arguments supplied by the host. Anyone who can open the journal can read the evidence. Do not expose this command as a network service. Campaign and owner IDs are caller assertions and do not authenticate anyone.

From a checkout with the installed environment, inspect support before preparing a draft.

~~~sh
echo '{"command":"capabilities"}' | .venv/bin/python -I -m measure_service.simulation_delivery attempts.sqlite demo owner
~~~

Send one JSON object on standard input. Read the JSON reply only on successful exit. A missing reply leaves the outcome unknown.

* Every operation except discovery includes the exact same approval. It identifies the campaign, owner, action, reviewed request digest, accepted revision, intent revision, profile, settings and reservation. The protocol version is `simulation/1`.
* Execute once per accepted action. The worker writes a claim before computing. Repeated execution with the same approval reads that attempt. Changing an approval under its original ID fails. After an interruption, inspect the original attempt. An unknown attempt must stay reserved. Only a confirmed failure permits a fresh decision, with previous use retained.
* Deliver returns the original snapshot and actual use under a stable attempt key. Save the envelope. Its digest covers the compact, sorted JSON body with ASCII escaping and finite numbers. The planner should accept one matching body per key and reject changes.
* Confirm with the planner's consumption receipt after matching the campaign, action, delivery key, digest and spend. A transport acknowledgment is insufficient. If the reply disappears, look up that key and digest before resending. Reuse the saved evidence.
* Correct appends a linked chromatography analysis after confirmation. The first snapshot, charge and receipt stay intact. Retrying a correction returns the same analysis.

Coating uses one or two settings from 140 to 160 °C, 60 minutes per cure and at most six independent preparations. Strengths in MPa are deterministic examples. Chromatography spends nine minutes for an eight-minute intention. The correction changes B from 1.6 to zero and leaves C missing. The block example uses ten of twelve reserved minutes for two four-minute blocks and one two-minute setup.

See the [executable examples](../tests/test_simulation_delivery.py) for the approval and receipt fields, concurrent requests, changed content and recovery limits.
