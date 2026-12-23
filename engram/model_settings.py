"""Per-library Ollama generation preferences and live local runner information."""
from dataclasses import asdict, dataclass
import re


def _local_name(name):
    return (isinstance(name, str) and len(name) <= 255
            and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./:-]*", name)
            and not name.lower().endswith((":cloud", "-cloud", ":latest-cloud")))


@dataclass(frozen=True)
class Settings:
    model: str = "qwen3.5:9b"
    num_ctx: int = 16384
    num_batch: int = 128
    temperature: float = 0.0
    think: bool = False

    def __post_init__(self):
        if not _local_name(self.model):
            raise ValueError("Choose a local Ollama model.")
        if type(self.num_ctx) is not int or not 2048 <= self.num_ctx <= 131072:
            raise ValueError("Context must be between 2,048 and 131,072 tokens.")
        if type(self.num_batch) is not int or not 1 <= self.num_batch <= 1024:
            raise ValueError("Batch size must be between 1 and 1,024.")
        if type(self.temperature) not in (int, float) or not 0 <= self.temperature <= 2:
            raise ValueError("Temperature must be between 0 and 2.")
        if type(self.think) is not bool:
            raise ValueError("Thinking must be on or off.")

    @classmethod
    def from_store(cls, store):
        try:
            return cls(**store.get("generation_settings", {}))
        except (TypeError, ValueError):
            return cls()

    def save(self, store):
        store.set("generation_settings", asdict(self))

    def options(self, num_predict):
        options = dict(num_ctx=self.num_ctx, num_batch=self.num_batch,
                       temperature=self.temperature, num_predict=num_predict)
        # Explicitly request all transformer layers and the output layer.
        # A different model may have a different number of layers.
        if self.model == DEFAULT.model:
            options["num_gpu"] = 33
        return options


DEFAULT = Settings()


def estimate_tokens(text):
    """Conservative bilingual estimate without downloading a model tokenizer.

    Count short words, numeric triples, punctuation and non-Latin symbols
    separately. Charge longer words by UTF-8 length, including Turkish diacritics.
    """
    total = 0
    for part in re.findall(r"[a-zA-ZçğıöşüÇĞİÖŞÜ]+|[0-9]{1,3}| +|.", text, re.DOTALL):
        if part[0] == " ":
            total += len(part) // 4
        elif part[0].isascii() or part[0] in "çğıöşüÇĞİÖŞÜ":
            total += (len(part.encode("utf-8")) + 2) // 3
        else:
            total += len(part.encode("utf-8", errors="replace"))
    return total


def input_budget(settings, system_prompt, num_predict):
    # Leave room for chat templates and estimation error as well as generation.
    return max(0, settings.num_ctx - num_predict - estimate_tokens(system_prompt)
               - max(256, settings.num_ctx // 10))


def installed_models():
    """List local completion models only, skipping remote aliases and encoders."""
    from . import local_model
    models = local_model._get("/api/tags").get("models")
    if not isinstance(models, list):
        raise local_model.ModelError("Invalid Ollama model list.")
    available = []
    for row in models:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        if not _local_name(name) or row.get("remote_model") or row.get("remote_host"):
            continue
        try:
            info = local_model._post("/api/show", {"model": name}, timeout=5)
        except local_model.ModelError:
            continue
        if (not info.get("remote_model") and not info.get("remote_host")
                and "completion" in (info.get("capabilities") or [])):
            available.append(name)
    return sorted(available)


def model_status(model):
    """Report actual Ollama VRAM allocation. Never round a partial fit up to 100%."""
    from . import local_model
    rows = local_model._get("/api/ps").get("models")
    if not isinstance(rows, list):
        raise local_model.ModelError("Invalid Ollama runner status.")
    for row in rows:
        if not isinstance(row, dict) or row.get("name") != model:
            continue
        total, vram = row.get("size"), row.get("size_vram")
        if type(total) is not int or total <= 0 or type(vram) is not int or not 0 <= vram <= total:
            return f"{model} · Loaded · GPU placement unknown"
        placement = "100% GPU" if vram == total else f"{100 * vram // total}% GPU · CPU fallback"
        ctx = row.get("context_length")
        context = f" · {ctx} ctx" if type(ctx) is int and ctx > 0 else ""
        return f"{model} · {placement} · {vram / 2**30:.2f} GiB VRAM{context}"
    return f"{model} · Idle / not loaded"
