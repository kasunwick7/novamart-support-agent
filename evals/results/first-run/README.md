# First evaluation run (kept as evidence)

The submitted results are one folder up. This is the first full run (2026-12-05, agent version 14, 70 of 72 runs passed), kept because what it found changed the code and one check:

- `refund-earbuds-179` failed 2 of 3 runs on its Source line: the replies cited `warranty_policy.pdf` as well as `returns_policy.pdf`. Both replies say faults reported after 48 hours go through the warranty process, so the extra citation was correct; the case was too strict. It now accepts either Source line (author decision). Not a prompt change.
- Run 1 of that case also showed a bug no check looked for: the model typed a raw citation marker (Unicode private-use characters spelling `filecite turn0file0`) into its text, and the customer would have seen it. `novamart/replies.py` now strips such markers, and the grader fails any reply that still contains one (`citation_marker`).
- The header's `version 14, ?`: the `?` came from the `injection-file` runs that Prompt Shields blocked before the agent ran. The grader now leaves those out of the version list.

These files are as the run wrote them; the grader changes above were made afterwards.
