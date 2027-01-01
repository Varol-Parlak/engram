"""Local Ollama transport, embeddings and the a712240 benchmark classifier."""

import http.client
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
import json
import math
import re
from time import monotonic

from . import model_settings


EMBED_MODEL = "qwen3-embedding:0.6b"


@dataclass(frozen=True)
class EmbedThresholds:
    search_min: float
    semantic_min: float
    strong_min: float
    context_min: float

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class EmbedProfile:
    label: str
    query_prefix: str
    document_prefix: str
    thresholds: EmbedThresholds


_DEFAULT_EMBED_PROFILE = EmbedProfile("Embeddings", "", "", EmbedThresholds(0.38, 0.40, 0.50, 0.62))
_EMBED_PROFILES = {
    "nomic-embed-text": EmbedProfile("Nomic", "search_query: ", "search_document: ", EmbedThresholds(0.44, 0.46, 0.55, 0.70)),
    "qwen3-embedding": EmbedProfile("Qwen3 Embedding", "", "", EmbedThresholds(0.365, 0.389, 0.464, 0.54)),
    "bge-m3": EmbedProfile("BGE-M3", "", "", EmbedThresholds(0.40, 0.42, 0.52, 0.65)),
    "snowflake-arctic-embed": EmbedProfile(
        "Arctic Embed", "Represent this sentence for searching relevant passages: ", "", EmbedThresholds(0.38, 0.40, 0.50, 0.62)
    ),
    "snowflake-arctic-embed2": EmbedProfile(
        "Arctic Embed 2", "Represent this sentence for searching relevant passages: ", "", EmbedThresholds(0.38, 0.40, 0.50, 0.62)
    ),
    "mxbai-embed-large": EmbedProfile(
        "mxbai-embed-large", "Represent this sentence for searching relevant passages: ", "", EmbedThresholds(0.44, 0.46, 0.55, 0.70)
    ),
}
_CALIBRATION_PAIRS = (
    ("Which material keeps the workshop stands steady?",
     "We weight each display stand with pumice so it will not tip over."),
    ("What database journal mode did we choose?",
     "Configure SQLite in WAL mode for concurrent local reads."),
    ("When is the bicycle tune-up appointment?",
     "Booked the bike brake and chain adjustment for Thursday morning."),
    ("Porselen numune fırında kaç dakika kalacak?",
     "Porselen numunenin fırında kalacağı süre yirmi üç dakika."),
    ("Yağmur yağarsa prova nerede yapılacak?",
     "Açık hava provasına yağmur engel olursa dut serasında buluşacağız."),
    ("Kışlık sebze çorbasına hangi baharatı ekledik?",
     "Mercimek ve havuç çorbasına yarım çay kaşığı kimyon koyduk."),
)


def embed_profile(model: str | None = None) -> EmbedProfile:
    """Return task prefixes and fallback similarity thresholds for an embedding model."""
    name = (model or EMBED_MODEL).split(":", 1)[0].casefold()
    return _EMBED_PROFILES.get(name, _DEFAULT_EMBED_PROFILE)


def embed_label(model: str | None = None) -> str:
    """Return a short human-readable label for the active embedding model."""
    name = (model or EMBED_MODEL).split(":", 1)[0]
    profile = _EMBED_PROFILES.get(name.casefold())
    return profile.label if profile else (name or _DEFAULT_EMBED_PROFILE.label)


def _cosine(a, b):
    na, nb = math.hypot(*a), math.hypot(*b)
    if not (math.isfinite(na) and math.isfinite(nb) and na and nb):
        raise ValueError("Invalid embedding norm")
    return max(-1.0, min(1.0, math.sumprod(a, b) / (na * nb)))


def calibrate_thresholds(embed_fn=None) -> EmbedThresholds | None:
    """Measure the active embedder's positive vs. unrelated cosine score range."""
    fn = embed_fn or embed
    queries = [q for q, _ in _CALIBRATION_PAIRS]
    docs = [d for _, d in _CALIBRATION_PAIRS]
    q_vecs = fn(queries, query=True)
    d_vecs = fn(docs, query=False)
    if len(q_vecs) != len(queries) or len(d_vecs) != len(docs):
        return None
    positives, negatives = [], []
    for i, qv in enumerate(q_vecs):
        for j, dv in enumerate(d_vecs):
            sim = _cosine(qv, dv)
            (positives if i == j else negatives).append(sim)
    pos_sorted = sorted(positives)
    neg_sorted = sorted(negatives)
    neg_high = neg_sorted[int(0.9 * (len(neg_sorted) - 1))]
    pos_mid = pos_sorted[len(pos_sorted) // 2]
    span = pos_mid - neg_high
    if span < 0.08:
        return None
    search_min = round(max(0.20, min(0.75, neg_high + 0.25 * span)), 3)
    semantic_min = round(max(search_min, min(0.78, neg_high + 0.32 * span)), 3)
    strong_min = round(max(semantic_min + 0.04, min(0.85, neg_high + 0.55 * span)), 3)
    context_min = round(max(strong_min + 0.05, min(0.90, neg_high + 0.78 * span)), 3)
    return EmbedThresholds(search_min, semantic_min, strong_min, context_min)
_allowed = ContextVar("allowed_request", default=None)


_deadline = ContextVar("model_deadline", default=None)
_capabilities = ContextVar("request_capabilities", default=None)


@contextmanager
def deadline(end):
    token = _deadline.set(min(_deadline.get() or end, end))
    cache = _capabilities.set({}) if _capabilities.get() is None else None
    try:
        yield
    finally:
        _deadline.reset(token)
        if cache is not None:
            _capabilities.reset(cache)


@contextmanager
def request_guard(check):
    """Recheck each inference, including retries and multi-step answers."""
    token = _allowed.set(check)
    try:
        yield
    finally:
        _allowed.reset(token)
_HOST = "127.0.0.1"
_PORT = 11434
_MAX_REQUEST = 512 * 1024
_MAX_RESPONSE = 8 * 1024 * 1024
_MAX_PROPOSALS = 12
class ModelError(Exception):
    """A local model request could not return a usable result."""


class ModelUnavailable(ModelError):
    """The local model or its server is unavailable."""


def _request(method, endpoint, body, timeout):
    connection = http.client.HTTPConnection(_HOST, _PORT, timeout=timeout)
    try:
        connection.request(method, endpoint, body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status in (404, 408, 429, 502, 503, 504):
            raise ModelUnavailable("Ollama or its requested model is unavailable.")
        if response.status != 200:
            raise ModelError("Ollama returned an unsuccessful response.")
        raw = response.read(_MAX_RESPONSE + 1)
    except (OSError, http.client.HTTPException):
        raise ModelUnavailable("Could not complete a request to localhost Ollama.") from None
    finally:
        connection.close()

    if len(raw) > _MAX_RESPONSE:
        raise ModelError("Local model response exceeds the size limit.")
    return _json_object(raw)


def _model_rows(endpoint):
    rows = _request("GET", endpoint, None, 5).get("models")
    if not isinstance(rows, list):
        raise ModelError("Invalid Ollama model list.")
    return [row for row in rows if isinstance(row, dict)]


def installed_models():
    """List local completion models only, skipping remote aliases and encoders."""
    available = set()
    for row in _model_rows("/api/tags"):
        name = row.get("name")
        if not model_settings.local_name(name) or row.get("remote_model") or row.get("remote_host"):
            continue
        try:
            chat_capabilities(name, timeout=5)
        except ModelError:
            continue
        available.add(name)
    return sorted(available, key=str.casefold)


def model_status(model) -> tuple[str, bool]:
    """Report actual Ollama VRAM allocation. Never round a partial fit up to 100%."""
    for row in _model_rows("/api/ps"):
        if row.get("name") != model:
            continue
        total, vram = row.get("size"), row.get("size_vram")
        if type(total) is not int or total <= 0 or type(vram) is not int or not 0 <= vram <= total:
            return f"{model} · Loaded · GPU placement unknown", False
        placement = "100% GPU" if vram == total else f"{100 * vram // total}% GPU · CPU fallback"
        ctx = row.get("context_length")
        context = f" · {ctx} ctx" if type(ctx) is int and ctx > 0 else ""
        return f"{model} · {placement} · {vram / 2**30:.2f} GiB VRAM{context}", vram < total
    return f"{model} · Idle / not loaded", False


def _post(endpoint: str, payload: dict, *, timeout: int) -> dict:
    guard = _allowed.get()
    if _deadline.get() is not None:
        timeout = min(timeout, _deadline.get() - monotonic())
        if timeout <= 0:
            raise ModelUnavailable("Ask time budget exhausted.")
    if guard and not guard():
        raise ModelUnavailable("AI settings or evidence changed.")
    try:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise ModelError("Invalid local model input.") from None
    if len(body) > _MAX_REQUEST:
        raise ModelError("Local model input exceeds the size limit.")
    return _request("POST", endpoint, body, timeout)


def chat_capabilities(model, timeout=10):
    """Check the current tag before sending evidence, even for saved preferences."""
    info = _post("/api/show", {"model": model}, timeout=timeout)
    capabilities = info.get("capabilities") or []
    if info.get("remote_model") or info.get("remote_host") or "completion" not in capabilities:
        raise ModelUnavailable("Choose an installed local chat model.")
    return capabilities


def chat(settings, system, content, predict, *, schema=None, think=False, timeout=120, **options):
    """Run one local request. An optional draft may be unavailable or incomplete."""
    cache = _capabilities.get()
    if cache is not None and settings.model in cache:
        capabilities = cache[settings.model]
    else:
        capabilities = chat_capabilities(settings.model)
        if cache is not None:
            cache[settings.model] = capabilities
    if think and "thinking" not in capabilities:
        return ""
    payload = dict(model=settings.model, stream=False, think=think,
                   messages=[dict(role="system", content=system), dict(role="user", content=content)],
                   options={**settings.options(predict), **options})
    if schema is not None:
        payload["format"] = schema
    response = _post("/api/chat", payload, timeout=timeout)
    message = response.get("message")
    if (response.get("done") is not True or response.get("done_reason") == "length"
            or not isinstance(message, dict) or not isinstance(message.get("content"), str)):
        if think:
            return ""
        raise ModelError("Local model returned an incomplete response.")
    return _json_object(message["content"]) if schema is not None else message["content"].strip()


def list_schema(name, properties, limit):
    item = {"type": "object", "required": list(properties),
            "additionalProperties": False, "properties": properties}
    return {"type": "object", "required": [name], "additionalProperties": False,
            "properties": {name: {"type": "array", "maxItems": limit, "items": item}}}


def _json_object(raw: str | bytes) -> dict:
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise ModelError("Local model returned invalid JSON.") from None
    if not isinstance(value, dict) or "error" in value:
        raise ModelError("Local model returned an invalid response.")
    return value


def embed(texts: list[str], *, query: bool = False) -> list[list[float]]:
    """Embed texts in order using the active embedding model's task prefix."""
    if not isinstance(texts, list) or any(not isinstance(text, str) or not text.strip() for text in texts):
        raise ModelError("Embeddings require a list of nonempty texts.")
    if not texts:
        return []
    profile = embed_profile(EMBED_MODEL)
    prefix = profile.query_prefix if query else profile.document_prefix
    response = _post("/api/embed", {
        "model": EMBED_MODEL,
        "input": [prefix + text if prefix else text for text in texts],
        "truncate": False,
    }, timeout=30)
    vectors = response.get("embeddings")
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        raise ModelError("Local model returned the wrong number of embeddings.")
    dimension = len(vectors[0]) if isinstance(vectors[0], list) else 0
    try:
        valid = dimension and all(
            isinstance(vector, list) and len(vector) == dimension
            and all(type(component) in (int, float) and math.isfinite(component) for component in vector)
            and any(vector)
            for vector in vectors
        )
    except OverflowError:
        valid = False
    if not valid:
        raise ModelError("Local model returned invalid embedding vectors.")
    return [[float(component) for component in vector] for vector in vectors]
