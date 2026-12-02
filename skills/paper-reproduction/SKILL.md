---
name: paper-reproduction
description: Run a paper reproduction inside an MCP-enabled agent and deliver the final offline figure-and-table comparison HTML. Use for research reproduction, evidence audits and reporting completed workbench runs.
---

Use the paper-reproduction MCP tools from the current host. Read get_workflow to inspect the graph. Use stage_inputs for a live experiment with the paper materials and a paper-hash-bound independent acceptance plan. Keep target values, result panels, abstract and unblinded code search away from the implementing runner. Use start_run, poll run_status with the returned ID, and call get_report at completion. Live runs require configured runner and independent verifier services and review routes. A demo exercises the same terminal delivery without those services.

The report terminal must return a local report.html. Keep report.json as the machine-readable verdict. Lead with the result plates and numeric contrast table. Preserve figure identifiers, panel order, units, sample inclusion rules and reference locations. Pair each available original with a separately generated result from the archived run. A method diagram redrawn on synthetic inputs is a principle illustration; label it separately from a measured plate. Show what agrees, what differs, the method/code used, and whether a proposed cause was tested. Retain missing panels as explicit gaps. Never treat reproducible execution or matching graphics as permission to override failed scientific limits.

For reproduced figures the runner may emit the optional archived figure contract in references/plates.md. Let the post-unblinding reporter map the original figure asset to its independently produced counterpart; the runner must not receive original result figure content as a hint. Do not put raw skeptical critique, credentials or unrestricted directory contents in the report. Deliver the report path to the user, including when the outcome requires review.
