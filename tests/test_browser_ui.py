from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from engram.conversation_catalog import ALL_PROVIDERS, _catalog
from engram.web_server import EngramService
from engram.store import Store


class BrowserDataTests(unittest.TestCase):
    def test_groups_by_provider_and_identity_using_latest_saved_turns(self):
        with closing(Store(":memory:")) as store:
            chat = "chatgpt://conversation/same"
            capture(store, f"{chat}/Old#turn-1", "Old prompt", path="prompt")
            reply = capture(store, f"{chat}/Plan%20%26%20ship#turn-10", "Reply", speaker="assistant")
            prompt = capture(store, f"{chat}/Plan%20%26%20ship#turn-1", "CafÉ prompt", path="prompt")
            capture(store, "claude://conversation/same/Plan#turn-1", "Independent thread")
            capture(store, "gemini://activity/one", "Prompt one")
            capture(store, "gemini://activity/two", "Prompt two")
            capture(store, "gemini://" + "a" * 64, "Legacy prompt")
            capture(store, f"{chat}/Bad#turn-no", "Malformed origin")
            capture(store, f"{chat}/Bad#turn-8", "Unsupported role", speaker="system")
            capture(store, "notes.txt", "Unrelated document")

            groups = _catalog(store)
            self.assertEqual(len(groups), 5)
            group = groups["chatgpt", "same"]
            self.assertEqual(group.title, "Plan & ship")
            self.assertEqual([(num, row["id"]) for num, row in group.turns], [(1, prompt), (10, reply)])
            self.assertTrue(group.matches(ALL_PROVIDERS, ("café", "reply")))
            self.assertFalse(group.matches("Claude", ("café",)))
            self.assertFalse(group.matches(ALL_PROVIDERS, ("old prompt",)))
            self.assertCountEqual([g.title for g in groups.values() if g.activity],
                                  ["Prompt one", "Prompt two", "Legacy prompt"])


class ConversationScreenTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.service = EngramService(Path(directory.name), local_ai=False, background=False)
        self.addCleanup(self.service.close)

    def test_empty_catalog_refreshes_after_external_import(self):
        self.assertFalse(self.service.get_conversations()["conversations"])
        with closing(Store(self.service.db_path)) as importing:
            capture(importing, "gemini://activity/fresh", "A fresh prompt")
        group, = self.service.get_conversations()["conversations"]
        self.assertEqual(group["summary"], "Standalone prompt")
        self.assertEqual(group["turns"][0]["body"], "A fresh prompt")

    def test_filters_transcript_and_opens_exact_selected_turn(self):
        prefix = "chatgpt://conversation/topic/Design"
        body = "Exact wording.\n\nNext line."
        with closing(Store(self.service.db_path)) as store:
            capture(store, f"{prefix}#turn-1", "First prompt")
            reply = capture(store, f"{prefix}#turn-2", body, speaker="assistant")
            capture(store, "claude://conversation/another/Another#turn-1", "Another conversation")
        group, = self.service.get_conversations("NEXT line")["conversations"]
        turn = group["turns"][1]
        self.assertEqual((turn["role"], turn["turn"], turn["id"]), ("Assistant", 2, reply))
        self.assertEqual(self.service.get_evidence(turn["id"])["body"], body)
        self.assertFalse(self.service.get_conversations("NEXT line", "Claude")["conversations"])


def capture(store, origin, body, *, path=None, speaker="user"):
    path = path or origin
    return store.capture(path, body, root=path, origin=origin, speaker=speaker,
                         written="2025-01-02T03:04:05+00:00", uncertain=False)
