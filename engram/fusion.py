"""Ask-only rank fusion. Resolve every hit through the same scoped original records."""
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache

from . import ask_retrieval as excerpts, contextual, intelligence, local_model, model_settings
from .search import score
from .store import digest
from .threads import adjacent_turns, eligible_turns, thread_key, thread_title
from .vectors import CHUNK_SIZE, VectorIndex


_LEXICAL_LIMIT = 140
_FOCUS_LEXICAL_LIMIT = 60
_FOCUS_THREAD_LIMIT = 80


def normalized(text):
    return " ".join(text.casefold().split())


def window(body, start, size, limit):
    left = max(0, min(start - max(0, limit - size) // 2, len(body) - limit))
    return body[left:left + limit]


class Evidence:
    def __init__(self, library, plan):
        self.library = library
        self.store = library.store
        self.plan = plan
        self.thresholds = local_model.embed_profile().thresholds
        self.cards = {key: (title, pid, body) for key, title, pid, body in intelligence.cards(library)
                      if not plan.project or plan.project == pid}
        self.contexts = {}
        self.matched_contexts = set()
        self.focus_threads = set()
        self.links = defaultdict(list)
        for key in self.cards:
            if key.startswith("i:"):
                for ev in library.items[key[2:]]["evidence"]:
                    self.links[ev["revision_id"]].append((key, ev["quote"]))
        self.row = lru_cache(maxsize=512)(self._row)
        self.segments = lru_cache(maxsize=512)(self.store.ai_segments)
        self._gemini_snippet = lru_cache(maxsize=256)(self._load_gemini_snippet)
        self._project_rids = lru_cache(maxsize=8)(self._load_project_rids)
        self.superseded = {r["target_id"] for r in library.relationships.values()
                           if r["type"] == "supersedes" and library.safe_relation(r)}

    def _load_gemini_snippet(self, key):
        return next((" ".join(t["body"].split())[:80] for t in eligible_turns(self.store, key)
                     if t["speaker"] == "user" and self.row(t["id"]) and self.store.ai_text(t["body"])), "")

    def _load_project_rids(self, pid):
        rids = {row[0] for row in self.store.db.execute(
            "SELECT r.id FROM revisions r JOIN sources s ON s.id=r.source_id WHERE s.root=?",
            ("project:" + pid,),
        )}
        if self.plan.scope != "commits":
            for rid, card_links in self.links.items():
                if any(self.cards[key][1] == pid for key, _ in card_links if key in self.cards):
                    rids.add(rid)
        return frozenset(rids)

    def _scoped_rids(self):
        p = self.plan
        if not p.project and not p.since and not p.until:
            return None
        ids = set(self._project_rids(p.project)) if p.project else None
        if p.since or p.until:
            dated = {row[0] for row in self.store.db.execute(
                "SELECT id FROM revisions WHERE (? = '' OR substr(written, 1, 10) >= ?) "
                "AND (? = '' OR substr(written, 1, 10) <= ?)",
                (p.since, p.since, p.until, p.until),
            )}
            ids = dated if ids is None else ids & dated
        return frozenset(ids)

    def _row(self, rid):
        row = self.store.db.execute("""SELECT r.*,s.root FROM revisions r JOIN sources s
                                       ON s.id=r.source_id WHERE r.id=?""", (rid,)).fetchone()
        p = self.plan
        if (not row or not excerpts._revision_ok(row, p.since, p.until)
                or (p.scope == "commits" and not excerpts._git_reference(row))
                or (p.project and row["root"] != "project:" + p.project and
                    (p.scope == "commits" or rid not in self.links))
                or not self.segments(rid)):
            return None
        return row

    def vectors(self, current):
        path = intelligence.vector_path(self.store)
        if not path.is_file() or not current():
            return []
        validate = intelligence._record_validator(self.library)
        scoped = self._scoped_rids()

        def allowed(key, digest):
            if key.startswith("r:"):
                rid = key[2:]
                if scoped is not None and rid not in scoped:
                    return False
                if not self.row(rid):
                    return False
            elif not self.card_allowed(key):
                return False
            return validate(key, digest)

        queries = []
        for text in self.plan.queries:
            while model_settings.estimate_tokens(text) > 1700:
                text = text[:len(text) * 3 // 4]
            if text.strip() and self.store.ai_text(text) and excerpts._safe(text):
                queries.append(text)
        with closing(VectorIndex(path, readonly=True)) as index:
            self.thresholds = index.thresholds()
            @lru_cache(maxsize=256)
            def contextual_hit(key, proof):
                rid = key[2:]
                row = index.db.execute("SELECT description FROM contexts WHERE target=? AND provenance=?",
                                       (rid, proof)).fetchone()
                if row and (ids := contextual.valid(self.store, rid, proof, row[0], self.row)):
                    self.contexts[rid] = ids
                    return True
                return False

            return index.search_many(queries, allowed=allowed, guard=current, context=contextual_hit)

    def card_allowed(self, key):
        p = self.plan
        return (key in self.cards and not p.since and not p.until and p.scope != "commits"
                and (p.scope != "projects" or key.startswith("p:")))

    def source(self, rid, offset, size, limit, *, lexical="", literal=""):
        row = self.row(rid)
        if not row:
            return
        key = thread_key(row["origin"])
        snippet = self._gemini_snippet(key) if key and key.startswith("gemini::") else ""
        label = excerpts._revision_label(self.library, row, snippet)
        if not excerpts._safe(label) or not self.store.ai_text(label):
            return
        for start, body in self.segments(rid):
            left, right = max(0, offset - start), min(len(body), offset + size - start)
            if left >= right or not body[left:right].strip():
                continue
            passage = body[left:right]
            if literal and literal != passage:
                continue
            if lexical:
                title = thread_title(row["origin"])
                if not score(lexical, passage) and not (title and title in label and score(lexical, title)):
                    continue
                text = excerpts._revision_excerpt(dict(body=body, offset=left), passage, limit, lexical)
            else:
                text = window(body, left, right-left, limit)
            text = text.strip()
            if not text or not excerpts._safe(text):
                continue
            pos = start + body.index(text)
            proof = dict(revision_id=rid, quote=text, start=pos, end=pos+len(text))
            if not self.store.ai_text(text, evidence=[proof]):
                continue
            item = next((k[2:] for k, quote in self.links.get(rid, ()) if quote in text), None)
            pid = self.plan.project or (self.cards["i:"+item][1] if item else None)
            if not pid and row["root"].startswith("project:"):
                pid = row["root"][8:]
            if not pid and key in self.focus_threads:
                pid = self.plan.focus
            if item in self.superseded:
                label += " · Superseded decision"
            source = excerpts._source(label, text, row["speaker"], row["written"], rid, pid, item)
            source.update(thread_key=key, offset=pos, group=row["source_id"],
                          turn_digest=digest(normalized(" ".join(part for _, part in self.segments(rid)))) if key else None)
            if literal:
                source["anchor"] = literal
            elif lexical and passage.strip() in text:
                source["anchor"] = passage.strip()
            elif size == CHUNK_SIZE:
                source["anchor"] = window(text, len(text)//2, 1, 64)
            return source

    def literal(self, literal, limit):
        if not literal or literal not in self.plan.queries[0] or not self.store.ai_text(literal) or not excerpts._safe(literal):
            return
        for rid, in self.store.db.execute("SELECT id FROM revisions WHERE instr(body,?) ORDER BY written DESC", (literal,)):
            if self.row(rid):
                for start, body in self.segments(rid):
                    if literal in body:
                        yield self.source(rid, start + body.index(literal), len(literal), limit, literal=literal)

    def lexical(self, query, limit, *, cap=_LEXICAL_LIMIT, ids=None):
        p = self.plan
        query = query.replace('"', " ").strip()
        if not query or not self.store.ai_text(query) or not excerpts._safe(query):
            return
        if ids is None and p.project:
            ids = self._project_rids(p.project)
        if ids is not None and not ids:
            return
        for hit in self.store.find(query, since=p.since, until=p.until, ids=ids, limit=cap):
            yield self.source(hit["id"], hit["offset"], len(hit["passage"]), limit, lexical=query)

    def catalog(self, keys, limit):
        for key in keys:
            if key not in self.cards:
                continue
            title, pid, body = self.cards[key]
            kind = "project" if key.startswith("p:") else "item"
            item = key[2:] if kind == "item" else None
            if item and self.plan.scope != "projects":
                for ev in self.library.items[item]["evidence"]:
                    row = self.row(ev["revision_id"])
                    if row and ev["quote"] in row["body"]:
                        yield self.source(row["id"], row["body"].index(ev["quote"]), len(ev["quote"]), limit)
            if self.card_allowed(key) and excerpts._safe(body) and self.store.ai_text(body):
                label = kind.title() + " / " + title
                if item:
                    record = self.library.items[item]
                    state = "superseded" if item in self.superseded else record["state"]
                    label += f" · {record['kind']} · {state}"
                yield dict(excerpts._source(label, body[:limit], kind, project_id=pid, item_id=item), group=key)

    def semantic(self, hits, limit):
        for key, offset, similarity in hits:
            if similarity < self.thresholds.semantic_min:
                continue
            if key.startswith("c:"):
                # A small partial index has a top hit even on unrelated questions.
                # Only add a second vote for high-confidence contextual matches.
                if similarity < self.thresholds.context_min:
                    continue
                self.matched_contexts.add(key[2:])
                for rid in reversed(self.contexts.get(key[2:], ())):
                    yield self.source(rid, 0, limit, limit)
            elif key.startswith("r:"):
                yield self.source(key[2:], offset, CHUNK_SIZE, limit)
            else:
                yield from self.catalog([key], limit)

    def ranked(self, vectors, limit):
        scores, best, exact = Counter(), {}, set()

        intervals = defaultdict(list)

        def merge(rows, *, literal=False, weight=1.0):
            seen, copies = set(), set()
            for row in rows:
                if not row:
                    continue
                ident = row["revision_id"] or row["group"]
                if row["revision_id"]:
                    left = row["offset"]
                    right = left + len(row["text"])
                    spans = intervals[ident]
                    match = next((i for i, (a, b) in enumerate(spans) if left < b and a < right), None)
                    if match is None:
                        match = len(spans)
                        spans.append((left, right))
                    ident = (ident, match)
                content = row["speaker"], normalized(row["text"])
                if ident in seen or content in copies:
                    continue
                seen.add(ident)
                copies.add(content)
                if literal:
                    exact.add(ident)
                scores[ident] += weight / (10 + len(seen))
                best.setdefault(ident, row)
                if len(seen) == 120:
                    break

        p = self.plan
        if p.focus and not p.project and p.focus in self.library.projects:
            record = self.library.projects[p.focus]
            for name in (record["name"], *record["aliases"]):
                if not name or not self.store.ai_text(name) or not excerpts._safe(name):
                    continue
                for row in self.lexical(name, limit, cap=_FOCUS_THREAD_LIMIT):
                    if row and row.get("thread_key") and normalized(name) in normalized(row["text"]):
                        self.focus_threads.add(row["thread_key"])
        for literal in p.literals:
            merge(self.literal(literal, limit), literal=True, weight=2.0)
        if p.scope in {"recent", "commits"}:
            recent = (self.source(rid, 0, limit, limit) for rid, in self.store.db.execute(
                "SELECT id FROM revisions ORDER BY written DESC,rowid DESC"))
            merge((r for r in recent if r and (not p.focus or r["project_id"] == p.focus)), weight=1.0)
        card_weight = 1.0 if p.scope == "projects" else 0.6
        for idx, query in enumerate(p.queries):
            if p.scope != "projects" or p.since or p.until:
                results = self.lexical(query, limit, cap=_LEXICAL_LIMIT)
                if p.focus and not p.project:
                    focused_ids = self._project_rids(p.focus)
                    focused_hits = list(self.lexical(query, limit, cap=_FOCUS_LEXICAL_LIMIT,
                                                     ids=focused_ids)) if focused_ids else []
                    general_hits = [r for r in results if r]
                    general_hits.sort(key=lambda r: r["project_id"] != p.focus)
                    results = [*focused_hits, *general_hits]
                merge(results, weight=1.0 if idx == 0 else 0.65)
            matches = sorted(((score(query, body), key) for key, (_, _, body) in self.cards.items()), reverse=True)
            keys = [key for value, key in matches if value]
            related = [other["id"] for key in keys if key.startswith("i:")
                       for _, other in self.library.neighbors(key[2:])]
            merge(self.catalog(keys + ["i:" + item for item in related], limit), weight=card_weight)
        if p.scope == "projects" or ((p.project or p.focus) and p.scope == "recent"):
            merge(self.catalog([k for k in self.cards if k.startswith("p:") and (not p.focus or k == "p:"+p.focus)], limit),
                  weight=1.0)
        for idx, hits in enumerate(vectors):
            merge(self.semantic(hits, limit), weight=1.5 if idx == 0 else 1.1)
        for ident in sorted(best, key=lambda k: (k in exact, scores[k]), reverse=True):
            row = best[ident]
            ids = self.contexts.get(row["revision_id"], ())
            if len(ids) == 2 and row["revision_id"] in self.matched_contexts:
                row["context_revision_id"] = ids[0]
            yield row

    def select(self, ranked, limit, count=12):
        selected, seen, turns_seen = [], set(), {}
        counts = Counter()
        assistant_cap = (count * 6) // 10

        def add(row, *, enforce_cap=True):
            if not row or len(selected) >= count:
                return False
            if enforce_cap and row["speaker"] == "assistant" and counts["assistant"] >= assistant_cap:
                return False
            key = row["speaker"], normalized(row["text"])
            thread = row.get("thread_key")
            rid = row["revision_id"]
            group = row["group"]
            fingerprint = row.get("turn_digest")
            if fingerprint and turns_seen.get(fingerprint, rid) != rid:
                return False
            if (key in seen or counts[group] >= 2 or
                    (thread and counts[thread] >= 4) or
                    (not rid and self.plan.scope != "projects" and counts["cards"] >= 3)):
                return False
            selected.append(row)
            if fingerprint:
                turns_seen[fingerprint] = rid
            seen.add(key)
            counts[group] += 1
            if row["speaker"] == "assistant":
                counts["assistant"] += 1
            if thread:
                counts[thread] += 1
            if not rid:
                counts["cards"] += 1
            return True

        by_id = {s["revision_id"]: s for s in reversed(ranked)}
        primary = {s["revision_id"] for s in ranked[:12]}
        delayed = []
        deferred_assistant = []
        for source in ranked:
            if source["speaker"] == "assistant" and counts["assistant"] >= assistant_cap:
                deferred_assistant.append(source)
                continue
            if not add(source) or not source.get("thread_key") or len(selected) == count:
                continue
            turns = [t for t in adjacent_turns(self.store, source["revision_id"]) if t["paired"] and self.row(t["id"])]
            if turns:
                turn = max(turns, key=lambda t: (t["id"] in by_id, t["direction"] == (-1 if source["speaker"] == "assistant" else 1)))
                pair = by_id.get(turn["id"]) or self.source(turn["id"], 0, limit, limit)
                if turn["id"] not in primary and len(selected) > 1:
                    delayed.append((source, pair))
                elif add(pair, enforce_cap=source["speaker"] != "user"):
                    source["paired_revision_id"] = turn["id"]
                    pair["paired_revision_id"] = source["revision_id"]
        for source, pair in delayed:
            if add(pair, enforce_cap=source["speaker"] != "user"):
                source["paired_revision_id"] = pair["revision_id"]
                pair["paired_revision_id"] = source["revision_id"]
        for source in deferred_assistant:
            if len(selected) >= count:
                break
            add(source, enforce_cap=False)
        return selected
