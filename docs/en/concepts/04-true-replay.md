# Replay and Datasets

## Choose a validation method

| Method | What runs | What it tells you |
| --- | --- | --- |
| Reference note check | Checks that changes are limited to Markdown under the experience directory and reviews the notes and their entry point. | Can support publication through the note check; no Agent runs. |
| Candidate execution | Runs the Candidate in a real Agent. MA cases that support historical comparison reuse the original Session as the baseline and start only a Candidate Session. | Shows whether the new version can do the task. Differences from history are observational. |
| Full A/B | Holds the case and environment fixed and runs independent baseline and Candidate Sessions. | Checks formal changes for improvements and regressions. Turns, tool calls and token usage are compared after both sides meet the Checklist. |

The Checklist evaluates task completion item by item. When the Judge finds an unmet item, Replay follows up unless an external blocker or an execution limit prevents it. If the Judge is temporarily unavailable, Candidate Validation reassesses the archived delivery first. If the original Replay Sessions have closed and follow-up is still needed, the same validation job can rerun that case once with the frozen inputs. Full A/B reruns both branches together rather than comparing branches from different attempts.

If original materials, tools or output evidence are missing, inspect blocked or unassessed items. Missing metrics remain unavailable.

## Choose datasets and inspect results

Open a Dataset Case to preview input images, play input videos, and read the original user messages and Agent replies. Attachments recorded only in the original Session are shown separately; if their bytes were not archived, they are not marked as available Replay inputs.

- **Candidate-source datasets:** Trace changes to real source Sessions and test the problem the Candidate is meant to solve. Candidates with real sources are prepared in the background. Dataset details show cases with missing materials.
- **Historical regression datasets:** Keep earlier tasks to check that new versions still handle them well.

When full A/B uses both kinds of cases, it pins the selected cases and dataset revisions before execution. To pass, at least one Candidate-source case must demonstrate an improvement, and every selected case must demonstrate no regression. A tie is sufficient for a historical case. A confirmed regression on any case blocks the gate; an improvement elsewhere cannot offset it. An unverified case (for example, one with missing comparable metrics) is not a tie. Original-Session comparisons are observational and do not count as controlled A/B evidence for publication.

Browse the two types separately in **Validation → Datasets**. Use **Evolution → Candidate Replay Records** to inspect runs, Candidate versions, source Sessions, Checklists and outputs. See [Evolution and Publishing](./02-evolution-loop.md) for publication status.

MA uses its [integration settings](../agent-integrations/02-managed-agents.md) to prepare Replay environments. For a custom Agent, an administrator can bind a [Replay Adapter](../api/03-replay-branch.md). For API calls and read-back options, see [Datasets and Replay Results](../api/05-operations.md#4-datasets-and-replay-results).

## Inspect a single file change

Open **File-level replay evidence** on a Candidate to compare access by case. A directional result requires one changed file, a comparable A/B pair and a related read or script execution. Candidate-only runs, original Session comparisons, search hits alone and multiple changes do not establish individual impact. A later run of a script named by a read file is a trace to inspect. Missing receipts leave access unknown.

Check source tasks first and then historical cases. TE flags overlap with source Session IDs. Different Sessions can still repeat the same task, so examine inputs and nearby counterexamples before concluding that the change transfers. When independent selection is available, retain the intended change and its dependencies in a new revision and validate again. File evidence does not change the existing publication gates.

When source inputs are identifiable, TE checks recorded original Session IDs, requests and material digests for overlap. Other inputs are summarized separately as Candidate wins, baseline wins, ties or undetermined. Up to 64 trackable changed files are detailed. Semantic paraphrases may still overlap, and separate inputs do not prove transfer across users.

For a change limited to reference notes, a lightweight check remains the default. To evaluate a note on its own, select **Run A/B for reference notes** after the check, or send `{"validation_method":"full_ab"}` to `POST /api/skill-candidates/{candidate_id}/evaluate`. Automatic retries keep the full A/B method for a revision already evaluated that way. Missing cases or observations leave the comparison inconclusive. A failed A/B cannot be replaced by a lightweight check to publish the same revision through the validation gate. Explicit operator confirmation is recorded separately.
