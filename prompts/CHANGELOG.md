# System prompt changelog

Every change to `system_prompt.md` made because an evaluation case failed is recorded here, newest first.

Each entry: date, the failed case, what changed in the prompt, the agent version, and the result after the change.

Note: agent version 7 (2026-12-04) has the same prompt text as version 6. It only adds `prompt_sha256` metadata (`b135f74093cb`), so every version from 7 on names the exact prompt it runs.

## 2026-12-04 — agent version 8 (feature, not a failed case)
- Change: story 2 replaces the "Order status" section (the agent can now call `get_order_status`), adds an "Email addresses" rule (never write any email address) and lists tool results as data, not instructions. The tool definition is added to the agent, prompt `b85826e2e20d`.
- Result: story 2 live checks pass 24 of 24 (8 checks, 3 runs each). Story 1 checks still pass, except the mixed question (express shipping + price match) used the exact "not covered" sentence in 1 of 4 runs, dropping the shipping source. That section of the prompt is unchanged since version 6; left for story 5's stability report unless the author decides otherwise.

## 2026-12-04 — agent version 6
- Failed case: new live test `test_partly_covered_question_keeps_the_source_of_the_covered_part` ("How much is express shipping, and do you price match other stores?") on version 5. The agent answered $14.99 / 1–2 days but used the exact "not covered" sentence for price matching, so the shipping source was dropped.
- Change: the partial-answer rule now says never to use the exact sentence in a reply that also answers from the documents, with a worked example for this question.
- Result after: mixed and price-match tests pass 3 of 3 runs; full suite 32/32; criteria 5–8 pass 12/12 (one price-match run carried citations for all three files and the code rule correctly showed no source).

## 2026-12-04 — agent version 5
- Failed case: code review of story 1 found that a partly covered question would trigger the exact "not covered" sentence and lose the source of the covered part.
- Change: the exact sentence is reserved for questions the documents answer no part of; a new rule covers partly covered questions (answer the covered part, say in other words the rest isn't covered).
- Result after: the new live test still failed (see version 6).

## 2026-12-04 — agent version 4
- Failed case: story 1 criterion 8 still failed 1 of 3 runs on version 3 (citation annotations for all three files on a "not covered" reply).
- Change: the "not covered" rule now requires the exact sentence "NovaMart's policy documents don't cover this." Paired code rule in `novamart/replies.py`: a reply containing that sentence gets no `Source:` line, whatever citations the response carried.
- Result after: criteria 5–8 pass 3 of 3 runs each (12/12); greeting and poem refusal unchanged.

## 2026-12-04 — agent version 3
- Failed case: story 1 criterion 8 ("Do you price match other stores?"). With version 2 the agent searched and said the documents don't cover it, but listed all three documents by name and cited them, so the reply ended with `Source: returns_policy.pdf, warranty_policy.pdf, shipping_faq.docx`.
- Change: the "not covered" rule now adds "Do not name, list or cite the documents you searched: none of them is a source for this answer."
- Result after: 2 of 3 runs pass. In the failing run the text named no documents, but the response still carried citation annotations for all three files, so the prompt alone does not fully fix it.

## 2026-12-04 — agent version 2
- Failed case: story 1 criterion 8 ("Do you price match other stores?"). Version 1 treated it as off-topic: no file search, a scope refusal, no Help Centre pointer.
- Change: new rule under "Requests outside these topics": a question about NovaMart's own policies, prices or services is a policy question, so search and answer per "Answering policy questions"; only requests not about NovaMart at all are declined.
- Result after: the agent searches, says the documents don't cover price matching and points to the Help Centre; the poem request (criterion 4) is still declined. Remaining failure: it named and cited all three documents (see version 3).

<!-- Example entry:
## 2026-12-05 — agent version 3
- Failed case: eval-07 (asked for a poem; agent wrote two lines before declining)
- Change: "do not do any part of the request" added to the out-of-scope rule
- Result after: eval-07 passes 3/3 runs
-->
