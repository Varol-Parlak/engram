"""Project and review state is a projection of recorded actions, never a model rerun."""
from collections import Counter
import json

from . import policy
from .interpret import _passages, propose
from .model_settings import DEFAULT
from .search import fold
from .store import digest, now, uid

KINDS = {"idea", "task", "decision", "note"}
STATES = {"suggested", "open", "decided", "done", "postponed", "mentioned"}
FIELDS = {"title", "project_id", "kind", "state"}
GROUPS = ("projects", "items", "proposals", "processed", "rejected")


class Library:
    def __init__(self, store):
        self.store = store
        self.rebuild()

    def rebuild(self):
        self.events = []
        self.disabled = set()
        for group in GROUPS:
            setattr(self, group, {})
        for row in self.store.db.execute("SELECT * FROM events ORDER BY seq"):
            event = dict(row, data=json.loads(row["data"]))
            self.events.append(event)
            self.disabled.update(event["data"].get("undo", []))
        for event in self.events:
            if event["seq"] not in self.disabled:
                self._apply(event["data"])

    def _apply(self, data):
        for group in GROUPS:
            objects = getattr(self, group)
            for key, value in data.get(group, {}).items():
                if value is None:
                    objects.pop(key, None)
                else:
                    objects[key] = value

    def _record(self, action, actor="user", **data):
        stamp = now()
        with self.store.db as db:
            cursor = db.execute("INSERT INTO events(at,actor,action,data) VALUES(?,?,?,?)",
                                (stamp, actor, action, json.dumps(data, ensure_ascii=False)))
        if action == "Undo":
            self.rebuild()
        else:
            self.events.append(dict(seq=cursor.lastrowid, at=stamp, actor=actor, action=action, data=data))
            self._apply(data)

    def _validate(self, item):
        if not item["title"].strip() or item["kind"] not in KINDS or item["state"] not in STATES:
            raise ValueError("Check the title, type and state.")
        if item["project_id"] is not None and item["project_id"] not in self.projects:
            raise ValueError("Unknown project.")

    def _evidence(self, rid, quote):
        row = self.store.db.execute("SELECT body,written FROM revisions WHERE id=?", (rid,)).fetchone()
        if not row or not quote or quote not in row["body"]:
            raise ValueError("The evidence must be an exact passage from a saved revision.")
        return dict(revision_id=rid, quote=quote, written=row["written"])

    def project(self, name, description="", aliases=(), status="active", project_id=None):
        if not name.strip() or (project_id and project_id not in self.projects):
            raise ValueError("Enter a project name.")
        if any(fold(p["name"]) == fold(name.strip()) and p["id"] != project_id for p in self.projects.values()):
            raise ValueError("A project with this name already exists.")
        key = project_id or uid()
        project = dict(id=key, name=name.strip(), description=description, status=status,
                       aliases=[a.strip() for a in aliases if a.strip()])
        self._record("Edit project" if project_id else "New project", projects={key: project})
        return key

    def manual(self, title, kind, state, project_id, *, item_id=None, revision_id=None, quote=None, tags=None):
        if item_id and item_id not in self.items:
            raise ValueError("Missing item.")
        old = self.items.get(item_id, {})
        evidence = list(old.get("evidence", []))
        if revision_id or quote:
            proof = self._evidence(revision_id, quote)
            if proof not in evidence:
                evidence.append(proof)
        key = item_id or uid()
        item = dict(old, id=key, title=title.strip(), kind=kind, state=state, project_id=project_id,
                    evidence=evidence, tags=old.get("tags", []) if tags is None else list(tags),
                    keys=old.get("keys", [fold(title.strip())]), corrected=True,
                    locked=sorted(FIELDS), origins=old.get("origins", [project_id]))
        self._validate(item)
        self._record("Edit item" if item_id else "New item", items={key: item})
        return key

    def _target(self, p):
        name = fold(p["title"])
        matches = [i for i in self.items.values()
                   if (name == fold(i["title"]) or name in i["keys"])
                   and (p["project_id"] is None or i["project_id"] == p["project_id"]
                        or p["project_id"] in i.get("origins", []))]
        return matches[0] if len(matches) == 1 else None

    def _queue(self, rid, suggestions, actor):
        added = {}
        for raw in suggestions:
            self._validate(raw)
            proof = self._evidence(rid, raw["quote"])
            token = digest(raw["quote"].strip())
            key = digest(rid + token)
            if token in self.rejected or key in self.proposals or key in added:
                continue
            target = self._target(raw)
            if any(proof in item["evidence"] for item in self.items.values()):
                continue
            added[key] = dict(raw, **proof, id=key, target_id=target["id"] if target else None, engine=actor)
        self._record("Propose", actor=actor, proposals=added, processed={rid: True})
        return len(added)

    def prompt(self, rid=None, *, skip=()):
        """Select one new user revision. Keep code blocks, quotes and unchanged passages out."""
        rows = self.store.db.execute("SELECT rowid,id,source_id FROM revisions WHERE speaker='user' "
                                     "AND warning=0 AND (? IS NULL OR id=?) ORDER BY rowid", (rid, rid))
        for row in rows:
            if rid is None and (row["id"] in self.processed or row["id"] in skip):
                continue
            body = self.store.db.execute("SELECT body FROM revisions WHERE rowid=?", (row["rowid"],)).fetchone()[0]
            previous = self.store.db.execute(
                "SELECT body FROM revisions WHERE source_id=? AND rowid<? ORDER BY rowid DESC LIMIT 1",
                (row["source_id"], row["rowid"])).fetchone()
            old = Counter(_passages(previous[0])) if previous and rid is None else Counter()
            lines = []
            for line in _passages(body):
                if old[line]:
                    old[line] -= 1
                else:
                    lines.append(line)
            return row["id"], "\n".join(lines)
        return None

    def queue_local(self, rid, suggestions, *, model=DEFAULT.model):
        if not self.store.db.execute(
                "SELECT 1 FROM revisions WHERE id=? AND speaker='user' AND warning=0", (rid,)).fetchone():
            raise ValueError("A saved user passage is required.")
        return self._queue(rid, suggestions, model)

    def process(self, *, repeat=False, limit=None):
        """Process revisions in capture order but apply updates in written order."""
        if not repeat and self.store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == len(self.processed):
            return 0
        rows = self.store.db.execute("SELECT * FROM revisions ORDER BY rowid")
        previous, total = {}, 0
        for r in rows:
            rid = r["id"]
            prior = previous.get(r["source_id"], "")
            previous[r["source_id"]] = r["body"]
            if not repeat and rid in self.processed:
                continue
            if limit is not None and total >= limit:
                break
            suggestions = []
            if r["speaker"] == "user":
                projects = list(self.projects.values())
                old = Counter(_passages(prior)) if prior and not repeat else Counter()
                changed = []
                for passage in _passages(r["body"]):
                    if old[passage]:
                        old[passage] -= 1
                    else:
                        changed.append(passage)
                suggestions = propose("\n".join(changed), projects)
            self._queue(rid, suggestions, "rules-v1")
            total += 1
        return total

    def review_defaults(self, proposal_id):
        p = self.proposals[proposal_id]
        old = self.items.get(p["target_id"]) or self._target(p)
        fields = {k: p[k] for k in FIELDS}
        if old:
            # Preserve corrections and ignore older state transitions by default.
            if any(e["written"] > p["written"] for e in old["evidence"]):
                fields = {k: old[k] for k in FIELDS}
            elif p["project_id"] is None:
                fields["project_id"] = old["project_id"]
            for k in old.get("locked", []):
                fields[k] = old[k]
        return old, fields

    def accept(self, proposal_id, *, automatic=False, **edits):
        if proposal_id not in self.proposals or not edits.keys() <= FIELDS:
            raise ValueError("Invalid proposal or edited fields.")
        p = self.proposals[proposal_id]
        proof = self._evidence(p["revision_id"], p["quote"])
        old, fields = self.review_defaults(proposal_id)
        action = policy.classify(self, p)
        if automatic and (edits or old or not action or not policy.stats(self, action)["enabled"]):
            raise ValueError("This proposal requires review.")
        changed = {k: v for k, v in edits.items() if v != fields[k]}
        fields.update(edits)
        self._validate(fields)
        old = old or {}
        key = old.get("id") or uid()
        evidence = list(old.get("evidence", []))
        if proof not in evidence:
            evidence.append(proof)
        evidence.sort(key=lambda e: e["written"])
        item = dict(fields, id=key, evidence=evidence, tags=old.get("tags", []),
                    locked=sorted(set(old.get("locked", [])) | changed.keys()),
                    origins=list(dict.fromkeys([*old.get("origins", []), p["project_id"]])),
                    keys=old.get("keys", [fold(p["title"])]), corrected=bool(changed or old.get("corrected")))
        self._record("Auto add" if automatic else ("Accept edit" if changed else "Accept"),
                     actor="automation" if automatic else "user", items={key: item}, proposals={proposal_id: None})
        if action and not automatic:
            policy.record(self, self.events[-1]["seq"], action, not changed)
        return key

    def dismiss(self, proposal_id):
        p = self.proposals[proposal_id]
        action = policy.classify(self, p)
        token = digest(p["quote"].strip())
        matches = {k: None for k, v in self.proposals.items() if digest(v["quote"].strip()) == token}
        self._record("Dismiss", proposals=matches, rejected={token: p["revision_id"]})
        if action:
            policy.record(self, self.events[-1]["seq"], action, False)

    def merge(self, keep_id, other_id):
        if keep_id == other_id or keep_id not in self.items or other_id not in self.items:
            raise ValueError("Select two different items.")
        a, b = self.items[keep_id], self.items[other_id]
        evidence = a["evidence"] + [e for e in b["evidence"] if e not in a["evidence"]]
        result = dict(a, keys=sorted(set(a["keys"] + b["keys"])), corrected=True,
                      locked=sorted(FIELDS), origins=list(dict.fromkeys(a["origins"] + b["origins"])),
                      evidence=sorted(evidence, key=lambda e: e["written"]),
                      tags=sorted(set(a["tags"] + b["tags"])))
        self._record("Merge", items={keep_id: result, other_id: None})
        return keep_id

    def history(self):
        for_history = []
        for e in reversed(self.events):
            if e["actor"] not in ("user", "automation"):
                continue
            data = e["data"]
            summary = next((obj.get("title", obj.get("name", "")) for g in ("items", "projects")
                            for obj in data.get(g, {}).values() if obj), "")
            if "undo" in data:
                summary = ", ".join(map(str, data["undo"]))
            for_history.append(dict(seq=e["seq"], at=e["at"], action=e["action"], summary=summary,
                                    active=e["seq"] not in self.disabled and "undo" not in data))
        return for_history

    def dependents(self, seq):
        touched, dependent = set(), []
        for e in self.events:
            if e["seq"] < seq or e["seq"] in self.disabled or "undo" in e["data"]:
                continue
            data = e["data"]
            writes = {k for group in ("projects", "items", "proposals") for k in data.get(group, {})}
            reads = {obj.get("project_id") for group in ("items", "proposals")
                     for obj in data.get(group, {}).values() if obj}
            if e["seq"] == seq or (writes | reads) & touched:
                if e["seq"] != seq:
                    dependent.append(e["seq"])
                touched |= writes
        return dependent

    def undo(self, seq, cascade=False):
        if not any(e["seq"] == seq and e["active"] for e in self.history()):
            raise ValueError("This change cannot be undone.")
        later = self.dependents(seq)
        if later and not cascade:
            raise ValueError("Later changes depend on this action.")
        self._record("Undo", undo=[seq, *later])
        for action in policy.ACTIONS:
            policy.stats(self, action)
