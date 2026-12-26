from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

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
                        history=[("Harita yedekleme", "Invented answer about Beacon")])
        self.assertEqual(rows[0]["revision_id"], newest)
        self.assertTrue(all(row["project_id"] == self.cedar for row in rows))

    def test_followup_prioritizes_new_terms_and_retains_older_project_scope(self):
        stale = self.save("backup", "The backup rotation schedule uses monthly offline storage media.",
                          project=self.cedar)
        match = self.save("restore", "The restore drill timing was twenty minutes.", project=self.cedar)
        outside = self.save("other-restore", "The restore drill timing was twelve minutes.", project=self.beacon)
        history = [("What is the Cedar backup rotation schedule for monthly offline storage media?", "Monthly.")]
        history.extend([
            ("And the latest?", "An incremental backup completed."),
            ("What about that?", "It has been documented."),
            ("Peki sonra?", "Yeni bir plan yapıldı."),
            ("And then?", "There was another update."),
            ("Peki o?", "Bu da belgelendi."),
        ])
        rows = retrieve(self.library, "What about its restore drill timing?", history=history)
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

    def test_turkish_future_participle_outranks_completed_trial(self):
        self.save("trial", "Hamur kaç dakika dinlendi?", day="2025-03-03")
        planned = self.save("plan", "Hamurun dinleneceği süre otuz dakika.", day="2025-03-02")
        rows = retrieve(self.library, "Hamur kaç dakika dinlenecek?")
        self.assertEqual(rows[0]["revision_id"], planned)

    def test_broad_activity_request_respects_the_date_range(self):
        self.save("early", "The layout has a second column.", day="2025-01-01")
        older = self.save("mid", "The list uses headings.", day="2025-03-01")
        newest = self.save("later", "The table has wider margins.", day="2025-03-08")
        for question in ("What changed over the past six months?", "Son altı ayda ne değişti?"):
            rows = retrieve(self.library, question, since="2025-02-01", until="2025-04-01")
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
        rows = retrieve(self.library, "What are the latest Git commits?", project=self.cedar,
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
        rows = retrieve(self.library, "What changed?", project=self.cedar,
                        since="2025-03-01", until="2025-03-31")
        self.assertIn(commit, [row["revision_id"] for row in rows])
        self.assertLessEqual(sum(row["revision_id"] == readme for row in rows), 2)

    def test_weak_semantic_hits_and_unknown_questions_are_empty(self):
        rid = self.save("other", "The picnic starts at noon.")
        self.assertEqual(retrieve(self.library, "When is launch?", semantic=[(f"r:{rid}", 0, 0.45)]), [])

    def test_project_overview_and_scoped_project_queries(self):
        self.save("chat1", "Give me some coding projects and things I should try.")
        self.save("chat2", "Indoor lighting notes for some projects.")
        cedar_note = self.save("note", "Offline compass works nicely.", project=self.cedar)

        for question in ("tell me things about some of my projects", "projelerim hakkında bilgi ver"):
            rows = retrieve(self.library, question)
            self.assertEqual({r["project_id"] for r in rows}, {self.cedar, self.beacon})
            self.assertTrue(all(r["speaker"] == "project" for r in rows))

        scoped = retrieve(self.library, "tell me about my Cedar project")
        self.assertIn(cedar_note, [r["revision_id"] for r in scoped])
        self.assertTrue(any(r["speaker"] == "project" and r["project_id"] == self.cedar for r in scoped))

        filtered = retrieve(self.library, "tell me about my indoor projects")
        self.assertEqual(filtered[0]["speaker"], "project")
        self.assertEqual(filtered[0]["project_id"], self.beacon)


if __name__ == "__main__":
    unittest.main()
