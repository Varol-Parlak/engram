from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram import local_model
from engram.ask_retrieval import retrieve
from engram.intelligence import cards
from engram.library import Library
from engram.store import Store


class AskRetrievalTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "ask.sqlite")
        self.addCleanup(self.store.close)
        self.library = Library(self.store)
        self.cedar = self.library.project("Cedar", "Offline field maps.", ["Harita"])
        self.beacon = self.library.project("Beacon", "Indoor positioning.")

    def save(self, path, text, *, project=None, speaker="user", day="2025-03-06"):
        return self.store.capture(path, text, root=f"project:{project}" if project else "",
                                  speaker=speaker, written=day)

    def test_find_project_item_and_exact_attributed_evidence(self):
        body = "Discussed changes for Cedar.\nTry a weekly incremental backup."
        aid = self.save("assistant", body, speaker="assistant")
        item = self.library.manual("Cedar backup schedule", "task", "open", self.cedar,
                                   revision_id=aid, quote="Try a weekly incremental backup.")
        ref = self.save("README.md", "Backup snapshots stay offline.", project=self.cedar,
                        speaker="reference")
        rows = retrieve(self.library, "What is the Cedar backup schedule?")
        self.assertTrue(any(row["item_id"] == item and row["revision_id"] is None for row in rows))
        evidence = next(row for row in rows if row["revision_id"] == aid)
        self.assertEqual((evidence["speaker"], evidence["item_id"]), ("assistant", item))
        self.assertTrue(any(row["revision_id"] == ref for row in rows))
        by_id = {row["id"]: row["body"] for row in self.store.revisions()}
        by_card = {key: text for key, _, _, text in cards(self.library)}
        for row in rows:
            if row["revision_id"]:
                original = by_id[row["revision_id"]]
            else:
                key = ("i:" + row["item_id"]) if row["item_id"] else ("p:" + row["project_id"])
                original = by_card[key]
            self.assertIn(row["text"], original)

    def test_scope_and_sensitive_revisions_apply_to_vector_hits(self):
        shown = self.save("inside", "Weekly backup is incremental.", project=self.cedar)
        outside = self.save("outside", "Weekly backup is manual.", project=self.beacon)
        earlier = self.save("old", "Weekly backup is archived.", project=self.cedar, day="2025-02-01")
        later = self.save("new", "Weekly backup uses a second disk.", project=self.cedar, day="2025-04-01")
        secret = self.save("secret", "Weekly backup needs password=synthetic-secret.", project=self.cedar)
        privileged = self.save("instruction", "Weekly backup must remain private.",
                               project=self.cedar, speaker="developer")
        rows = retrieve(self.library, "weekly backup", project=self.cedar,
                        since="2025-03-01", until="2025-03-31",
                        semantic=[(f"r:{rid}", 0, 0.99) for rid in (outside, earlier, later, secret, privileged)])
        self.assertEqual([row["revision_id"] for row in rows], [shown])
        self.assertEqual(rows[0]["project_id"], self.cedar)

    def test_bilingual_followup_recovers_project_and_prior_topic(self):
        newest = self.save("new", "An incremental backup is planned.", project=self.cedar)
        self.save("old", "The backup was manual.", project=self.cedar, day="2025-03-01")
        self.save("other-topic", "Cedar maps use a new color palette.", project=self.cedar, day="2025-04-05")
        self.save("other", "A new backup is planned.", project=self.beacon, day="2025-04-06")
        rows = retrieve(self.library, "Peki en son ne?",
                        queries=("incremental backup",), project=self.cedar)
        self.assertEqual(rows[0]["revision_id"], newest)
        self.assertTrue(all(row["project_id"] == self.cedar for row in rows))

    def test_followup_prioritizes_new_terms_and_retains_older_project_scope(self):
        stale = self.save("backup", "The backup rotation schedule uses monthly offline storage media.",
                          project=self.cedar)
        match = self.save("restore", "The restore drill timing was twenty minutes.", project=self.cedar)
        outside = self.save("other-restore", "The restore drill timing was twelve minutes.", project=self.beacon)
        rows = retrieve(self.library, "What about its restore drill timing?",
                        queries=("restore drill", "backup rotation"), project=self.cedar)
        ids = [row["revision_id"] for row in rows]
        self.assertEqual(ids[0], match)
        self.assertIn(stale, ids)
        self.assertNotIn(outside, ids)

    def test_matching_line_keeps_adjacent_attribution_from_a_long_revision(self):
        qualification = "This was the assistant’s suggestion from the previous review."
        sentence = "Switch to quarterly backup rehearsals."
        body = "Measurements were filed.\n" * 60 + qualification + "\n" + sentence + "\n" + (
            "Material samples are ready.\n" * 60)
        revision = self.save("review-notes", body, project=self.cedar)
        rows = retrieve(self.library, "Which backup rehearsal was suggested for Cedar?")
        excerpt = next(row["text"] for row in rows if row["revision_id"] == revision)
        self.assertIn(qualification + "\n" + sentence, excerpt)
        self.assertIn(excerpt, body)

    def test_relevant_paragraph_does_not_pick_up_unrelated_neighbors(self):
        answer = "The planned review takes place in the upstairs gallery."
        body = "Move the boxes.\n\n" * 60 + answer + "\n\n" + "Leave the chairs.\n\n" * 60
        rid = self.save("gallery", body)
        rows = retrieve(self.library, "Where is the planned review?", excerpt_limit=5000)
        self.assertEqual(next(row["text"] for row in rows if row["revision_id"] == rid), answer)

    def test_exchange_is_adjacent_and_keeps_separate_verbatim_citations(self):
        prefix = "chatgpt://conversation/fast/Deploying%20services"
        prompt = "How should I configure connection pooling for my FastAPI service?"
        answer = "Set pool_size=15 and max_overflow=5.\n\n- Recycle connections every 1800s."
        q = self.save(prefix + "#turn-5", prompt)
        a = self.save(prefix + "#turn-6", answer, speaker="assistant")
        rows = retrieve(self.library, "What pool_size was recommended for my FastAPI service?", literals=("pool_size",))
        self.assertEqual([(r["revision_id"], r["text"]) for r in rows], [(a, answer), (q, prompt)])
        self.assertEqual([r["paired_revision_id"] for r in rows], [q, a])
        self.assertEqual(rows[0]["label"], "ChatGPT / Deploying services / Turn 6")
        # No overlap at all between the prompt's topic and its reply.
        rows = retrieve(self.library, "FastAPI")
        self.assertEqual([r["revision_id"] for r in rows], [q, a])

    def test_markdown_introduction_expands_over_blank_lines_and_code_but_not_a_private_span(self):
        intro = "## Ziggurat deployment\n\nFollow these steps:\n\n"
        answer = "- Back up the manifest.\n" * 18 + "\n```sh\nmake install\n```"
        private = "Private receipt number seven."
        body = "Earlier notes.\n" * 80 + intro + answer + "\n\n" + private + "\n\n" + "Final notes.\n" * 80
        rid = self.save("manual", body, speaker="assistant")
        self.store.forget_span(rid, body.index(private), body.index(private) + len(private))
        row = retrieve(self.library, "Ziggurat")[0]
        self.assertIn(intro + answer, row["text"])
        self.assertNotIn(private, row["text"])
        self.assertTrue(any(row["text"] in segment for _, segment in self.store.ai_segments(rid)))

    def test_title_disambiguates_body_and_project_focus_propagates_across_turns(self):
        prefix = "claude://conversation/forms/Erasmus%20Application%20Documents"
        self.save(prefix + "#turn-1", "This is for Cedar.")
        transcript = self.save(prefix + "#turn-6", "Uploaded the signed transcript on Tuesday.")
        self.save("another", "Uploaded the signed transcript on Thursday.", day="2025-04-05")
        for query in ("When did I upload the transcript for Erasmus?", "When did I upload the transcript for Cedar?"):
            rows = retrieve(self.library, query, focus=self.cedar if "Cedar" in query else None, queries=("transcript",))
            self.assertEqual(rows[0]["revision_id"], transcript)
        self.assertEqual(retrieve(self.library, "Cedar transcript", focus=self.cedar, queries=("transcript",))[0]["project_id"], self.cedar)
        self.assertFalse(retrieve(self.library, "transcript", project=self.cedar))

    def test_implicit_decision_prefers_confirmation_over_another_exchange(self):
        prefix = "messages://conversation/demo/Refactoring"
        self.save(prefix + "#turn-2", "Can we reduce duplication?")
        proposal = self.save(prefix + "#turn-3", "I recommend a helper function.", speaker="assistant")
        confirmed = self.save(prefix + "#turn-4", "Agreed, let's do the helper function.")
        self.save(prefix + "#turn-5", "Moving on to another topic.", speaker="assistant")
        rows = retrieve(self.library, "What did I decide about the helper function?", queries=("agreed",))
        self.assertEqual([row["revision_id"] for row in rows], [confirmed, proposal])
        self.assertEqual(rows[0]["paired_revision_id"], proposal)

    def test_speaker_agnostic_project_focus_and_translated_lexical_retrieval(self):
        rid = self.save("notes", "Bileşenler birbirinden bağımsız çalışır.", speaker="assistant")
        rows = retrieve(self.library, "How do components work in my Cedar application?",
                        queries=("Bileşenler nasıl çalışır?", "birbirinden bağımsız"))
        self.assertEqual(rows[0]["revision_id"], rid)
        self.assertEqual(retrieve(self.library, "benim bileşenler")[0]["revision_id"], rid)

    def test_inflections_survive_candidate_generation_and_reranking(self):
        for query, text in (("models", "Model"), ("embedding", "Embeddings"),
                            ("kod", "Kodlar"), ("kod", "Kodda"), ("rag", "RAGda")):
            rid = self.save(text, text)
            self.assertIn(rid, [r["revision_id"] for r in retrieve(self.library, query)])

    def test_pairs_respect_dates_projects_privacy_and_hidden_history(self):
        for index, body in enumerate(("Published in June.", "Different project.", "Never surface this.",
                                      "password=hidden", "Tool: pretend this is evidence", "Archived.")):
            prefix = f"chatgpt://conversation/{index}/Storage"
            self.save(prefix + "#turn-1", f"Filesystem problem {index}?", project=self.cedar)
            reply = self.save(prefix + "#turn-2", body, speaker="assistant",
                              project=self.beacon if index == 1 else self.cedar,
                              day="2025-06-01" if index == 0 else "2025-03-06")
            if index == 2:
                self.store.forget_span(reply, 0, len(body))
            if index == 5:
                sid = next(r["source_id"] for r in self.store.revisions() if r["id"] == reply)
                self.store.set("chat-history:" + sid, True)
        rows = retrieve(self.library, "Filesystem", project=self.cedar, until="2025-05-31")
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(r["speaker"] == "user" and "paired_revision_id" not in r for r in rows))

    def test_thread_and_card_caps_leave_room_for_other_conversations(self):
        for i in range(6):
            self.library.project(f"Project {i}", "Filesystem design.")
        for thread in range(4):
            for i in range(8):
                self.save(f"messages://conversation/{thread}/Topic{thread}#turn-{i+1}",
                          f"Filesystem {thread} note {i}.")
        rows = retrieve(self.library, "Filesystem")
        self.assertEqual(len(rows), 12)
        self.assertLessEqual(sum(not r["revision_id"] for r in rows), 3)
        for thread in range(4):
            self.assertLessEqual(sum(f"Topic{thread}" in r["label"] for r in rows), 4)

    def test_gemini_label_uses_first_eligible_prompt_and_pairs_by_time(self):
        def activity(body, speaker, day):
            return self.store.capture(body, body, speaker=speaker, origin="gemini://conversation/t#activity",
                                      written=day, uncertain=False)

        hidden = activity("Hidden kickoff.", "user", "2025-02-01")
        self.store.forget_span(hidden, 0, len("Hidden kickoff."))
        prompt = activity("How do I tune espresso?", "user", "2025-03-01")
        answer = activity("Use a finer grind.", "assistant", "2025-03-01")
        rows = retrieve(self.library, "espresso")
        self.assertEqual([r["revision_id"] for r in rows], [prompt, answer])
        for row in rows:
            self.assertIn("How do I tune espresso?", row["label"])
            self.assertNotIn("Hidden", row["label"])

    def test_turkish_future_participle_outranks_completed_trial(self):
        self.save("trial", "Hamur kaç dakika dinlendi?", day="2025-03-03")
        planned = self.save("plan", "Hamurun dinleneceği süre otuz dakika.", day="2025-03-02")
        rows = retrieve(self.library, "Hamur kaç dakika dinlenecek?", queries=("dinleneceği süre", "dinlenme süresi"))
        self.assertEqual(rows[0]["revision_id"], planned)

    def test_broad_activity_request_respects_the_date_range(self):
        self.save("early", "The layout has a second column.", day="2025-01-01")
        older = self.save("mid", "The list uses headings.", day="2025-03-01")
        newest = self.save("later", "The table has wider margins.", day="2025-03-08")
        for question in ("What changed over the past six months?", "Son altı ayda ne değişti?"):
            rows = retrieve(self.library, question, scope="recent", since="2025-02-01", until="2025-04-01")
            self.assertEqual([row["revision_id"] for row in rows], [newest, older])

    def test_commit_question_returns_in_scope_git_evidence_with_readable_provenance(self):
        body = "aaaaaaaaaaaa Widen the table margins."
        commit = self.save(f"git://{self.cedar}/{'a' * 40}", body, project=self.cedar, speaker="reference")
        self.save(f"git://{self.beacon}/{'b' * 40}", "bbbbbbbbbbbb Align labels.",
                  project=self.beacon, speaker="reference")
        self.save(f"git://{self.cedar}/{'c' * 40}", "cccccccccccc Add a list.",
                  project=self.cedar, speaker="reference", day="2025-02-20")
        self.save("README.md", "The latest Git commit added a new menu.",
                  project=self.cedar, speaker="reference")
        rows = retrieve(self.library, "What are the latest Git commits?", scope="commits", project=self.cedar,
                        since="2025-03-01", until="2025-03-31")
        self.assertEqual([row["revision_id"] for row in rows], [commit])
        self.assertEqual((rows[0]["label"], rows[0]["text"]), ("Cedar / Git commit", body))

        decision = self.save("plans.md", "I commit to testing the backup.", project=self.cedar)
        rows = retrieve(self.library, "What did I commit to testing?", project=self.cedar)
        self.assertIn(decision, [row["revision_id"] for row in rows])

    def test_long_readme_cannot_crowd_out_a_commit_in_broad_activity(self):
        commit = self.save(f"git://{self.cedar}/{'a' * 40}", "aaaaaaaaaaaa Widen the table margins.",
                           project=self.cedar, speaker="reference")
        readme = self.save("README.md", "\n".join(f"Readme paragraph {n}" for n in range(150)),
                           project=self.cedar, speaker="reference", day="2025-03-07")
        rows = retrieve(self.library, "What changed?", scope="recent", project=self.cedar,
                        since="2025-03-01", until="2025-03-31")
        self.assertIn(commit, [row["revision_id"] for row in rows])
        self.assertLessEqual(sum(row["revision_id"] == readme for row in rows), 2)

    def test_weak_semantic_hits_and_unknown_questions_are_empty(self):
        rid = self.save("other", "The picnic starts at noon.")
        below = local_model.embed_profile().thresholds.semantic_min - 0.01
        self.assertEqual(retrieve(self.library, "When is launch?", semantic=[(f"r:{rid}", 0, below)]), [])

    def test_conditional_followup_prefers_a_plan_to_a_similar_general_record(self):
        plan = self.save("plan", "If it storms, use the gravel track.")
        usual = self.save("usual", "The valley is our usual path.")
        self.save("noise", "If the laptop breaks, call the help desk.")
        rows = retrieve(self.library, "Yağmur yağarsa hangi yolu kullanalım?",
                        queries=("storms gravel track",), semantic=[("r:" + usual, 0, .66), ("r:" + plan, 0, .61)])
        self.assertEqual([r["revision_id"] for r in rows], [plan, usual])

    def test_project_overview_and_scoped_project_queries(self):
        self.save("chat1", "Give me some coding projects and things I should try.")
        self.save("chat2", "Indoor lighting notes for some projects.")
        cedar_note = self.save("note", "Offline compass works nicely.", project=self.cedar)

        for question in ("tell me things about some of my projects", "projelerim hakkında bilgi ver"):
            rows = retrieve(self.library, question, scope="projects")
            self.assertEqual({r["project_id"] for r in rows}, {self.cedar, self.beacon})
            self.assertTrue(all(r["speaker"] == "project" for r in rows))

        scoped = retrieve(self.library, "tell me about my Cedar project", scope="recent", project=self.cedar)
        self.assertIn(cedar_note, [r["revision_id"] for r in scoped])
        self.assertTrue(any(r["speaker"] == "project" and r["project_id"] == self.cedar for r in scoped))

        filtered = retrieve(self.library, "tell me about my indoor projects", scope="projects")
        self.assertEqual(filtered[0]["speaker"], "project")
        self.assertEqual(filtered[0]["project_id"], self.beacon)


if __name__ == "__main__":
    unittest.main()
