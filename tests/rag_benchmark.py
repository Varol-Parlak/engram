"""Run with `python -m tests.rag_benchmark [--live] [--json]`.

The benchmark imports invented English and Turkish chat threads into a new
temporary library. Offline mode only measures retrieval. Live mode builds a
Nomic sidecar and runs a fixed subset through Ask Engram and local Ollama.
Recall counts expected facts found in the returned excerpts. MRR uses the
rank of the first matching fact per answerable question. Live checks compare expected answer
values, source revisions and exact quotations. JSON includes claim text for
review of language and wording.
"""

import argparse
from contextlib import closing, ExitStack
from dataclasses import dataclass
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from engram import answer_model, contextual, fusion, query_planner, intelligence, local_model, model_settings, questions
from engram.conversations import import_conversations
from engram.library import Library
from engram.search import fold
from engram.store import Store


@dataclass(frozen=True)
class Fact:
    turn: str
    sentence: str
    answers: tuple[str, ...]


@dataclass(frozen=True)
class Case:
    name: str
    language: str
    question: str
    facts: tuple[Fact, ...]
    since: str = ""
    until: str = ""
    history: tuple[tuple[str, str], ...] = ()
    live: bool = False


WICK = Fact("lantern/wick", "For the lantern assembly, the approved wick is braided hemp.",
            ("braided hemp",))
BAKE = Fact("seramik/bake", "Porselen numunenin fırında kalacağı süre yirmi üç dakika.",
            ("23 dakika", "yirmi üç dakika"))
RAIN = Fact("prova/rain", "Açık hava provasına yağmur engel olursa dut serasında buluşacağız.",
            ("dut sera", "dut serası", "dut serasında", "mulberry greenhouse", "mulberry glasshouse",
             "mulberry conservatory"))
WIND = Fact("atolye/wind", "If gusts pick up, move the paper glider workshop to the Orchid Pavilion.",
            ("orchid pavilion", "orkide pavyonu", "orkide pavyonunda", "orkide pavyonuna",
             "orkide köşkü", "orkide köşkünde", "orkide pavilyonu", "orkide pavilyonuna"))
MOSS = Fact("lantern/moss", "The lantern festival route starts at Moss Gate.", ("moss gate",))
BRONZE = Fact("lantern/bronze", "The lantern festival route ends at Bronze Pier.", ("bronze pier",))
APRIL = Fact("seramik/april", "Nisan seramik sergisinin salonu Menekşe Oda.",
             ("menekşe oda", "menekşe odası", "menekşe odasında"))
MAY = Fact("seramik/may", "Mayıs seramik sergisinin salonu Söğüt Galeri.",
           ("söğüt galeri", "söğüt galerisi", "söğüt galerisinde"))
COUNTER = Fact("prova/counter", "Son provada tempo sayacını 84 vuruşa düşürdük.", ("84", "seksen dört"))
ORE = Fact("atolye/ore", "Children run the workshop safely if we weight each display stand with pumice.",
           ("pumice",))
SUGGESTION = Fact("lantern/suggestion", "For the lantern assembly, I suggest a cotton wick as a trial.",
                  ("cotton",))
POOL = Fact("service/pool", "Set pool_size=15 and max_overflow=5.", ("15", "pool_size=15"))
TRANSCRIPT = Fact("erasmus/upload", "Uploaded the signed transcript on Tuesday.", ("Tuesday",))
HELPER = Fact("service/confirm", "Agreed, let's do the helper function.", ("helper function",))
WAL = Fact("service/wal", "Use **SQLite** in\nWAL mode.", ("WAL",))


LOVE = Fact("studio/love", "I love building robots and want to pursue robotics.", ("robot", "robotics"))
PURSUIT = Fact("club/pursuit", "I spend every weekend building robots at the robotics club.", ("robot", "robots", "robotics", "robotik", "robotlar", "robotlarla"))
CODE = Fact("service/fault", "Resolve ERR_QX-741B by flushing the spool.", ("spool",))
SUBJECT = Fact("weaving/start", "Have you tried tablet weaving?", ("weaving",))
PRONOUN = Fact("weaving/reply", "I love it.", ("love", "weaving"))
BLUE = Fact("club/blue", "Turnuvanın renk kodu mavidir.", ("mavidir", "mavi"))
RED = Fact("studio/red", "Turnuvanın renk kodu kırmızıdır.", ("kırmızıdır", "kırmızı"))


LONG_HISTORY = (
    ("What is the lantern festival route?", "The route was discussed in the festival planning chat."),
    ("And where does it start?", "Moss Gate."),
    ("What about the map?", "It needs a legend on each printed page."),
    ("How about that?", "The legend goes at either end of the page."),
    ("And did they agree?", "The map was a proposal."),
    ("What about it now?", "The note didn't say."),
    ("And anything else about it?", "The note didn't say."),
)


CASES = (
    Case("buried-english", "en", "Which wick did I approve for the lantern assembly?", (WICK,), live=True),
    Case("buried-turkish", "tr", "Porselen numune fırında kaç dakika kalacak?", (BAKE,), live=True),
    Case("english-to-turkish", "en", "Where will we meet if wet weather stops the outdoor rehearsal?",
         (RAIN,), live=True),
    Case("turkish-to-english", "tr", "Rüzgâr güçlenirse kâğıt uçurtma etkinliğini nerede yapacağız?",
         (WIND,), live=True),
    Case("route-two-facts", "en", "Where does the lantern festival route start and end?",
         (MOSS, BRONZE), live=True),
    Case("turkish-follow-up", "tr", "Peki Mayıs'ta hangi salon?", (MAY,),
         history=(("Nisan seramik sergisinin salonu hangisiydi?", "Menekşe Oda."),), live=True),
    Case("turkish-date-filter", "tr", "Seramik sergisinin salonu hangisiydi?", (APRIL,),
         since="2025-04-01", until="2025-04-30"),
    Case("long-follow-up", "en", "And where does it end?", (BRONZE,), history=LONG_HISTORY, live=True),
    Case("turkish-recent", "tr", "En son provada tempo sayacı kaç vuruşa ayarlandı?", (COUNTER,)),
    Case("english-paraphrase", "en", "What material keeps the workshop stands from tipping?", (ORE,)),
    Case("assistant-attribution", "en", "Which wick did the assistant suggest for the lantern assembly?",
         (SUGGESTION,)),
    Case("unknown-topic", "en", "Which ultraviolet spectrometer measured the xenolith?", ()),
    Case("unknown-detail", "en", "Which grant funded the paper glider workshop?", (), live=True),
    Case("unknown-detail-turkish", "tr", "Seramik sergisinin bilet fiyatı kaç liraydı?", (), live=True),
    Case("split-prompt-reply", "en", "What pool_size was recommended for my FastAPI service?", (POOL,), live=True),
    Case("title-context", "en", "When did I upload the transcript for Erasmus?", (TRANSCRIPT,), live=True),
    Case("confirmed-suggestion", "en", "What did I decide about a helper function?", (HELPER,), live=True),
    Case("markdown-reply", "en", "Which SQLite journal mode did the assistant recommend?", (WAL,), live=True),
    Case("passion", "en", "What's my passion?", (LOVE, PURSUIT), live=True),
    Case("pursue", "en", "What do I love and want to pursue?", (LOVE, PURSUIT), live=True),
    Case("unseen-turkish", "tr", "Hafta sonlarımı hangi uğraşa ayırıyorum?", (PURSUIT,), live=True),
    Case("identifier", "en", "How do I resolve ERR_QX-741B?", (CODE,), live=True),
    Case("reference", "en", "How do I feel about tablet weaving?", (SUBJECT, PRONOUN), live=True),
    Case("conflict", "tr", "Turnuvanın renk kodu nedir?", (BLUE, RED), live=True),
    Case("ambiguous", "tr", "O ikisinden hangisini sevdim?", (), live=True),
)


THREADS = {
    "studio": ("Studio journal", None),
    "club": ("Weekend plans", None),
    "weaving": ("A new craft", None),
    "service": ("API architecture", None),
    "erasmus": ("Erasmus Application Documents", None),
    "lantern": ("Lantern festival planning", (
        ("folding tables", "drying racks", "protective mats", "display frames"),
        ("repaint the legs", "number the shelves", "wipe down the surface", "fold them for storage"),
        ("the storage room", "the side corridor", "the main entrance"),
    )),
    "seramik": ("Seramik sergisi hazırlığı", (
        ("Karton kutuları", "Tahta kasaları", "Pamuklu örtüleri", "Cam panoları"),
        ("kontrol edelim", "numaralandıralım", "birlikte taşıyalım", "ayrı ayrı hazırlayalım"),
        ("depoda", "arka koridorda", "girişte"),
    )),
    "prova": ("Mahalle tiyatrosu provası", (
        ("Koltukları", "Perdeleri", "Yaka kartlarını", "Sahne panolarını"),
        ("yerleştirelim", "düzenleyelim", "gözden geçirelim", "yenileyelim"),
        ("fuayede", "sahnenin arkasında", "kuliste"),
    )),
    "atolye": ("Paper glider workshop notes", (
        ("scissors", "cardboard sheets", "drawing rulers", "colored pencils"),
        ("count them", "sort by size", "set a batch aside", "use the old ones first"),
        ("the back porch", "the atrium", "the shed"),
    )),
}


def _filler(thread, index):
    _, (objects, actions, places) = THREADS[thread]
    item = objects[index % len(objects)]
    action = actions[index // len(objects) % len(actions)]
    place = places[index // len(actions) % len(places)]
    if thread in {"seramik", "prova"}:
        return f"{item} {place} {action}. Kutuları şimdilik yerinde bırakalım."
    return f"Put the {item} in {place} and {action}. Keep the aisle clear in the meantime."


def _long_turn(fact):
    thread = fact.turn.split("/")[0]
    paragraphs = [_filler(thread, index) for index in range(43)]
    # Retain a short competing paragraph in the same revision. The evidence is
    # past the beginning of the message and the first vector chunk.
    paragraphs.insert(9, "For the lantern assembly, the wick must withstand wind during setup."
                      if thread == "lantern" else "Porselen numune için fırında birkaç deneme planladık.")
    paragraphs.insert(38, fact.sentence)
    return "\n\n".join(paragraphs)


EXTRAS = (
    *((fact.turn, "assistant" if fact == SUBJECT else "user", f"2025-06-{day:02d}", fact.sentence)
      for day, fact in enumerate((LOVE, PURSUIT, CODE, SUBJECT, PRONOUN, BLUE, RED), 1)),
    ("service/other", "user", "2025-06-09", "Resolve ERR_QX-741A by restarting the worker."),
    ("service/question", "user", "2025-05-01", "How should I configure connection pooling for my FastAPI service?"),
    (POOL.turn, "assistant", "2025-05-02", POOL.sentence + "\n\n- Recycle connections every 1800s."),
    ("service/propose", "assistant", "2025-05-03", "I recommend a helper function."),
    (HELPER.turn, "user", "2025-05-04", HELPER.sentence),
    ("service/local", "user", "2025-05-05", "What about journal mode for the local copy?"),
    (WAL.turn, "assistant", "2025-05-06", WAL.sentence),
    ("erasmus/start", "user", "2025-05-01", "Which documents should I collect?"),
    ("erasmus/list", "assistant", "2025-05-02", "Get a transcript and language certificate."),
    ("erasmus/check", "user", "2025-05-03", "Can I use a scan?"),
    ("erasmus/scan", "assistant", "2025-05-04", "Check whether a signature is required."),
    ("erasmus/next", "assistant", "2025-05-05", "Did the portal accept it?"),
    (TRANSCRIPT.turn, "user", "2025-05-06", TRANSCRIPT.sentence),
    (WICK.turn, "user", "2025-02-12", _long_turn(WICK)),
    (BAKE.turn, "assistant", "2025-02-13", _long_turn(BAKE)),
    (RAIN.turn, "user", "2025-03-13", RAIN.sentence),
    (WIND.turn, "assistant", "2025-03-14", WIND.sentence),
    (MOSS.turn, "user", "2025-04-02", MOSS.sentence),
    (BRONZE.turn, "user", "2025-04-07", BRONZE.sentence),
    (APRIL.turn, "assistant", "2025-04-15", APRIL.sentence),
    (MAY.turn, "assistant", "2025-05-15", MAY.sentence),
    (COUNTER.turn, "user", "2025-05-16", COUNTER.sentence),
    (ORE.turn, "assistant", "2025-04-14", ORE.sentence),
    (SUGGESTION.turn, "assistant", "2025-02-10", SUGGESTION.sentence),
    ("lantern/route-map", "assistant", "2025-05-20", "The lantern festival route map needs a legend at the start and end of each printed page."),
    ("lantern/battery", "assistant", "2025-05-21", "For the lantern assembly, use a replaceable battery in the electric version."),
    ("seramik/bake-old", "user", "2025-02-06", "Porselen numune fırında on dokuz dakika kaldı; bu süreyi gelecek denemede değiştireceğiz."),
    ("seramik/bake-plate", "assistant", "2025-05-19", "Porselen tabak için fırında otuz dakika yeterli."),
    ("seramik/june", "assistant", "2025-06-10", "Haziran seramik sergisinin salonu Sedir Avlu."),
    ("prova/old-counter", "user", "2025-05-02", "Önceki provada tempo sayacı 72 vuruşa ayarlıydı."),
    ("prova/refreshments", "assistant", "2025-06-24", "Bir sonraki prova için çay bardağı getireceğiz."),
    ("prova/dry", "assistant", "2025-06-01", "Açık hava tiyatrosu için güneşli gün buluşması Akasya Alanı'nda olacak."),
    ("atolye/clear", "user", "2025-06-14", "The paper glider workshop takes place on Maple Lawn when the air is still."),
    ("atolye/storage", "assistant", "2025-06-17", "The spare workshop stands belong in the shed by Maple Lawn."),
)


def _seed(database):
    """Import normal thread turns and resolve their benchmark names to revision IDs."""
    export = database.parent / "conversations.json"
    documents, origins = [], {}
    for thread, (title, filler) in THREADS.items():
        turns = [(f"{thread}/{index}", "user" if index % 2 == 0 else "assistant",
                  f"2025-{2 + index // 8:02d}-{2 * (index % 8) + 1:02d}", _filler(thread, index))
                 for index in range(24 if filler else 0)]
        turns.extend(record for record in EXTRAS if record[0].startswith(thread + "/"))
        turns.sort(key=lambda record: record[2])
        messages = []
        for index, (name, role, day, text) in enumerate(turns, 1):
            origins[thread, index] = name
            messages.append(dict(id=name, role=role, content=text, created_at=day + "T12:00:00+00:00"))
        documents.append(dict(id=thread, title=title, messages=messages))
    export.write_text(json.dumps(documents, ensure_ascii=False), encoding="utf-8")
    with closing(Store(database)) as store:
        imported = import_conversations(store, export)
        if imported["added"] != len(origins) or imported["conversations"] != len(THREADS):
            raise ValueError(f"Incomplete synthetic conversation import: {imported}")
        revisions = {}
        for row in store.revisions():
            thread = row["origin"].split("/conversation/", 1)[1].split("/", 1)[0]
            index = int(row["origin"].rsplit("#turn-", 1)[1])
            revisions[origins[thread, index]] = row
        for case in CASES:
            for fact in case.facts:
                if fact.sentence not in revisions[fact.turn]["body"]:
                    raise ValueError(f"Missing synthetic evidence for {fact.turn}")
        return imported, {name: row["id"] for name, row in revisions.items()}


def _fact_rank(fact, sources, revision_ids):
    return next((rank for rank, source in enumerate(sources, 1)
                 if source["revision_id"] == revision_ids[fact.turn] and fact.sentence in source["text"]), None)


def _has_answer(text, fact):
    normalized = fold(text)
    return any(re.search(rf"(?<!\w){re.escape(fold(answer))}(?!\w)", normalized)
               for answer in fact.answers)


def _score_claims(case, response, revision_ids):
    sources, claims = response["sources"], response["claims"]
    supported = set()
    qualified = False
    valid_quotes = supported_claims = citations = 0
    for claim in claims:
        matches = set()
        refs = claim["citations"]
        citations += len(refs)
        for ref in refs:
            index, quote = ref["source"], ref["quote"]
            if not 1 <= index <= len(sources) or not quote.strip():
                continue
            source = sources[index - 1]
            if quote not in source["text"]:
                continue
            valid_quotes += 1
            matches.update(fact.turn for fact in case.facts if source["revision_id"] == revision_ids[fact.turn]
                           and ((quote in fact.sentence and _has_answer(quote, fact)) or fact.sentence in quote)
                           and _has_answer(claim["text"], fact))
        if claim["kind"] == "inference":
            if len(matches) < 2 or not re.search(r"\b(seems?|appears?|may|might|suggests?|likely|possibly|"
                                                r"probably|gibi|olabilir|gorunuyor)\b", fold(claim["text"])):
                continue
            qualified = True
        supported.update(matches)
        supported_claims += bool(matches)
    return dict(claims=len(claims), citations=citations, valid_quotes=valid_quotes, supported_claims=supported_claims,
                answered_facts=len(supported), complete=(bool(case.facts) and len(supported) == len(case.facts)
                                                        and supported_claims == len(claims) and valid_quotes == citations
                                                        and (case.name != "passion" or qualified)))


def _run_case(database, case, revisions, *, live):
    started = perf_counter()
    options = dict(since=case.since, until=case.until, history=case.history)
    stages = dict.fromkeys(("planning", "vector", "lexical", "answer", "verification"), 0.)
    raw, packed, attempts = [], [], {}
    vector_hits = None
    answer_completed = False
    original_rows = fusion.Evidence.ranked
    original_pack = answer_model._pack

    def observe_rows(*args, **kwargs):
        start = perf_counter()
        raw[:] = list(original_rows(*args, **kwargs))
        stages["lexical"] += perf_counter() - start
        return raw

    def observe_pack(question, history, ranked, plan):
        data = original_pack(question, history, ranked, plan)
        mapping = dict(ranked)
        packed[:] = [dict(row, revision_id=mapping[row["source"]]["revision_id"]) for row in data["sources"]]
        return data

    def measure(module, name, stage):
        original = getattr(module, name)

        def timed(*args, **kwargs):
            nonlocal vector_hits, answer_completed
            start = perf_counter()
            try:
                result = original(*args, **kwargs)
                if stage == "vector":
                    vector_hits = sum(map(len, result))
                if stage == "answer":
                    answer_completed = True
                    attempts[id(args[1])] = (list(raw), list(packed))
                return result
            finally:
                stages[stage] += perf_counter() - start

        stack.enter_context(patch.object(module, name, timed))

    with ExitStack() as stack:
        stack.enter_context(patch.object(fusion.Evidence, "ranked", observe_rows))
        stack.enter_context(patch.object(answer_model, "_pack", observe_pack))
        if not live:
            stack.enter_context(patch.object(local_model, "chat", return_value={"claims": []}))
        measure(answer_model, "prepare", "planning")
        measure(query_planner, "plan", "planning")
        measure(query_planner, "refine", "planning")
        measure(fusion.Evidence, "vectors", "vector")
        measure(fusion.Evidence, "select", "lexical")
        measure(answer_model, "answer", "answer")
        measure(answer_model, "_verify", "verification")
        response = questions.respond(database, case.question, **options)
    stages["answer"] -= stages["verification"]
    rows = response["sources"]
    raw, packed = attempts.get(id(rows), (raw, packed))

    def ranks_in(items):
        return [_fact_rank(fact, items, revisions) for fact in case.facts]

    report = dict(case=case.name, language=case.language, attempts=len(attempts), raw_ranks=ranks_in(raw),
                  ranks=ranks_in(rows), packed_ranks=ranks_in(packed), sources=len(rows),
                  stages={k: round(v, 5) for k, v in stages.items()}, seconds=round(perf_counter() - started, 4))
    if live:
        visible = {row["source"]: row["text"] for row in packed}
        sent = [dict(row, text=visible.get(i, "")) for i, row in enumerate(rows, 1)]
        report.update(_score_claims(case, dict(response, sources=sent), revisions),
                      reached_answer=[bool(rank) for rank in report["packed_ranks"]],
                      verified=bool(response["claims"]), error=response["error"], vector_hits=vector_hits,
                      answer_completed=answer_completed, claim_details=response["claims"])
    return report


def _summary(rows):
    answerable = [row for row in rows if row["ranks"]]
    facts = [rank for row in answerable for rank in row["ranks"]]
    first = [min((rank for rank in row["ranks"] if rank is not None), default=None) for row in answerable]
    summary = dict(questions=len(rows), answerable=len(answerable), gold_facts=len(facts),
                   recall_at_1=sum(rank == 1 for rank in facts) / len(facts),
                   recall_at_3=sum(rank is not None and rank <= 3 for rank in facts) / len(facts),
                   recall_at_10=sum(rank is not None and rank <= 10 for rank in facts) / len(facts),
                   mrr=sum(1 / rank for rank in first if rank is not None) / len(first),
                   all_facts_top_10=sum(all(rank is not None and rank <= 10 for rank in row["ranks"])
                                        for row in answerable),
                   no_answer_cases=len(rows) - len(answerable),
                   empty_no_answer_cases=sum(not row["sources"] for row in rows if not row["ranks"]))
    if rows and "stages" in rows[0]:
        summary.update(mean_seconds=sum(r["seconds"] for r in rows) / len(rows),
                       stage_seconds={k: sum(r["stages"][k] for r in rows) / len(rows)
                                      for k in rows[0]["stages"]},
                       packed_facts=sum(bool(rank) for r in rows for rank in r["packed_ranks"]))
    if rows and "claims" in rows[0]:
        summary.update(complete_grounded_answers=sum(row["complete"] for row in answerable),
                       grounded_facts=sum(row["answered_facts"] for row in answerable),
                       claims=sum(row["claims"] for row in rows),
                       citations=sum(row.get("citations", row["claims"]) for row in rows),
                       valid_quotes=sum(row["valid_quotes"] for row in rows),
                       supported_claims=sum(row["supported_claims"] for row in rows),
                       failed_vector_lookups=sum(row["vector_hits"] is None for row in rows),
                       failed_answers=sum(bool(row["sources"]) and not row["answer_completed"] for row in rows),
                       abstentions=sum(not row["claims"] and row["vector_hits"] is not None
                                       and (row["answer_completed"] or not row["sources"])
                                       for row in rows if not row["ranks"]))
    return summary


def _report(rows):
    return {"all": _summary(rows), **{language: _summary([row for row in rows if row["language"] == language])
                                    for language in ("en", "tr")}, "cases": rows}


def run(*, live=False):
    with TemporaryDirectory(prefix="engram-rag-") as temp:
        database = Path(temp) / "engram.sqlite"
        imported, revisions = _seed(database)
        offline = [_run_case(database, case, revisions, live=False) for case in CASES]
        report = dict(corpus=dict(conversations=imported["conversations"], messages=imported["added"]),
                      offline=_report(offline))
        if live:
            with closing(Store.reader(database)) as store:
                records = intelligence.snapshot(Library(store))
            started = perf_counter()
            stats = intelligence.synchronize(database.parent / "vectors.sqlite3", records, limit=None)
            if not stats["total"] or stats["indexed"] != stats["total"]:
                raise local_model.ModelError(f"Incomplete synthetic vector index: {stats}")
            report["index"] = dict(stats, seconds=round(perf_counter() - started, 3),
                                   embedding_model=local_model.EMBED_MODEL, answer_model=model_settings.DEFAULT.model)
            # Simulate a partially completed backfill across all short threads.
            targets = [rid for name, rid in revisions.items() if THREADS[name.split("/")[0]][1] is None]
            report["contextual"] = dict(considered=len(targets),
                                        indexed=sum(contextual.generate(database, rid) for rid in targets))
            report["offline_live_cases"] = _report([row for case, row in zip(CASES, offline) if case.live])
            report["live"] = _report([_run_case(database, case, revisions, live=True) for case in CASES if case.live])
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use the existing localhost Ollama models.")
    parser.add_argument("--json", action="store_true", help="Print the machine-readable report.")
    args = parser.parse_args()
    try:
        report = run(live=args.live)
    except local_model.ModelError as error:
        parser.exit(1, f"Live RAG benchmark could not finish: {error}\n")
    if args.json:
        print(json.dumps(report, indent=2))
        return
    corpus = report["corpus"]
    print(f"{corpus['conversations']} synthetic conversations, {corpus['messages']} messages")
    if "index" in report:
        index = report["index"]
        print(f"Indexed {index['indexed']} chunks with {index['embedding_model']} in {index['seconds']:.2f}s.")
        print(f"Answer model {index['answer_model']}")
    for mode in ("offline", "offline_live_cases", "live"):
        if mode not in report:
            continue
        print(f"\n{mode}")
        for language in ("all", "en", "tr"):
            row = report[mode][language]
            print(f"  {language:3s}  recall@1 {row['recall_at_1']:.0%}  recall@3 {row['recall_at_3']:.0%}"
                  f"  recall@10 {row['recall_at_10']:.0%}  MRR {row['mrr']:.3f}"
                  f"  all facts {row['all_facts_top_10']}/{row['answerable']}")
            if mode == "live":
                print(f"       complete grounded {row['complete_grounded_answers']}/{row['answerable']}"
                      f"  grounded facts {row['grounded_facts']}/{row['gold_facts']}"
                      f"  supported claims {row['supported_claims']}/{row['claims']}"
                      f"  exact quotes {row['valid_quotes']}/{row['citations']}"
                      f"  abstentions {row['abstentions']}/{row['no_answer_cases']}")
                if row["failed_vector_lookups"] or row["failed_answers"]:
                    print(f"       failed vector lookups {row['failed_vector_lookups']}"
                          f"  failed answers {row['failed_answers']}")
        print("  Mean seconds", round(report[mode]["all"]["mean_seconds"], 4),
              {k: round(v, 4) for k, v in report[mode]["all"]["stage_seconds"].items()})
        print("  Case                       Raw -> selected -> packed")
        for row in report[mode]["cases"]:
            detail = f"  {row['case']:25s} {row['raw_ranks']} -> {row['ranks']} -> {row['packed_ranks']} {row['sources']:2d} sources  {row['seconds']:7.3f}s"
            if mode == "live":
                detail += f"  {row['answered_facts']} grounded facts, {row['claims']} claims"
                if row["error"]:
                    detail += f"  {row['error']}"
            print(detail)


if __name__ == "__main__":
    main()
