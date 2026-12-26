"""Project, memory and review state projected from the event log."""
from contextlib import nullcontext
from datetime import datetime, timezone
import json

from . import classifier, observations, policy, preferences
from .model_settings import DEFAULT, Settings
from .search import fold
from .store import digest, now, uid


KINDS = set(classifier.KIND_STATES)
STATES = {state for states in classifier.KIND_STATES.values() for state in states}
FIELDS = {"title", "project_id", "kind", "state"}
GROUPS = ("projects", "items", "proposals", "processed", "rejected", "relationships", "operations")
DETAILS = ("assessment", "strength", "speaker", "reported_speaker", "question", "scope")


def item_version(item):
    return digest(json.dumps(item, ensure_ascii=False, sort_keys=True))


def _instant(value):
    stamp = datetime.fromisoformat(value)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


class Library:
    def __init__(self, store):
        self.store = store
        self.rebuild()

    def rebuild(self):
        self.events = []
        self.disabled = set()
        self.reversed = set()
        for group in GROUPS:
            setattr(self, group, {})
        for row in self.store.db.execute("SELECT * FROM events ORDER BY seq"):
            event = dict(row, data=json.loads(row["data"]))
            self.events.append(event)
            self.disabled.update(event["data"].get("undo", []))
        for event in self.events:
            if event["seq"] not in self.disabled:
                self._apply(event["data"])
        if self.store.get("index_chats_only", False):
            # Preserve past review decisions and source events. Park pending imports
            # so a later opt-in can restore them without running the model again.
            self.proposals = {key: p for key, p in self.proposals.items()
                              if not self.store.db.execute("""
                SELECT 1 FROM revisions r WHERE r.id=? AND (origin GLOB 'gemini://*'
                OR origin GLOB 'chatgpt://conversation/*' OR origin GLOB 'claude://conversation/*'
                OR origin GLOB 'messages://conversation/*') AND NOT EXISTS (
                    SELECT 1 FROM ai_jobs WHERE revision_id=r.id AND manual=1)
            """, (p["revision_id"],)).fetchone()}
        if (self.store.ai_available() and (self.store.history_sources()
                or self.store.db.execute("SELECT 1 FROM privacy_spans LIMIT 1").fetchone())):
            self._project_eligible()
        self._refresh_assessments()

    def _refresh_assessments(self):
        for ident, item in self.items.items():
            revision = item.get("assessment_revision_id")
            if (revision and item.get("assessment") == "likely_complete"
                    and not observations.current_reference(self.store, revision)):
                self.items[ident] = dict(item, assessment=None)

    def _project_eligible(self):
        """Recompute current values when evidence has been excluded since an event."""
        raw, visible = {}, {}
        for event in self.events:
            if event["seq"] in self.disabled:
                continue
            data = event["data"]
            for key, item in data.get("items", {}).items():
                previous = raw.get(key, {})
                raw[key] = item or {}
                if item is None:
                    visible.pop(key, None)
                    continue
                evidence = item.get("evidence", [])
                remaining = [e for e in evidence if self.eligible_proof(e)]
                if len(remaining) == len(evidence):
                    if self.safe_item(item):
                        visible[key] = item
                    else:
                        visible.pop(key, None)
                    continue
                effect = data.get("effect", {})
                if effect.get("item_id") == key and any(
                        not self.eligible_proof(e) for e in effect.get("evidence", ())):
                    continue
                prior = visible.get(key)
                if prior is None:
                    # Old snapshots do not identify which proof supplied each field.
                    continue
                delta = {k: v for k, v in item.items() if k != "evidence" and v != previous.get(k)}
                projected = dict(prior, **delta)
                projected["evidence"] = remaining
                if self.safe_item(projected):
                    visible[key] = projected
        self.items = visible
        self.proposals = {
            key: p for key, p in self.proposals.items()
            if all(self.eligible_proof(e) for e in p.get("evidence") or [p])
        }
        self.relationships = {key: r for key, r in self.relationships.items() if self.safe_relation(r)}

    def _apply(self, data):
        if "reversal" in data:
            self.reversed.add(data["reversal"])
        for group in GROUPS:
            objects = getattr(self, group)
            for key, value in data.get(group, {}).items():
                if value is None:
                    objects.pop(key, None)
                else:
                    objects[key] = value

    def _record(self, action, actor="user", *, completion=None, epoch=None, **data):
        stamp = now()
        connection = self.store.db
        transaction = nullcontext(connection) if connection.in_transaction else connection
        with transaction as db:
            if not db.in_transaction:
                db.execute("BEGIN IMMEDIATE")
            if epoch is not None:
                if self.store.ai_epoch() != epoch:
                    raise ValueError("Privacy settings changed. Run the local model again.")
                current = db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
                projected = self.events[-1]["seq"] if self.events else 0
                if current != projected:
                    raise ValueError("The library changed. Refresh it before applying this result.")
            if completion is not None:
                completion(db)
            cursor = db.execute("INSERT INTO events(at,actor,action,data) VALUES(?,?,?,?)",
                                (stamp, actor, action, json.dumps(data, ensure_ascii=False)))
        if "undo" in data:
            self.rebuild()
        else:
            self.events.append(dict(seq=cursor.lastrowid, at=stamp, actor=actor, action=action, data=data))
            self._apply(data)

    def _validate(self, item, *, strict=False):
        if (not isinstance(item["title"], str) or not item["title"].strip()
                or item["kind"] not in KINDS or item["state"] not in STATES
                or strict and item["state"] not in classifier.KIND_STATES[item["kind"]]):
            raise ValueError("Check the title, type and state.")
        if item["project_id"] is not None and item["project_id"] not in self.projects:
            raise ValueError("Unknown project.")

    def _evidence(self, rid, quote, *, start=None, end=None, role="statement"):
        row = self.store.db.execute("SELECT * FROM revisions WHERE id=?", (rid,)).fetchone()
        if not row or not isinstance(quote, str) or not quote.strip():
            raise ValueError("Evidence must be an exact passage from a saved revision.")
        body = row["body"]
        start = body.find(quote) if start is None else start
        end = start + len(quote) if end is None and type(start) is int else end
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(body)
                or body[start:end] != quote or role not in classifier.ROLES):
            raise ValueError("Evidence must be an exact passage from a saved revision.")
        return dict(revision_id=rid, source_id=row["source_id"], quote=quote, written=row["written"],
                    captured=row["captured"], uncertain=bool(row["uncertain"]), speaker=row["speaker"],
                    start=start, end=end, span_id=self.store.evidence_id(rid, start, end), role=role)

    def eligible_proof(self, proof):
        try:
            exact = self._evidence(proof["revision_id"], proof["quote"], start=proof.get("start"),
                                   end=proof.get("end"), role=proof.get("role", "statement"))
        except ValueError:
            return False
        return self.store.ai_span(exact["revision_id"], exact["start"], exact["end"])

    def safe_item(self, item):
        if item.get("prompt_version") == preferences.PROMPT_VERSION and not preferences.supported(self, item):
            return False
        return (all(self.store.ai_text(value, evidence=item.get("evidence", ())) for value in (
                    item["title"], *item.get("tags", ()), item.get("question"), item.get("scope"),
                    item.get("reported_speaker"),
                ) if value)
                and all(self.eligible_proof(proof) for proof in item.get("evidence", ())))

    def safe_relation(self, relation):
        source = self.items.get(relation["source_id"])
        target = self.items.get(relation["target_id"])
        return bool(source and self.safe_item(source)
                    and (relation["type"] == "belongs_to" and relation["target_id"] in self.projects
                         or target and self.safe_item(target))
                    and all(self.eligible_proof(proof) for proof in relation["evidence"]))

    def neighbors(self, item_id):
        return [(r, self.items[other]) for r in self.relationships.values()
                if item_id in (r["source_id"], r["target_id"]) and self.safe_relation(r)
                if (other := r["source_id"] if r["target_id"] == item_id else r["target_id"]) in self.items]

    def current_decisions(self, project_id):
        retired = {r["target_id"] for r in self.relationships.values()
                   if r["type"] == "supersedes" and self.safe_relation(r)}
        return [i for i in self.items.values() if i["kind"] == "decision" and i["state"] == "decided"
                and i["project_id"] == project_id and i["id"] not in retired and self.safe_item(i)]

    def dependent_tasks(self, decision_id):
        return [i for r, i in self.neighbors(decision_id)
                if r["type"] == "implements" and r["target_id"] == decision_id
                and i["kind"] == "task" and i["state"] in ("open", "postponed")]

    def task_review(self, task_id):
        """Return superseded decisions whose implementing task still needs a disposition."""
        if self.items.get(task_id, {}).get("state") not in ("open", "postponed"):
            return []
        decisions = {r["target_id"] for r, _ in self.neighbors(task_id)
                     if r["type"] == "implements" and r["source_id"] == task_id}
        return [self.items[r["target_id"]] for r in self.relationships.values() if r["type"] == "supersedes"
                and r["target_id"] in decisions and self.safe_relation(r)]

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

    def _relationship(self, source, target, kind, project, evidence):
        key = digest(json.dumps([source, target, kind, project]))
        return dict(id=key, source_id=source, target_id=target, type=kind,
                    project_id=project, evidence=list(evidence))

    def _membership(self, item):
        ident, project = item["id"], item["project_id"]
        changes = {k: None for k, r in self.relationships.items()
                   if r["source_id"] == ident and r["type"] == "belongs_to" and r["target_id"] != project}
        if project:
            rel = self._relationship(ident, project, "belongs_to", project, item["evidence"])
            if self.relationships.get(rel["id"]) != rel:
                changes[rel["id"]] = rel
        return changes

    @staticmethod
    def _add_evidence(old, new):
        evidence = list(old)
        seen = {(e["revision_id"], e.get("start"), e["quote"], e.get("role", "statement")) for e in evidence}
        for proof in new:
            ident = proof["revision_id"], proof.get("start"), proof["quote"], proof.get("role", "statement")
            if ident not in seen:
                evidence.append(proof)
                seen.add(ident)
        return sorted(evidence, key=lambda e: e["written"])

    def manual(self, title, kind, state, project_id, *, item_id=None, revision_id=None, quote=None, tags=None):
        if item_id and item_id not in self.items:
            raise ValueError("Missing item.")
        old = self.items.get(item_id, {})
        evidence = list(old.get("evidence", []))
        if revision_id or quote:
            evidence = self._add_evidence(evidence, [self._evidence(revision_id, quote)])
        key = item_id or uid()
        fields = dict(title=title.strip(), kind=kind, state=state, project_id=project_id)
        correction = {k: {"before": old[k], "after": v} for k, v in fields.items() if k in old and old[k] != v}
        item = {**old, **fields}
        item.update(id=key, evidence=evidence, tags=old.get("tags", []) if tags is None else list(tags),
                    keys=list(dict.fromkeys([*old.get("keys", ()), fold(title.strip())])),
                    corrected=True, locked=sorted(set(old.get("locked", ())) | correction.keys()
                                                  | ({"title", "kind", "project_id"} if not old else set())),
                    origins=old.get("origins", [project_id]))
        if state != "open" or kind != "task":
            item.pop("assessment", None)
        self._validate(item)
        self._record("Edit item" if item_id else "New item", items={key: item},
                     relationships=self._membership(item), correction=correction,
                     completion=lambda db: preferences.enroll_review(db, item))
        return key

    def _legacy_target(self, p):
        name = fold(p["title"])
        matches = [i for i in self.items.values() if (name == fold(i["title"]) or name in i["keys"])
                   and (p["project_id"] is None or i["project_id"] == p["project_id"]
                        or p["project_id"] in i.get("origins", []))]
        return matches[0] if len(matches) == 1 else None

    def prompt(self, rid=None, *, skip=(), settings=None, stages=("branch", "projects", "corrections"),
               organize=False):
        if rid is None:
            rid = next((r[0] for r in self.store.db.execute("SELECT id FROM revisions ORDER BY rowid")
                        if r[0] not in self.processed and r[0] not in skip), None)
        if rid is None or not self.store.db.execute("SELECT 1 FROM revisions WHERE id=?", (rid,)).fetchone():
            return None
        epoch = self.store.ai_epoch()
        windows = classifier.windows(self, rid, settings or Settings.from_store(self.store), stages=stages,
                                     organize=organize)
        return rid, dict(revision_id=rid, epoch=epoch, windows=windows, organize=organize)

    def _proposal(self, rid, raw, model, context, review_only):
        self._validate(raw, strict=context is not None)
        if context is None:
            proof = self._evidence(rid, raw["quote"])
            if proof["speaker"] != "user" or not self.eligible_proof(proof):
                raise ValueError("An eligible user passage is required.")
            target = self._legacy_target(raw)
            return dict(raw, **proof, id=classifier.operation_id(raw), engine=model,
                        target_id=target["id"] if target else None, review_only=True)
        window = next((w for w in context["windows"] if w["id"] == raw.get("window_id")), None)
        if not window:
            raise ValueError("The model result has no matching context window.")
        supplied = {item["id"]: item for item in window["items"]}
        if raw["project_id"] is not None and raw["project_id"] not in {p["id"] for p in window["projects"]}:
            raise ValueError("The proposal names a project outside its context.")
        target_id = raw["target_id"]
        reference_progress = raw["speaker"] == "reference" and raw["kind"] == "task"
        requested = {r["target_id"] for r in raw["relations"]} | ({target_id} if target_id else set())
        if requested - supplied.keys():
            raise ValueError("The proposal names a memory outside its context.")
        evidence = []
        for e in raw["evidence"]:
            proof = self._evidence(e["revision_id"], e["quote"], start=e["start"], end=e["end"], role=e["role"])
            if not self.eligible_proof(proof) or not any(
                p["revision_id"] == proof["revision_id"] and p["start"] <= proof["start"]
                and proof["end"] <= p["start"] + len(p["text"]) for p in window["passages"]
            ):
                raise ValueError("The proposal cites unavailable evidence.")
            if proof not in evidence:
                evidence.append(proof)
        primary = next((e for e in evidence if e["revision_id"] == rid and e["quote"] == raw["quote"]
                        and e["speaker"] == raw["speaker"]), None)
        if not primary or not self.store.ai_text(raw["title"], evidence=evidence):
            raise ValueError("The proposal needs current, eligible evidence.")
        passage = next(p for p in window["passages"] if p["revision_id"] == rid
                       and p["start"] <= primary["start"] and primary["end"] <= p["start"] + len(p["text"]))
        if not passage.get("new"):
            raise ValueError("The proposal must cite newly available evidence.")
        if reference_progress:
            target = self.items.get(target_id)
            source = self.store.db.execute("SELECT root FROM sources WHERE id=?", (primary["source_id"],)).fetchone()
            if (target is None or target["state"] != "open" or target["kind"] != "task"
                    or not target["project_id"] or not source or source[0] != "project:" + target["project_id"]
                    or raw["action"] != "update" or raw["assessment"] != "likely_complete"
                    or raw["state"] != "open" or raw["relations"]
                    or not observations.current_reference(self.store, rid)):
                raise ValueError("Project observations can only assess open tasks in their bound project.")
            raw = dict(raw, title=target["title"], project_id=target["project_id"])
        key = classifier.operation_id(dict(raw, quote=passage["text"]))
        fingerprints = {k: supplied[k]["version"] for k in requested}
        stale = any(k not in self.items or item_version(self.items[k]) != v for k, v in fingerprints.items())
        proposal = {**raw, **primary}
        proposal.update(id=key, evidence=evidence, engine=model, versions=fingerprints,
                        prompt_version=context.get("prompt_version", classifier.PROMPT_VERSION),
                        review_only=review_only or bool(raw.get("citation_recovered")), uncertainty=("The proposed target changed. Choose how to apply the evidence."
                                                             if stale else raw.get("uncertainty")))
        adopts = {r["target_id"] for r in raw["relations"] if r["type"] == "adopts"}
        if adopts:
            ancestors = {p["revision_id"] for p in window["passages"] if p["revision_id"] != rid}
            target = self.items.get(next(iter(adopts))) if len(adopts) == 1 else None
            related_proof = next((e for e in target.get("evidence", ()) if e["revision_id"] in ancestors
                                  and self.eligible_proof(e)), None) if target else None
            if (related_proof and primary["speaker"] == "user" and primary["role"] == "adoption"
                    and related_proof not in evidence):
                evidence.append(related_proof)
            elif not related_proof:
                proposal["reason"] = "Confirm which earlier proposal this decision adopts."
        impacts = {i["id"] for relation in raw["relations"] if relation["type"] == "supersedes"
                   for i in self.dependent_tasks(relation["target_id"])}
        if impacts:
            proposal["dependent_items"] = sorted(impacts)
            proposal["reason"] = f"{len(impacts)} open or postponed tasks implement the earlier decision."
        if raw.get("citation_recovered"):
            proposal["reason"] = "Verify the cited passage. The model quote did not match its source."
        if proposal["prompt_version"] == preferences.PROMPT_VERSION and not preferences.supported(self, proposal):
            raise ValueError("This inference lacks current independent reviewed evidence.")
        return proposal

    def queue_local(self, rid, suggestions, *, model=DEFAULT.model, context=None, completion=None,
                    review_only=False):
        if context is not None and (context["revision_id"] != rid
                                    or context["epoch"] != self.store.ai_epoch()):
            raise ValueError("The classification context is out of date.")
        added, invalid = {}, 0
        for raw in suggestions:
            try:
                proposal = self._proposal(rid, raw, model, context, review_only)
            except (KeyError, TypeError, ValueError):
                invalid += 1
                continue
            key = proposal["id"]
            if key not in self.operations and key not in self.proposals and digest(proposal["quote"].strip()) not in self.rejected:
                added.setdefault(key, proposal)
        if invalid and invalid == len(suggestions):
            raise ValueError("No proposed memory had valid evidence and identities.")
        try:
            with self.store.db as db:
                db.execute("BEGIN IMMEDIATE")
                processed = {rid: True} if context is None else {}
                self._record("Propose", actor=model, proposals=added, processed=processed,
                             completion=completion, epoch=context["epoch"] if context is not None else None)
                if added and context is not None and not review_only:
                    policy.run(self, added)
        except Exception:
            self.rebuild()
            raise
        return sum(key in self.proposals for key in added)

    def _older(self, item, proposal):
        previous = item.get("state_written") or max(
            (e["written"] for e in item["evidence"]), key=_instant, default="")
        return bool(previous and _instant(previous) > _instant(proposal["written"]))

    def review_defaults(self, proposal_id):
        p = self.proposals[proposal_id]
        old = self.items.get(p["target_id"])
        if "action" not in p:
            old = old or self._legacy_target(p)
        fields = {k: p[k] for k in FIELDS}
        if old:
            if p.get("action") in ("attach", "link") or self._older(old, p):
                fields = {k: old[k] for k in FIELDS}
            elif p["project_id"] is None and "action" not in p:
                fields["project_id"] = old["project_id"]
            for field in set(old.get("locked", ())) & FIELDS:
                fields[field] = old[field]
        return old, fields

    def link(self, source_id, target_id, relation, *, project_id=None, evidence=()):
        if (relation not in classifier.RELATIONS or source_id not in self.items or source_id == target_id
                or target_id not in (self.projects if relation == "belongs_to" else self.items)):
            raise ValueError("Select a valid relationship and two different endpoints.")
        if any(not self.eligible_proof(proof) for proof in evidence):
            raise ValueError("Relationship evidence is unavailable.")
        link = self._relationship(source_id, target_id, relation, project_id, evidence)
        previous = self.relationships.get(link["id"])
        if previous:
            link["evidence"] = self._add_evidence(previous["evidence"], evidence)
        if previous != link:
            self._record("Link memories", relationships={link["id"]: link},
                         operations={"link:" + link["id"]: "accepted"})
        return link["id"]

    def unlink(self, relationship_id):
        if relationship_id not in self.relationships:
            raise ValueError("This relationship is no longer available.")
        self._record("Reject relationship", relationships={relationship_id: None},
                     operations={"link:" + relationship_id: "rejected"})

    def _links(self, item, p, evidence):
        changes = self._membership(item)
        for request in p.get("relations", ()):
            target = self.items.get(request["target_id"])
            kind = request["type"]
            if not target or not self.safe_item(target) or target["id"] == item["id"]:
                raise ValueError("A related item changed. Review the relationship again.")
            if p.get("versions", {}).get(target["id"]) not in (None, item_version(target)):
                raise ValueError("A related item changed. Run classification again for this evidence.")
            if kind == "supersedes" and (
                target["kind"] != "decision" or item["kind"] != "decision"
                or target["project_id"] != item["project_id"] or self._older(target, p)
                or target not in self.current_decisions(item["project_id"])
                or target.get("scope") and item.get("scope") and fold(target["scope"]) != fold(item["scope"])
            ):
                raise ValueError("The earlier decision has changed or has a different scope.")
            link = self._relationship(item["id"], target["id"], kind, item["project_id"], evidence)
            key = link["id"]
            if self.operations.get("link:" + key) == "rejected":
                continue
            previous = self.relationships.get(key)
            if previous:
                link["evidence"] = self._add_evidence(previous["evidence"], evidence)
            if link != previous:
                changes[key] = link
        return changes

    def accept(self, proposal_id, *, automatic=False, operation=None, target_id=None, **edits):
        if proposal_id not in self.proposals or not edits.keys() <= FIELDS:
            raise ValueError("Invalid proposal or edited fields.")
        epoch = self.store.ai_epoch()
        p = self.proposals[proposal_id]
        proof = p.get("evidence") or [self._evidence(p["revision_id"], p["quote"])]
        if not all(self.eligible_proof(e) for e in proof):
            raise ValueError("This evidence is no longer available for filing.")
        if p.get("prompt_version") == preferences.PROMPT_VERSION and not preferences.supported(self, p):
            raise ValueError("The supporting reviewed memories changed. Evaluate the preference again.")
        old, fields = self.review_defaults(proposal_id)
        action = policy.classify(self, p, for_review=True)
        if automatic:
            if edits or operation or target_id:
                raise ValueError("Automatic filing cannot override a proposal.")
            if policy.organizing(self):
                plan = policy.filing_plan(self, p)
                if not plan:
                    raise ValueError("This proposal requires review.")
                operation, target_id, project = plan
                if (target_id and p.get("target_id")
                        and p["versions"].get(target_id) != item_version(self.items[target_id])):
                    raise ValueError("The target changed. Review this evidence.")
                p = dict(p, project_id=project)
            elif not action or not policy.stats(self, action)["enabled"] or not policy.classify(self, p):
                raise ValueError("This proposal requires review.")
        requested = p.get("action") or ("update" if old else "create")
        operation = operation or requested
        if operation not in ("create", "update", "attach", "link"):
            raise ValueError("Choose how to apply this proposal.")
        reference_assessment = (p.get("speaker") == "reference" and p.get("assessment") == "likely_complete"
                                and operation == "update")
        if reference_assessment and not observations.current_reference(self.store, p["revision_id"]):
            raise ValueError("This project observation is historical. Attach it as evidence instead.")
        if target_id is not None:
            old = self.items.get(target_id)
            if not old or operation == "create":
                raise ValueError("Select a current target item.")
            fields = {k: old[k] if k in old.get("locked", ()) else p[k] for k in FIELDS}
        if operation == "create":
            old, fields = None, {k: p[k] for k in FIELDS}
        elif not old or not self.safe_item(old):
            raise ValueError("The target is unavailable. Choose a current target or create separately.")
        elif (target_id is None and operation != "attach"
              and p.get("versions", {}).get(old["id"]) not in (None, item_version(old))):
            raise ValueError("The target changed. Confirm the current target or attach evidence.")
        if (operation == "update" and p.get("action") and self._older(old, p)
                and any(p[k] != old[k] for k in FIELDS)):
            raise ValueError("This evidence predates the current state. Attach it to the item history.")
        if automatic and old and p.get("uncertain") and operation == "update":
            raise ValueError("Confirm the evidence date before updating this item.")
        if operation in ("attach", "link"):
            fields, edits = {k: old[k] for k in FIELDS}, {}
        changed = {k: v for k, v in edits.items() if v != fields[k]}
        fields.update(edits)
        self._validate(fields, strict="action" in p and operation not in ("attach", "link"))
        old = old or {}
        if operation == "update" and fields["kind"] != old["kind"] and "kind" not in changed and p.get("action"):
            raise ValueError("Confirm a type change explicitly.")
        if (operation in ("update", "create") and fields["kind"] == "task" and fields["state"] == "done"
                and p.get("action") and not any(e["role"] == "verification" and e["speaker"] == "user"
                                               for e in proof) and edits.get("state") != "done"):
            raise ValueError("Completion needs verification or an explicit manual state edit.")
        key = old.get("id") or (digest("item:" + proposal_id) if p.get("action") else uid())
        evidence = self._add_evidence(old.get("evidence", []), proof)
        item = {**old, **fields}
        item.update(id=key, evidence=evidence, tags=old.get("tags", []),
                    locked=sorted(set(old.get("locked", [])) | changed.keys()),
                    origins=list(dict.fromkeys([*old.get("origins", []), p["project_id"]])),
                    keys=old.get("keys", [fold(p["title"])]), corrected=bool(changed or old.get("corrected")))
        if operation not in ("attach", "link"):
            if not old or old["state"] != item["state"]:
                item["state_written"] = p["written"]
            for field in DETAILS:
                if old and field in ("speaker", "reported_speaker") and old.get(field):
                    continue
                if p.get(field) is not None or field == "assessment" and field in item:
                    item[field] = p.get(field)
            if item.get("assessment") and (item["kind"] != "task" or item["state"] != "open"):
                item["assessment"] = None
            if reference_assessment:
                item["assessment_revision_id"] = p["revision_id"]
            elif "assessment_revision_id" in item:
                item["assessment_revision_id"] = None
            item["model"] = p["engine"]
            if p.get("prompt_version"):
                item["prompt_version"] = p["prompt_version"]
            if p.get("preference_sources"):
                item["preference_sources"] = p["preference_sources"]
                item["preference_choice"] = p["preference_choice"]
        use_relations = operation != "attach" and not (operation == "create" and requested != "create")
        relationship_changes = self._links(item, p if use_relations else {}, proof)
        if operation == "link" and not any(r and r["type"] != "belongs_to" for r in relationship_changes.values()):
            raise ValueError("This link is already recorded or was rejected.")
        newest = {k: item[k] for k in item if k not in ("evidence", "id") and item[k] != old.get(k)}
        effect = dict(proposal_id=proposal_id, item_id=key, dependent_items=p.get("dependent_items", []), before={k: old[k] for k in newest if k in old},
                      after=newest, evidence=[ev for ev in evidence if ev not in old.get("evidence", ())],
                      created=not old, relationship_ids=list(relationship_changes),
                      previous_relationships={k: self.relationships.get(k) for k in relationship_changes})
        correction = {name: {"before": p[name], "after": value} for name, value in changed.items()}
        review_action = "Accept edit" if changed or operation != requested or target_id else "Accept"
        auto_action = {"create": "Auto add", "update": "Auto update",
                       "attach": "Auto attach", "link": "Auto link"}
        enroll = None if automatic else lambda db: preferences.enroll_review(db, item)
        self._record(auto_action[operation] if automatic else review_action, completion=enroll,
                     actor="automation" if automatic else "user", items={key: item}, epoch=epoch,
                     proposals={proposal_id: None}, relationships=relationship_changes,
                     operations={proposal_id: "accepted"}, effect=effect, correction=correction)
        if action and not automatic:
            policy.record(self, self.events[-1]["seq"], action, review_action == "Accept")
        return key

    def dismiss(self, proposal_id):
        p = self.proposals[proposal_id]
        action = policy.classify(self, p, for_review=True)
        self._record("Dismiss", proposals={proposal_id: None}, operations={proposal_id: "dismissed"})
        if action:
            policy.record(self, self.events[-1]["seq"], action, False)

    def forget(self, proposal_id=None, item_id=None, *, evidence=None):
        item = self.items.get(item_id)
        proposal = self.proposals.get(proposal_id)
        selected = item or proposal
        evidence = evidence if evidence is not None else selected and (selected.get("evidence") or [selected])
        if not evidence:
            raise ValueError("Select source evidence to forget.")
        spans = []
        for e in evidence:
            proof = self._evidence(e["revision_id"], e["quote"], start=e.get("start"), end=e.get("end"))
            spans.append((proof["revision_id"], proof["start"], proof["end"]))
        self.store.forget_spans(spans)
        proposals = {k: None for k, p in self.proposals.items()
                     if not all(self.eligible_proof(e) for e in p.get("evidence") or [p])}
        relationships = {k: None for k, r in self.relationships.items() if item_id in (r["source_id"], r["target_id"])}
        self._record("Forget evidence", items={item_id: None} if item else {},
                     relationships=relationships, proposals=proposals)
        self.rebuild()

    def merge(self, keep_id, other_id):
        if keep_id == other_id or keep_id not in self.items or other_id not in self.items:
            raise ValueError("Select two different items.")
        a, b = self.items[keep_id], self.items[other_id]
        result = dict(a, keys=sorted(set(a["keys"] + b["keys"])), corrected=True,
                      locked=sorted(FIELDS), origins=list(dict.fromkeys(a["origins"] + b["origins"])),
                      evidence=self._add_evidence(a["evidence"], b["evidence"]),
                      tags=sorted(set(a["tags"] + b["tags"])))
        relationships = self._membership(result)
        for relation in self.relationships.values():
            if other_id not in (relation["source_id"], relation["target_id"]):
                continue
            relationships[relation["id"]] = None
            if relation["type"] == "belongs_to":
                continue
            source, target = (keep_id if ident == other_id else ident
                              for ident in (relation["source_id"], relation["target_id"]))
            if source == target:
                continue
            link = self._relationship(source, target, relation["type"], relation["project_id"], relation["evidence"])
            previous = relationships.get(link["id"]) or self.relationships.get(link["id"])
            if previous:
                link["evidence"] = self._add_evidence(previous["evidence"], link["evidence"])
            relationships[link["id"]] = link
        self._record("Merge", items={keep_id: result, other_id: None}, relationships=relationships)
        return keep_id

    def history(self):
        result = []
        for e in reversed(self.events):
            if e["actor"] not in ("user", "automation"):
                continue
            data = e["data"]
            effect = data.get("effect", {})
            summary = next((obj.get("title", obj.get("name", "")) for g in ("items", "projects")
                            for obj in data.get(g, {}).values() if obj), "")
            if "undo" in data:
                summary = ", ".join(map(str, data["undo"]))
            result.append(dict(seq=e["seq"], at=e["at"], actor=e["actor"], action=e["action"], summary=summary,
                               changes=effect.get("after", {}), previous=effect.get("before", {}),
                               evidence=effect.get("evidence", []),
                               active=(e["seq"] not in self.disabled | self.reversed and "undo" not in data
                                       and "reversal" not in data and e["action"] != "Forget evidence")))
        return result

    def undo_preview(self, seq):
        event = next((e for e in self.events if e["seq"] == seq), None)
        effect = event["data"].get("effect") if event and event["actor"] == "automation" else None
        if not effect:
            return dict(seq=seq, dependent=self.dependents(seq), fields=[], evidence=[], relationships=[])
        ident = effect["item_id"]
        item = self.items.get(ident, {})
        related = set(effect["relationship_ids"])
        fields = set(effect["after"])
        dependent, corrected = [], set()
        for change in self.events:
            if change["seq"] <= seq or change["seq"] in self.disabled | self.reversed:
                continue
            data = change["data"]
            later = data.get("effect", {})
            writes = data.get("relationships", {})
            touched = ident in data.get("items", {})
            if touched:
                corrected.update(data.get("correction", ()))
            if (related.intersection(writes)
                    or any(r and ident in (r["source_id"], r["target_id"]) for r in writes.values())
                    or touched and (effect["created"] or data["items"][ident] is None
                                    or fields.intersection(later.get("after", {}))
                                    or (change["action"] != "Edit item" and not later))):
                dependent.append(change["seq"])
        reversible = sorted(k for k in fields - corrected if item.get(k) == effect["after"][k])
        return dict(seq=seq, dependent=dependent, fields=reversible,
                    evidence=effect["evidence"], relationships=sorted(related))

    def dependents(self, seq):
        touched, dependent = set(), []
        for e in self.events:
            if e["seq"] < seq or e["seq"] in self.disabled or "undo" in e["data"]:
                continue
            data = e["data"]
            writes = {k for group in ("projects", "items", "proposals", "relationships") for k in data.get(group, {})}
            reads = {obj.get("project_id") for group in ("items", "proposals")
                     for obj in data.get(group, {}).values() if obj}
            reads.update(ident for r in data.get("relationships", {}).values() if r
                         for ident in (r["source_id"], r["target_id"]))
            if e["seq"] == seq or (writes | reads) & touched:
                if e["seq"] != seq:
                    dependent.append(e["seq"])
                touched |= writes
        return dependent

    def _reverse_automatic(self, seq, effect, preview):
        ident = effect["item_id"]
        item = self.items.get(ident)
        if not item:
            raise ValueError("The item changed. Review the later activity before undoing.")
        reversed_item = None
        if not effect["created"]:
            reversed_item = dict(item, evidence=[e for e in item["evidence"] if e not in effect["evidence"]])
            for field in preview["fields"]:
                if field in effect["before"]:
                    reversed_item[field] = effect["before"][field]
                else:
                    reversed_item.pop(field, None)
        self._record("Undo automatic change", reversal=seq, items={ident: reversed_item},
                     relationships=effect["previous_relationships"],
                     operations={effect["proposal_id"]: "undone"})

    def undo(self, seq, cascade=False):
        if not any(e["seq"] == seq and e["active"] for e in self.history()):
            raise ValueError("This change cannot be undone.")
        event = next(e for e in self.events if e["seq"] == seq)
        if event["actor"] == "automation" and (effect := event["data"].get("effect")):
            preview = self.undo_preview(seq)
            if preview["dependent"]:
                raise ValueError("Later activity depends on this automatic change. Review the affected entries.")
            self._reverse_automatic(seq, effect, preview)
        else:
            later = self.dependents(seq)
            if later and not cascade:
                raise ValueError("Later changes depend on this action.")
            self._record("Undo", undo=[seq, *later])
        for action in policy.ACTIONS:
            policy.stats(self, action)
