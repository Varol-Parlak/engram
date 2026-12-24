"""Report aggregate release-trial activity from a local Engram library."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from math import ceil, isfinite
from pathlib import Path
import sqlite3
from statistics import median

from . import policy
from .search import fold
from .store import Store, digest, validate
from .work_queue import OPERATION, POLICY_VERSION, SPEAKERS


_WEEK = timedelta(days=7)


def _timestamp(value):
    stamp = datetime.fromisoformat(value)
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _durations(values):
    ordered = sorted(values)
    return dict(count=len(ordered), median=round(median(ordered), 3) if ordered else None,
                p95=round(ordered[ceil(.95 * len(ordered)) - 1], 3) if ordered else None)


def _category(action, data):
    if any(link and link["type"] == "supersedes" for link in data.get("relationships", {}).values()):
        return "memory_replace_decision"
    effect = data.get("effect", {})
    if action == "Auto update":
        old, changed = effect.get("before", {}).get("state"), effect.get("after", {}).get("state")
        if old == "done" and changed == "open":
            return "memory_reopen"
        if changed == "done":
            return "memory_close"
    return {"Auto add": "memory_create", "Auto update": "memory_update",
            "Auto attach": "memory_attach", "Auto link": "memory_link"}.get(action)


def summarize(store, *, since=None, until=None, sample_size=10, now=None):
    """Measure at most seven days without exposing paths, names, or source text."""
    observed = now or datetime.now(timezone.utc)
    stop = _timestamp(until) if until else observed
    start = _timestamp(since or store.get("trial_started")) if since or store.get("trial_started") else stop - _WEEK
    stop = min(stop, start + _WEEK) if until is None else stop
    if not start < stop <= observed or stop - start > _WEEK:
        raise ValueError("Choose a past trial interval of up to seven days, with the end after the start.")
    if not 0 <= sample_size <= 100:
        raise ValueError("Choose a skipped-source sample size between 0 and 100.")

    captures = {}
    for rid, source, captured, speaker in store.db.execute("SELECT id,source_id,captured,speaker FROM revisions"):
        stamp = _timestamp(captured)
        if start <= stamp < stop:
            captures[rid] = source, stamp, speaker
    inputs = {rid for rid, (_, _, speaker) in captures.items() if speaker in SPEAKERS}
    eligible = {rid for rid in inputs if store.ai_body(rid).strip()}
    jobs = {rid: state for rid, state in store.db.execute(
        "SELECT revision_id,state FROM ai_jobs WHERE operation=? AND policy=?", (OPERATION, POLICY_VERSION),
    ) if rid in inputs}
    pending_age = [(observed - captures[rid][1]).total_seconds() for rid, state in jobs.items()
                   if state in ("pending", "running")]

    events, proposals = [], {}
    for row in store.db.execute("SELECT seq,at,actor,action,data FROM events ORDER BY seq"):
        stamp, data = _timestamp(row["at"]), json.loads(row["data"])
        if stamp >= stop:
            continue
        proposals.update({key: proposal for key, proposal in data.get("proposals", {}).items() if proposal})
        events.append((row["seq"], stamp, row["actor"], row["action"], data))
    window = [entry for entry in events if entry[1] >= start]
    undone = {seq for _, _, _, _, data in window for seq in data.get("undo", ())}
    undone.update(data["reversal"] for _, _, _, _, data in window if "reversal" in data)
    historical_undo = {seq for _, _, _, _, data in events for seq in data.get("undo", ())} | undone

    classified, proposed_inputs = {}, set()
    reviewed, signatures = Counter(), Counter()
    generated = set()
    categories = {action: dict(applied=0, undone=0, reviewed=0, incorrect=0, enabled=False)
                  for action in policy.ACTIONS}
    for seq, stamp, actor, action, data in window:
        for rid, processed in data.get("processed", {}).items():
            if processed and rid in eligible and stamp >= captures[rid][1]:
                classified.setdefault(rid, stamp)
        for key, proposal in data.get("proposals", {}).items():
            if proposal:
                generated.add(key)
                proposed_inputs.add(proposal["revision_id"])
        if actor == "user" and action in ("Accept", "Accept edit", "Dismiss"):
            reviewed[action] += 1
            for key in data.get("proposals", {}):
                proposal = proposals.get(key)
                if proposal and proposal.get("action") in (None, "create", "update"):
                    signature = (proposal.get("action"), proposal.get("kind"), proposal.get("target_id"),
                                 proposal.get("project_id"), fold(proposal["quote"]))
                    signatures[signature] += 1
        if actor == "automation" and (category := _category(action, data)):
            categories[category]["applied"] += 1
            categories[category]["undone"] += int(seq in undone)

    review_sequences = {seq for seq, *_ in window} - historical_undo
    for seq, category, correct in store.db.execute("SELECT seq,action,correct FROM automation_reviews"):
        if category in categories and seq in review_sequences:
            categories[category]["reviewed"] += 1
            categories[category]["incorrect"] += int(not correct)
    for category, enabled in store.db.execute("SELECT action,enabled FROM automation"):
        if category in categories:
            categories[category]["enabled"] = bool(enabled)

    times = [seconds for stamp, seconds in store.get("trial_review_seconds", [])
             if start <= _timestamp(stamp) < stop and type(seconds) in (float, int)
             and isfinite(seconds) and seconds >= 0]
    skipped = {rid for rid in classified if rid not in proposed_inputs and jobs.get(rid) == "complete"}
    sample = sorted(skipped, key=lambda rid: digest(start.isoformat() + rid))[:sample_size]
    total_reviews = sum(reviewed.values())
    return {
        "since": start.isoformat(), "until": stop.isoformat(), "seven_days_observed": stop - start == _WEEK,
        "exposure": {"captures": len(captures), "sources": len({fields[0] for fields in captures.values()}),
                     "classification_inputs": len(inputs), "eligible_inputs": len(eligible),
                     "ai_paused_for_privacy": not store.ai_available(), "classified_inputs": len(classified)},
        "queue": {"current_job_states": dict(sorted(Counter(jobs.values()).items())),
                  "capture_to_classification_seconds": _durations(
                      (stamp - captures[rid][1]).total_seconds() for rid, stamp in classified.items()),
                  "oldest_pending_capture_seconds": round(max(pending_age), 3) if pending_age else None},
        "review": {"proposals_queued": len(generated), "accepted": reviewed["Accept"] + reviewed["Accept edit"],
                   "accepted_with_edits": reviewed["Accept edit"], "rejected": reviewed["Dismiss"],
                   "changes_undone": len(undone), "repeated_review_signatures": sum(n - 1 for n in signatures.values()),
                   "reviews_per_100_captures": round(100 * total_reviews / len(captures), 2) if captures else None,
                   "seconds": _durations(times)},
        "automation": categories,
        "skipped_audit": {"eligible_completed_without_proposals": len(skipped), "revision_ids": sample},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="Path to an existing Engram SQLite library")
    parser.add_argument("--since", help="Trial start as an ISO date or timestamp")
    parser.add_argument("--until", help="Exclusive end as an ISO date or timestamp")
    parser.add_argument("--sample-size", type=int, default=10, help="Maximum skipped revision IDs to audit")
    args = parser.parse_args()
    try:
        with closing(Store.reader(args.database)) as store:
            store.db.execute("BEGIN")
            if validate(store.db) < 3:
                raise ValueError("Open this library in the current Engram version before reporting.")
            result = summarize(store, since=args.since, until=args.until, sample_size=args.sample_size)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Trial report unavailable. {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
