import unittest

from engram.interpret import propose


NIMBOS = {
    "id": "nimbos",
    "name": "Nimbos",
    "aliases": ["coding assistant", "Studio"],
    "description": "A coding assistant with a spoken interface.",
}


class InterpretationTests(unittest.TestCase):
    def test_demo_proposes_two_ideas_with_independent_evidence(self):
        first = "Nimbos’a sesli komut eklesem güzel olur."
        second = "Bir de oyunlar için gerçek zamanlı bir altyazı uygulaması yapmak istiyorum."
        self.assertEqual(propose(f"{first} {second}", [NIMBOS]), [
            {"title": "Voice commands", "kind": "idea", "state": "suggested",
             "quote": first, "project_id": "nimbos"},
            {"title": "Game subtitles", "kind": "idea", "state": "suggested",
             "quote": second, "project_id": None},
        ])

    def test_postponement_uses_the_same_title_as_the_suggestion(self):
        quote = "Nimbos'ta sesli komutları sonraya bırakalım."
        proposal, = propose(quote, [NIMBOS])
        self.assertEqual(proposal["title"], "Voice commands")
        self.assertEqual(proposal["state"], "postponed")
        self.assertEqual(proposal["project_id"], "nimbos")
        self.assertEqual(proposal["quote"], quote)

    def test_shared_alias_is_unfiled(self):
        other = {"id": "editor", "name": "Editor", "aliases": ["Studio"], "description": ""}
        proposal, = propose("Maybe add voice commands to STUDIO.", [NIMBOS, other])
        self.assertIsNone(proposal["project_id"])
        self.assertEqual(proposal["state"], "suggested")

    def test_turkish_case_and_ascii_aliases(self):
        project = {"id": "is", "name": "Işık", "aliases": ["İz"], "description": ""}
        for text in ["IŞIK’a sesli komut eklesem güzel olur.", "Iz'e sesli komut eklesem guzel olur."]:
            with self.subTest(text=text):
                proposal, = propose(text, [project])
                self.assertEqual(proposal["project_id"], "is")
                self.assertEqual(proposal["quote"], text)

    def test_project_matching_does_not_cross_a_word_boundary(self):
        proposal, = propose("Maybe add voice commands to Overnimbos.", [NIMBOS])
        self.assertIsNone(proposal["project_id"])

    def test_tentative_and_reported_language_do_not_create_commitments(self):
        text = (
            "Maybe I will add voice commands to Nimbos.\n"
            "I might postpone voice commands for Nimbos.\n"
            "I will probably add voice commands to Nimbos.\n"
            "Could we add voice commands to Nimbos?\n"
            "Assistant: We decided to add voice commands to Nimbos.\n"
            "> I added voice commands to Nimbos.\n"
            "The assistant suggested we add voice commands to Nimbos.\n"
            '"I added voice commands to Nimbos."\n'
            "Did we decide to add voice commands to Nimbos?\n"
            "If I will add voice commands to Nimbos, the input needs work.\n"
            "I will not add voice commands to Nimbos.\n"
            "I haven't added voice commands to Nimbos."
        )
        self.assertEqual([result["state"] for result in propose(text, [NIMBOS])],
                         ["suggested"] * 4)

    def test_distinguishes_mention_task_decision_and_completion(self):
        text = (
            "Nimbos has a new settings screen.\n"
            "TODO: Add keyboard shortcuts to Nimbos.\n"
            "We decided to keep the current Nimbos interface.\n"
            "We added keyboard shortcuts to Nimbos."
        )
        results = propose(text, [NIMBOS])
        self.assertEqual([(result["kind"], result["state"]) for result in results], [
            ("note", "mentioned"), ("task", "open"), ("decision", "decided"), ("task", "done"),
        ])

    def test_directives_accept_project_prefixes_and_keep_literal_evidence(self):
        for quote, project_id in [
            ("For Nimbos, verify the playback speed.", "nimbos"),
            ("Nimbos player — review the progress indicator.", "nimbos"),
            ("Nimbos'ta bildirim sesini kapatmayı dene.", "nimbos"),
            ("Nimbos: oynatma hızını test et.", "nimbos"),
            ("Compare memory usage on both machines.", None),
        ]:
            with self.subTest(quote=quote):
                proposal, = propose(quote, [NIMBOS])
                self.assertEqual((proposal["kind"], proposal["state"]), ("task", "open"))
                self.assertEqual(proposal["quote"], quote)
                self.assertEqual(proposal["project_id"], project_id)

    def test_tentative_directions_and_explicit_policy_choices(self):
        for quote, expected in [
            ("Nimbos: could I hide the search field?", "suggested"),
            ("Arşiv düğmesini alta koysak?", "suggested"),
            ("Nimbos player: decided to keep the search field.", "decided"),
            ("Nimbos: kullanıcı etiketi zorunlu kalacak.", "decided"),
            ("Vazgeçtik, tek bir giriş kullanacağız.", "decided"),
            ("Nimbos: the label overlaps the search field.", "mentioned"),
            ("Nimbos yarın bakımda kalacak.", "mentioned"),
        ]:
            with self.subTest(quote=quote):
                proposal, = propose(quote, [NIMBOS])
                self.assertEqual(proposal["state"], expected)

    def test_ignores_directives_inside_quotes_and_after_reported_speaker(self):
        text = (
            '"Two possible changes. Review the search field in Nimbos."\n'
            "Unrelated excerpt. Assistant: Check the search field in Nimbos.\n"
            "Nimbos: ~~Remove the search field. Update the help.~~\n"
            "If we have time, check the search field in Nimbos.\n"
            "Could the search field in Nimbos be causing this?\n"
            "Eve geçmeden yoğurt al."
        )
        self.assertEqual(propose(text, [NIMBOS]), [])

    def test_ignores_unrelated_material_and_code_examples(self):
        text = (
            "# Grocery list\n- Milk\n- [ ] Eggs\n- [x] Tomatoes\n\n"
            "```md\nWe added voice commands to Nimbos.\n```"
        )
        self.assertEqual(propose(text, [NIMBOS]), [])
