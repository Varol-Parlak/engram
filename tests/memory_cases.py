"""Labels frozen before prompt comparison. No personal material or model output."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Label:
    anchor: str
    kind: str
    state: str
    project: str = ""
    action: str = "create"
    speaker: str = "user"
    target: str = ""
    relation: str = ""
    uncertain: bool = False


@dataclass(frozen=True)
class Case:
    family: str
    lang: str
    text: str
    labels: tuple = ()
    parent: str = ""
    corrections: tuple = ()
    speaker: str = "user"
    projects: tuple = ()


DEV_PROJECTS = (("Cedar", "Offline map viewer and tile sync"), ("Cedar Studio", "Podcast recorder"),
                ("Poyraz", "Accessibility tools, audio and video"))
DEV = (
    Case("cedar", "en", "Cedar won’t start.", (Label("won’t start", "problem", "open", "Cedar"),)),
    Case("cedar", "en", "Check if sync is enabled.", (Label("sync", "task", "open", "Cedar"),),
         "We are debugging Cedar on a tablet."),
    Case("cedar", "en", "Yes, let's use that option.", (Label("use that", "decision", "decided", "Cedar",
         relation="adopts"),), "I suggest SQLite for Cedar tile storage."),
    Case("cedar", "en", "Sounds good.", (), "On this branch we can choose either XML or JSON."),
    Case("cedar", "en", "For Cedar we chose SQLite, so implement migrations and add rollback tests.",
         (Label("SQLite", "decision", "decided", "Cedar"), Label("migrations", "task", "open", "Cedar"),
          Label("rollback tests", "task", "open", "Cedar"))),
    Case("cedar", "tr", "Harita karolarının eşitlemesini yarına ertele.",
         (Label("eşitlemesini", "task", "postponed", "Cedar"),)),
    Case("cedar", "tr", "Sabahları sessiz bir ortamda çalışmayı tercih ediyorum.",
         (Label("sessiz", "preference", "mentioned"),)),
    Case("cedar", "tr", "Sağ ol, tekrar dene."),
    Case("cedar", "mixed", "Podcast için export düğmesi ekle.",
         (Label("export", "task", "open", "Cedar Studio"),)),
    Case("cedar", "mixed", "Fix altyazı timing.",
         (Label("timing", "task", "open", "Poyraz"),), corrections=("User moved subtitle timing from Cedar Studio to Poyraz.",)),
    Case("cedar", "tr", "Altyazı gecikmesini ölç.",
         (Label("gecikmesini", "task", "open", "Poyraz"),), corrections=("Kullanıcı altyazı testi görevlerini Poyraz'a taşıdı.",)),
    Case("cedar", "en", "Add a microphone meter to Cedar Studio.",
         (Label("microphone meter", "task", "open", "Cedar Studio"),),
         corrections=("The user moved audio accessibility work to Poyraz.",)),
)

# Each domain supplies different objects and two confusable project names. These
# controlled variants measure robustness, not 100 independent writing styles.
DOMAINS = (
    ("Kestrel", "grain silo", "tahıl silosu", "moisture", "rutubet", "valve", "vana"),
    ("Iris", "photo lab", "fotoğraf laboratuvarı", "contrast", "kontrast", "lens", "mercek"),
    ("Tern", "weather station", "hava istasyonu", "humidity", "nem", "sensor", "sensör"),
    ("Juniper", "delivery tracker", "teslimat takibi", "distance", "mesafe", "map", "harita"),
    ("Quartz", "bakery scale", "fırın terazisi", "weight", "ağırlık", "display", "ekran"),
)


def evaluation():
    for project, goal, amaç, metric, ölçü, part, parça in DOMAINS:
        profiles = ((project, f"{goal} / {amaç}"), (project + " Lab", "Music lessons / müzik dersleri"))

        def case(lang, text, anchor="", kind="", state="", pid=project, **kw):
            labels = (Label(anchor, kind, state, pid),) if anchor else ()
            return Case(project, lang, text, labels, projects=profiles, **kw)

        for en, tr, a, b, kind, state, pid in (
            (f"{project} needs a new {part}.", f"{project} için yeni {parça} gerekli.", part, parça, "task", "open", project),
            (f"Maybe add a {metric} alarm to {project}.", f"{project} için {ölçü} alarmı eklesek mi?", metric, ölçü, "idea", "suggested", project),
            (f"The {part} failed on {project}.", f"{project} üzerinde {parça} bozuldu.", part, parça, "problem", "open", project),
            (f"We chose CSV for {project}.", f"{project} için CSV seçtik.", "CSV", "CSV", "decision", "decided", project),
            (f"Postpone the {project} {part} check.", f"{project} için {parça} kontrolünü ertele.", part, parça, "task", "postponed", project),
            (f"Test the {goal} outdoors.", f"Dışarıda {amaç} testi yap.", goal, amaç, "task", "open", project),
            (f"{project} Lab will use weekly lessons. That's final.", f"{project} Lab için haftalık ders kararı kesin.", "weekly", "haftalık", "decision", "decided", project+" Lab"),
            (f"I prefer paper logs for {metric}.", f"{ölçü} kayıtları için kağıt tercih ediyorum.", "paper", "kağıt", "preference", "mentioned", ""),
            (f"Cancel the {project} {metric} audit.", f"{project} için {ölçü} denetimini iptal et.", metric, ölçü, "task", "cancelled", project),
            (f"Added the {part} diagram to {project}.", f"{project} için {parça} şemasını ekledim.", part, parça, "task", "done", project),
            (f"Check if {project} stores {metric}.", f"{project} içinde {ölçü} kaydı var mı kontrol et.", metric, ölçü, "task", "open", project),
            (f"I own a spare {part}.", f"Yedek bir {parça} sahibiyim.", part, parça, "fact", "mentioned", ""),
            (f"The {project} {part} must fit in 5 cm.", f"{project} için {parça} en fazla 5 cm olmalı.", "5 cm", "5 cm", "constraint", "mentioned", project),
            (f"My goal is to learn about {metric}.", f"Hedefim {ölçü} konusunu öğrenmek.", metric, ölçü, "goal", "open", ""),
            (f"I'd love a pocket {goal} someday.", f"Bir gün cep tipi {amaç} yapmak güzel olur.", goal, amaç, "idea", "suggested", project),
            (f"Add ‘Maybe’ as a button in {project}.", f"{project} için ‘Belki’ düğmesi ekle.", "Maybe", "Belki", "task", "open", project),
        ):
            yield case("en", en, a, kind, state, pid)
            yield case("tr", tr, b, kind, state, pid)
        for en, tr in (
            (f"Thanks for the {project} demo.", f"{project} tanıtımı için teşekkürler."),
            (f"What does {metric} mean?", f"{ölçü} nedir?"),
            (f"Please repeat the {part} explanation.", f"{parça} açıklamasını tekrarlar mısın?"),
            (f"Is {project} Lab open today?", f"{project} Lab bugün açık mı?"),
        ):
            yield case("en", en)
            yield case("tr", tr)
        yield case("mixed", f"{project} için {part} check ekle.", part, "task", "open")
        yield case("mixed", f"Yes, {project} için JSON seçtim.", "JSON", "decision", "decided",
                   parent="JSON or YAML kullanabiliriz.")
        yield case("mixed", f"Thanks, {project} için tekrar dene.")
