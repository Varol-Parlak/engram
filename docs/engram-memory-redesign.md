# Engram’s memory and classification redesign

Engram should organize your personal life and projects across English and Turkish notes and conversations. Its local model should understand complete thoughts, save useful changes automatically and explain each answer from relevant evidence.

**What changes first.** A single sentence can contain a decision and several tasks. Engram will give each its own history, connect them to the right project and let you undo one change without losing later edits. Unclear or conflicting changes go to Review.

**Starting point.** At commit `a712240`, the local classifier found 22 of 27 expected items but generated 38 suggestions. Only 10 of 19 project assignments matched both the category and project. Ask passed all seven answerable cases and withheld answers on both unsupported cases. These examples guided development, so release requires fresh tests.

[Engram implementation sequence and release checks](engram-implementation-plan.md)

## In scope

- **Model requirement.** Use the selected local model to interpret meaning, classify memories, identify relationships and answer questions. Remove keyword overrides and the fallback classifier. Keep ordinary text search and structural checks.
- **Context.** Use the surrounding conversation and project history to understand a complete thought, including changes of mind.
- **Connected memory graph.** Link projects, people, ideas, decisions, tasks, problems and solutions. Give each memory its own evidence, history and status. Bring related memories together when useful, including across projects.
- **Automatic project intelligence.** Keep project profiles current using conversations, notes, README changes and local Git history. Track features, work in progress, unresolved problems and priority changes. Distinguish what the project records show from what you intend.
- **Task progress.** Update progress automatically. Show “Likely complete” when the evidence is convincing but incomplete. Mark work complete when strong evidence covers the entire task. Reopen the same task when newer evidence warrants it.
- **Full personal memory.** Let the model judge what will be useful later. Include personal facts, preferences, habits, experiences, ambitions, recurring problems, ideas and project work. A memory can stand on its own without a project.
- **Selective knowledge extraction.** Save useful explanations, solutions and proposals from assistant replies with the original author and source. Link a later decision or verification to the suggestion it concerns.
- **Learn from patterns.** Learn everyday preferences and habits automatically from independent conversations. Label each inference, link it to the supporting passages and revise it when the pattern changes.
- **Learn from corrections.** Apply corrections immediately, use similar past examples when classifying new information and adapt as patterns emerge. Keep this feedback local, without retraining the model.
- **Personal privacy.** Keep processing and storage local. Remember sensitive facts you explicitly share. Never infer sensitive traits from indirect behavior. Give you control over what Engram uses.
- **Selective forgetting.** Remove a chosen memory and block its supporting passage from AI answers and automatic relearning. Keep the original available in manual search and preserve unrelated memories.
- **Automatic memory.** Create memories and update existing ones when the evidence is clear. Keep the source and make each automatic change visible and undoable.
- **Review exceptions.** Pause uncertain, conflicting or potentially destructive changes for review. Show the proposed change alongside the existing memory and the evidence.
- **Answers.** Answer when the evidence is clear, preserve the original wording in citations and keep suggestions separate from decisions.
- **Continuity.** Keep capturing and importing during model outages. Resume pending AI work after recovery. Preserve existing memories and corrections when upgrading.

## What deserves a memory

Judge whether a thought will be useful later before classifying it. Consider whether it changes something, explains a decision, adds evidence or records a durable preference, constraint or intention. A clear but routine instruction can stay in the searchable archive without generating a review request.

### Examples

| What you say | What Engram would keep |
| --- | --- |
| “I work best in the morning.” | A personal preference, with the original statement as evidence. |
| “I want to build a live subtitle app someday.” | An idea you can revisit without a deadline or an assigned project. |
| “That importer failed again with the same file.” | New evidence for the matching problem, if the context identifies it. |
| “Run the tests again.” | The searchable conversation, with no lasting memory or review request. |

### Knowledge from AI conversations

Keep assistant knowledge when it solves a recurring problem, explains a useful concept or offers an approach worth revisiting. Leave routine replies searchable. A suggestion can be valuable before you adopt it.

| Conversation | What Engram should remember |
| --- | --- |
| An assistant suggests SQLite for local storage. | An attributed proposal, available when you ask what the assistant recommended. |
| You say “Let’s use SQLite for Engram.” | A decision you made, linked to the proposal. This alone says nothing about implementation. |
| An assistant says “The migration passed.” | A reported result. Repeating the claim in a summary adds no independent evidence. |
| You confirm that existing libraries opened and their records survived the migration. | Evidence for the specific behavior you verified. Keep the original proposal and decision accessible. |

**Evidence checks.** Link a short confirmation to an earlier suggestion only when the reply clearly identifies one option in the same conversation branch. Keep both dated passages. If the user says “sounds good” after several alternatives, preserve the suggestions and leave the choice unresolved.

**Acceptance check.** Ask “What did the assistant suggest?”, “What did I choose?” and “What did we verify?” at each stage. Check that Engram answers from the right speaker and date, withholds unsupported conclusions and respects exclusions on either passage.

## Learning from repeated choices

Engram should distinguish what you said from what it inferred. If you repeatedly choose local tools for personal projects, it can infer a preference for local tools in that setting. You should be able to see the choices behind the inference. It should leave room for exceptions and update the inference as your choices change.

### Evidence checks

- Count distinct occasions. Repeated imports, copied quotations, restatements and alternate branches of one exchange should not count as independent choices.
- Preserve who said what and which reply answered which message. An assistant suggestion alone says nothing about your preference. For older imports with uncertain conversation history, avoid treating adjacent messages as proof of agreement.
- Keep the inference as narrow as the evidence. A request for help with a tool shows interest in that situation. It does not prove you use that tool every day.
- Give explicit corrections priority. If a source is removed, reassess any inference that depended on it and withdraw it if the remaining evidence is insufficient.

### How corrections guide future classifications

A correction settles the case you edited. It also gives Engram an example to consider when a similar case comes up. Repeated, independent corrections can establish a pattern, while clear evidence in a new message can point elsewhere.

For example, you move several transcription ideas from Nimbos to your live captioning project. Engram should consider those examples when you mention subtitle timing. It should still assign “Add voice commands to Nimbos” to Nimbos.

#### How feedback affects later suggestions

| Your action | Immediate effect | Effect on later suggestions |
| --- | --- | --- |
| Correct the project on one task | Preserve the corrected assignment. | Compare similar passages with this example. A shared word alone cannot decide the project. |
| Rename a task | Keep its identity and corrected title. | The old wording can help identify that task without blocking future status changes. |
| Reject a link | Remove that specific relationship. | A rename should not bring the rejected link back. Other valid connections remain possible. |
| Dismiss one proposal | Suppress that suggestion. | Leave other claims in the passage eligible. A dismissal alone does not establish that the claim was false. |
| Forget a passage | Remove it from AI use. | Exclude the original text and any examples derived from it, even after a rebuild. |

**How it works.** Reuse the local activity history to track the affected field, relationship or passage. Retrieve only a few relevant, permitted examples. Check the proposed result against active corrections before saving. Undoing a correction should also stop its use as guidance.

**Acceptance check.** Compare the same set of fresh English and Turkish messages with and without prior corrections. Count repeated mistakes and new errors on similar but unrelated topics. Verify that a rebuild preserves the effect of active corrections and that undo removes it.

## Sensitive personal information

**Direct statements can become memories.** If you write “I have a peanut allergy,” Engram can remember it with the original passage. Asking about allergies, even across several conversations, does not establish that you have one. A statement about someone else must stay attributed to that person.

**The same rule applies when answering.** Engram should not use a pattern of questions to imply a sensitive fact it would be barred from saving.

### Privacy controls

- Let you inspect and correct each memory, see how Engram uses it and choose which supporting passages to exclude. Keep permanent source removal separate.
- Keep credentials such as passwords, API keys and private keys out of model inputs, semantic indexes and generated memories. The current app can exclude a flagged passage from Ask while still indexing it. Apply the same exclusions before either operation and check existing indexes during migration.
- Test the difference between a direct statement, a question, a quotation and a statement about someone else in both English and Turkish. Check that rebuilding the index or importing the same conversation again respects the user’s privacy choices.

### How selective forgetting works

If a conversation contains a personal disclosure and a decision to use SQLite for Engram, forgetting the disclosure should leave the database decision intact. You can still open the full conversation through manual search. Ask can cite the database decision without showing the disclosure.

**The exclusion follows the evidence.** A rebuild, duplicate import, copied passage or nearby excerpt cannot restore a forgotten memory. A genuinely fresh statement about the topic can supply new evidence. If Engram cannot tell whether it is a copy, keep it out of automatic memory. An explicit request to remember the fact again can establish it from new evidence.

**How it works.** Record which parts of each source support a memory. Apply exclusions before indexing or sending text to a model. Check nearby context, project summaries, citations, conversation history and work already in progress. Rebuild affected summaries from allowed evidence.

**Shared passages.** If the same sentence supports two memories, preserve the unrelated memory and use only a safe excerpt for AI. If the details cannot be separated, withhold the shared passage and show which memory has lost usable evidence.

**Acceptance check.** Forget a disclosure during an active Ask session. Verify that a follow-up, an index rebuild and a duplicate import cannot recover it from the excluded passage. Confirm that manual search still finds the original and the unrelated project decision still answers correctly.

## Project intelligence

A project profile should explain what the project does, what has changed, what remains open and why a priority changed. Ask and the memory classifier should both be able to use the profile and follow each claim back to its source.

### Example from Nimbos

| Evidence | What the profile can say |
| --- | --- |
| You write “Voice commands would be nice.” | Voice commands are an idea. There is no commitment yet. |
| The README describes voice input. | The documentation describes voice input. |
| A commit says “Implement microphone input handling.” | Local history records work on microphone input. The full feature may still need work. |
| You say “Recognition still needs work.” | Recognition remains an open problem. The microphone change and the problem can both be true. |

### How project context works

- Reuse the existing project ID, folder binding and timeline. Summarize changes as new evidence arrives. Scanning the same commit twice should never produce two memories.
- Track the source, date and exact excerpt behind each profile claim. Link both README versions when describing a change. Show uncertainty when local history is incomplete. A commit title alone cannot establish a release or personal decision.
- When classifying a new message, retrieve a short list of relevant profiles and existing memories using the current conversation, project names, descriptions and semantic search. Let the model compare them and leave unrelated personal memories outside projects.
- Respect manual corrections and forgotten passages across profiles, timeline summaries and Ask. Check that an old README excerpt cannot reappear in a later change summary.

**Acceptance check.** Ask what remains to finish voice commands. Engram should cite the microphone work and the unresolved recognition problem separately. A new conversation about subtitles should not inherit the Nimbos project solely because it also mentions audio.

### When work is complete

Judge progress against the actual goal of the task. A README change can prove that instructions were added. Those instructions alone cannot prove the feature works.

| Evidence for the same voice commands task | Result |
| --- | --- |
| Microphone input works, but recognition still fails. | Keep the task open and record the remaining problem. |
| Commits describe every planned component and the README documents the feature. Operation remains unverified. | Show **Likely complete** and explain what remains unverified. |
| New evidence confirms the full requested workflow works. | Mark **Complete** and link the evidence. |
| A later report confirms the same workflow has stopped working. | Reopen the existing task and keep the earlier completion in its history. |
| An earlier completion message arrives in a later import. | Keep it in history without reversing the newer state. |

**Dashboard behavior.** Keep a likely completion visible in open work with a distinct label. The dashboard and the 30-day forgotten work list currently rely on the open state. Keep the label separate from that state so an uncertain result cannot silently hide a task.

**Review behavior.** If a reported problem could be a separate issue, show the existing item, the proposed change, dated evidence and the reason for uncertainty. Let the user reopen the item, attach the evidence, create a separate issue or dismiss the suggestion.

**Acceptance check.** Verify that the same task appears once across the dashboard, timeline and Ask. Each should agree on its current status and preserve older evidence. Test partial fixes, reopened work, duplicate imports, manual corrections and removal of the only evidence for completion.

## How automatic memory should work

If you write “Postpone Nimbos voice commands to version two. Keyboard shortcuts come first,” Engram should update the existing voice commands item when the match is clear. The earlier idea stays in its history. You can inspect the source and undo the change.

If two projects have a matching item and the conversation does not identify which one you mean, Engram should ask you to choose before it changes either one.

### Checks before saving

Before applying a change, verify the source, identify a single current memory and check whether the new evidence is actually newer. Importing an old conversation today should never make an old decision current. Preserve manual corrections.

**Undo only the affected change.** If Engram marks a task complete and you later fix its title, undoing the automatic change should restore the earlier status and keep the corrected title. If later work makes reversal ambiguous, show what would be affected and ask for review.

The current app limits automatic filing to certain ideas and notes identified by rules. The redesign needs new tests for automatic updates, including stale sources, duplicate imports and later edits.

## Connected memories

A single thought can lead to several pieces of work. Keep the links between them so you can ask what led to a decision, what work remains and where else the same solution could help.

### Example of one idea across two projects

| Memory | Relationship | Current status |
| --- | --- | --- |
| Local speech recognition | Shared idea for Nimbos and a live caption app | Adopted in Nimbos, under consideration for captions |
| Use local recognition in Nimbos | Decision that adopts the idea | Active |
| Connect the microphone | Task that implements the Nimbos decision | Complete |
| Test recognition in noisy rooms | Another task for the same decision | Open |
| Background noise reduces accuracy | Problem related to the test | Unresolved |
| Filter background noise | Assistant proposal for the problem | Unverified |

Completing microphone input should leave the noise test open. A decision in Nimbos should not commit the caption app to the same choice. Ask should explain the connection and where each project stands.

### How the links work

- **Separate the subject from its status.** A task can be open, postponed, completed or cancelled. Reopening it changes its status and adds to its history. A replacement decision links to the earlier choice and keeps the original reasoning available.
- **Support multiple claims per passage.** Engram currently accepts one classification per passage and skips evidence already linked to an item. A sentence such as “We chose SQLite, so implement migrations and add rollback tests” should support one decision and two separate tasks. Keep exact evidence for each.
- **Link related work without merging it.** Give each memory a stable identity. Record what each link means, which project it applies to and what supports it. Similar wording can suggest a link. It cannot establish that two tasks are identical.
- **Keep changes local to their scope.** When a decision changes, preserve completed work. Flag dependent tasks that may no longer apply. Update their status only when the evidence supports the change.
- **Keep every view consistent.** Count each task once, even when several topics link to it. Preserve relationships through undo, rebuild, export and restore. Reassess affected links after forgetting a passage.

**Acceptance check.** Process the SQLite sentence twice and verify one decision and two tasks. Complete just one task. Then reverse the decision and confirm that the completed task retains its history, the other task has an explicit disposition or awaits review, and unrelated projects stay unchanged.

## Outages and upgrades

**Keep capture running.** If Ollama stops, keep approved capture, imports, project scans, manual filing, text search and existing memories available. Show pending work in Status. Ask can show eligible matching passages while it waits for the model. Never substitute a rules classifier, another model or a cloud service.

**Resume safely.** Preserve the queue across restarts. Track chat and embeddings separately so an unavailable embedding model does not block classification. Give live questions priority over background work. Let the user pause, resume or retry jobs. Each change should apply once, even after a crash.

**Preserve the existing library.** Upgrade in place after a verified backup. Keep identities, evidence, history, corrections and privacy choices. Start with new captures and known pending work. Offer an optional preview and resumable scan of older material by date, source, project or whole library. An old import cannot silently overwrite a newer decision.

**Restore carefully.** Reapply available privacy exclusions before AI resumes. If a backup predates those choices and there is no reliable record of them, pause AI use until the user reviews the gap. Existing external exports and older backups can retain the original content.

## How Ask should answer

Match the question’s subject, time, speaker and conditions. Resolve follow-ups from the conversation and check claims against the original allowed evidence. One clear passage can answer a question. A similar object, an earlier attempt or an assistant suggestion cannot stand in for the requested fact.

Answer supported parts directly. State what remains unknown. Link each claim to its source. For a comparison, give the requested result and cite each input. Check that the answer preserves the meaning of the quote in the user’s language.

**Acceptance check.** A question about a sample’s planned oven time should return only its planned 23 minutes. A question about an approved material should find the approval even in passive wording. A question about the difference between 42 and 34 minutes should give eight minutes and cite both inputs.

## Delivery and verification

| Step | Deliverable | Evidence to move forward |
| --- | --- | --- |
| 1 | Fresh bilingual evaluation and a small prototype in a disposable library | Compare whole thoughts, project context and correction examples against the current classifier. |
| 2 | Source tracking and privacy controls | Forgotten content stays out of AI use after rebuild and reimport. |
| 3 | Durable work queue and removal of rules fallback | Capture survives a model outage and a restart. Each job applies once. |
| 4 | Classification in context | Mixed notes produce the right independent memories. Routine chatter creates no work. |
| 5 | Connected memories and reversible updates | Project changes preserve unrelated tasks and later manual edits. |
| 6 | Profiles, feedback, Review and Ask | The same evidence supports consistent answers and status across views. |
| 7 | Migration, release checks and local trial | Old backups restore safely. A seven-day trial checks missed items and unnecessary review. |

**Initial release targets.** On fresh examples, aim for at least 90% precision and recall for useful memories, 95% accuracy on assigned projects and 98% correct automatic changes. Report coverage as well as accuracy. Any observed privacy leak, false commitment, false closure or destructive overwrite blocks the affected automation.

**Rollout.** Compare proposed changes before allowing writes. Enable automatic actions by category once they pass. Keep failing categories available for review. Start with the existing local Qwen and Nomic models. No fine-tuning, cloud processing or source code scanning is planned.

**Planning status.** The remaining product choices use the recommended defaults. The plan is ready for implementation review.
