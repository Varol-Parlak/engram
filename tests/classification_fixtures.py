"""Historical fixture generation and deterministic model responses for unit tests."""
from collections import Counter

from engram import classifier
from engram.interpret import _passages, propose


def legacy_review(library, *, repeat=False):
    """Populate old-format review fixtures using the baseline benchmark labels."""
    previous = {}
    for rid, source, speaker, warning, body in library.store.db.execute(
            "SELECT id,source_id,speaker,warning,body FROM revisions ORDER BY rowid"):
        old = Counter(_passages(previous.get(source, "")))
        previous[source] = body
        if speaker != "user" or warning or not repeat and rid in library.processed:
            continue
        new = []
        for text in _passages(body):
            if old[text] and not repeat:
                old[text] -= 1
            else:
                new.append(text)
        library.queue_local(rid, propose("\n".join(new), list(library.projects.values())), model="legacy-fixture")


def submit(library, rid, *entries, completion=None, review_only=False):
    """Run fixed structured outputs through the same validator and commit gate."""
    _, context = library.prompt(rid)
    suggestions = []
    for entry in entries:
        quote = entry["quote"]
        window, passage = next((window, passage) for window in context["windows"]
                               for passage in window["passages"] if passage["new"] and quote in passage["text"])
        fields = dict(reported_speaker=None, speaker=passage["speaker"], action="create", project_id=None,
                      kind="idea", state="suggested", target_id=None, assessment=None, strength="direct",
                      uncertainty=None, question=None, scope=None, relations=[])
        fields.update({k: v for k, v in entry.items() if k not in ("quote", "role")})
        fields["evidence"] = [dict(passage=passage["id"], quote=quote, role=entry.get("role", "statement"))]
        proposal = classifier._validate(fields, window)
        if proposal is None:
            raise AssertionError("Test model result must pass the structured validator.")
        suggestions.append(proposal)
    return library.queue_local(rid, suggestions, context=context, completion=completion, review_only=review_only)
