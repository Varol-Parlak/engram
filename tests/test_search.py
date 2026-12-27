import unittest

from engram.search import SearchIndex, fold, idf_weights, rank, score


class SearchTests(unittest.TestCase):
    def test_folds_turkish_case_diacritics_and_decomposed_unicode(self):
        self.assertEqual(fold("İ i I ı I\u0307 ŞÜĞÖÇ"), "i i i i i sugoc")
        self.assertEqual(fold("ALT YAZI"), "alt yazi")

    def test_lexical_search_handles_names_and_turkish_suffixes(self):
        self.assertGreater(score("Nimbos", "Nimbos’a bir fikir ekledim.", semantic=False), 0)
        self.assertGreater(score("oyun", "Oyunlarımızda altyazı var.", semantic=False), 0)
        self.assertGreater(score("altyazı", "Altyazıları güncelledim.", semantic=False), 0)
        self.assertEqual(score("oyun", "Oyuncak aldım.", semantic=False), 0)

    def test_english_and_turkish_inflections_are_symmetric(self):
        pairs = (
            ("model", "models"), ("box", "boxes"), ("policy", "policies"),
            ("embedding", "embeddings"), ("embed", "embeddings"), ("configure", "configured"),
            ("cache", "caching"), ("stop", "stopped"), ("kod", "kodlar"), ("kod", "kodda"),
            ("rag", "ragda"), ("gpu", "gpuda"), ("api", "apide"), ("ev", "evlerimizde"),
            ("yaz", "yazıyor"), ("yaz", "yazmış"), ("yaz", "yazdığım"), ("yaz", "yazacağı"),
        )
        for base, inflected in pairs:
            with self.subTest(base=base, inflected=inflected):
                self.assertEqual(score(base, inflected, semantic=False), 0.6)
                self.assertEqual(score(inflected, base, semantic=False), 0.6)

    def test_idf_emphasizes_rare_entities_without_lowering_single_word_scores(self):
        query = "project model orion"
        frequency = {"project": 99, "model": 95, "orion": 1}
        weights = idf_weights(query.split(), frequency.get, 100)
        self.assertLessEqual(weights["orion"], 4)
        self.assertGreater(score(query, "Orion", idf=weights), score(query, "project model", idf=weights))
        self.assertEqual(idf_weights(["orion"], frequency, 100), {"orion": 1})

    def test_nimbos_demo(self):
        passages = [
            "Akşam marketten süt almam gerekiyor.",
            "Nimbos’a sesli komut eklesem güzel olur. Bir de oyunlar için gerçek zamanlı "
            "bir altyazı uygulaması yapmak istiyorum.",
            "I reviewed the invoices from last month.",
            "Set up the coding assistant in the editor.",
        ]
        query = "voice control for my coding assistant"
        self.assertEqual(rank(query, passages, semantic=False), [3])
        self.assertEqual(rank(query, passages), [1, 3])
        self.assertEqual(rank("altyazi", passages, semantic=False), [1])

    def test_concepts_work_in_both_directions(self):
        self.assertGreater(score("notification", "Bildirimleri kapatmayı dene."), 0)
        self.assertGreater(score("yedekler", "Back up the project files."), 0)
        self.assertGreater(score("son tarih", "Confirm the due date with Julia."), 0)
        self.assertEqual(score("son tarih", "Confirm the due date with Julia.", semantic=False), 0)
        self.assertGreater(score("ismim", "my name is Varol"), 0)
        self.assertEqual(score("benim", "benim notum"), 0)

    def test_rank_prefers_literal_hits_and_preserves_tie_order(self):
        passages = ["Yeni bildirim ayarları", "Notification settings", "One notification", "Trip plans"]
        self.assertEqual(rank("notification", passages), [1, 2, 0])
        self.assertEqual(rank("notification", passages, semantic=False), [1, 2])

    def test_empty_and_irrelevant_queries_return_no_matches(self):
        passages = ["Bir görüşme", "Notes for the meeting"]
        for query in ("", "?!!", "ve bir", "for the", "piano"):
            with self.subTest(query=query):
                self.assertEqual(rank(query, passages), [])
                self.assertEqual(score(query, passages[0]), 0)

    def test_multiword_concepts_require_adjacent_terms(self):
        text = "A voice memo about remote controls."
        self.assertEqual(score("voice control", text), score("voice control", text, semantic=False))

    def test_concepts_survive_inflected_compounds_and_plural_endings(self):
        text = "A command field for all active repositories."
        query = "komut kutusundaki yazı ve kod deposu"
        self.assertGreater(score(query, text), score(query, "Archived repositories"))

    def test_index_uses_the_same_ranking_as_passage_search(self):
        passages = {
            "a": "The office restores files from backups.",
            "d": "Yedekleme arızası bildirimi",
            "b": "An urgent notification.",
            "c": "Send a notification.",
        }
        for semantic in (False, True):
            index = SearchIndex(semantic=semantic)
            for key, text in passages.items():
                index.add(key, text)
            keys = list(passages)
            for query in ("notification", "yedek", "recovery", "?", "BILDIRIMLERI"):
                with self.subTest(semantic=semantic, query=query):
                    expected = rank(query, list(passages.values()), semantic=semantic)
                    self.assertEqual(index.rank(query), [keys[position] for position in expected])

    def test_index_replacement_updates_postings_and_preserves_tie_order(self):
        index = SearchIndex()
        index.add("initial", "A pending notification.")
        index.add("later", "Altyazı düzenle.")
        index.add("initial", "Altyazı ekle.")
        self.assertEqual(index.rank("notification"), [])
        self.assertEqual(index.rank("subtitle"), ["initial", "later"])
        index.add("initial", "")
        self.assertEqual(index.rank("altyazi"), ["later"])


if __name__ == "__main__":
    unittest.main()
