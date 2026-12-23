import unittest

from engram.patterns import classify, features


def fact(text, *, key, project="one", kind="idea", state="suggested", item=None):
    return {
        "key": key,
        "label": key,
        "text": text,
        "kind": kind,
        "state": state,
        "project_id": project,
        "written": "2026-01-01",
        "revision_id": key,
        "item_id": item,
    }


class PatternTests(unittest.TestCase):
    def assert_pattern(self, expected, left, right, similarity=0.0):
        result = classify(left, right, similarity)
        if expected is None:
            self.assertIsNone(result)
        else:
            self.assertIsNotNone(result)
            self.assertEqual(result[0], expected)
            self.assertTrue(result[1])

    def test_repeated_idea_across_languages_with_no_vectors(self):
        self.assert_pattern(
            "repeat",
            fact("Live captions for video games could be useful.", key="a"),
            fact("Oyunlarda gerçek zamanlı altyazı güzel olur.", key="b"),
        )
        self.assertTrue(features("Video game captions") & features("Oyun altyazıları"))

    def test_cross_project_connection_with_shared_plain_title(self):
        self.assert_pattern(
            "connection",
            fact("Battery diagnostics", key="a", kind="note", state="mentioned"),
            fact("Battery diagnostics", key="b", project="two", kind="note", state="mentioned"),
        )

    def test_opposite_decisions_in_same_item(self):
        self.assert_pattern(
            "conflict",
            fact("Enable backup notifications.", key="a", kind="decision", state="decided", item="x"),
            fact("Yedekleme bildirimlerini kapat.", key="b", kind="decision", state="decided", item="x"),
        )

    def test_decisions_selecting_different_alternatives_for_the_same_role(self):
        self.assert_pattern(
            "conflict",
            fact("Decision: use SQLite for local storage.", key="a", kind="decision", state="decided"),
            fact("Decision: use DuckDB for local storage.", key="b", kind="decision", state="decided"),
        )

    def test_turkish_negation_and_priority(self):
        self.assert_pattern(
            "conflict",
            fact("Karar: masaüstü bildirimleri ekleyeceğiz.", key="a", kind="decision", state="decided"),
            fact("Karar: masaüstü bildirimleri eklemeyeceğiz.", key="b", kind="decision", state="decided"),
        )
        self.assert_pattern(
            "priority",
            fact("Çevrimdışı arama sonraya kalsın.", key="a", kind="task", state="postponed"),
            fact("Offline search is top priority now.", key="b", kind="task", state="open"),
        )

    def test_suggestions_and_generic_overlap_do_not_imply_a_pattern(self):
        self.assert_pattern(
            None,
            fact("Maybe enable map notifications.", key="a"),
            fact("Maybe disable map notifications.", key="b"),
        )
        self.assert_pattern(
            None,
            fact("Project idea: add a feature for shipping.", key="a"),
            fact("New project idea: add a feature for printing.", key="b"),
        )
        self.assert_pattern(
            None,
            fact("Ocean temperature forecast", key="a"),
            fact("Quarterly expense audit", key="b"),
            similarity=0.98,
        )

    def test_strong_embeddings_can_connect_distinct_terms_across_projects(self):
        left = fact("Vehicle voltage monitoring", key="a", kind="note", state="mentioned")
        right = fact("Automotive battery telemetry", key="b", project="two", kind="note", state="mentioned")
        self.assert_pattern(None, left, right, similarity=0.88)
        self.assert_pattern("connection", left, right, similarity=0.93)
        self.assert_pattern(
            None,
            fact("Project update: review the next task", key="a"),
            fact("Automotive battery telemetry", key="b", project="two"),
            similarity=0.96,
        )

    def test_negation_on_another_clause_does_not_reverse_a_decision(self):
        self.assert_pattern(
            None,
            fact("Decision: Add encrypted backups, but do not change the file format.",
                 key="a", kind="decision", state="decided"),
            fact("Decision: Add encrypted backups.",
                 key="b", kind="decision", state="decided"),
        )

    def test_negated_urgency_is_low_priority(self):
        self.assert_pattern(
            "priority",
            fact("Backup notifications are urgent.", key="a", kind="task", state="open"),
            fact("Yedekleme bildirimleri acil değil.", key="b", kind="task", state="open"),
        )

    def test_repeats_require_two_items_and_completion_is_not_a_priority_change(self):
        self.assert_pattern(
            None,
            fact("Battery diagnostics", key="a", item="x"),
            fact("Battery diagnostics", key="b", item="x"),
        )
        self.assert_pattern(
            None,
            fact("Battery diagnostics", key="a", kind="task", state="open"),
            fact("Battery diagnostics", key="b", kind="task", state="done"),
        )

    def test_embedding_can_support_a_partial_topic_match(self):
        left = fact("Prototype vibrations for headset", key="a")
        right = fact("Headset pressure feedback motor", key="b")
        self.assert_pattern(None, left, right)
        self.assert_pattern("repeat", left, right, similarity=0.90)
