"""Embeddings (on by default): backends, vector storage in chunks_vec, query cache, the D signal.

Backends: ``llamacpp`` (default; EIC's own llama-server, see ``eic.search.llama``),
``ollama`` (optional) and ``fake`` (deterministic character n-gram hashing, for tests).
HTTP uses urllib (no extra dependency). Similarity uses numpy when it is installed.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import urllib.error
import urllib.request
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from eic.config import eic_dir
from eic.logs import get_logger
from eic.store.db import now_iso

QWEN_QUERY_PREFIX = (
    "Instruct: Given a question about a game project, retrieve the code, scene objects, "
    "assets or errors that answer it\nQuery: "
)


class EmbedUnavailable(RuntimeError):
    """The embedding backend cannot be reached or failed."""


class Backend(Protocol):
    """An embedding backend."""

    model_id: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class OllamaBackend:
    """Ollama ``/api/embed``."""

    model: str
    url: str = "http://localhost:11434"
    timeout: float = 30.0
    model_id: str = ""

    def __post_init__(self) -> None:
        self.model_id = f"ollama:{self.model}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        body = json.dumps({"model": self.model, "input": texts}).encode("utf-8")
        req = urllib.request.Request(
            self.url.rstrip("/") + "/api/embed",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise EmbedUnavailable(f"ollama at {self.url}: {e}") from e
        vecs = data.get("embeddings")
        if not isinstance(vecs, list) or len(vecs) != len(texts):
            raise EmbedUnavailable(f"ollama returned no embeddings for {self.model}")
        return [[float(x) for x in v] for v in vecs]


@dataclass
class LlamaCppBackend:
    """EIC's bundled llama-server (``/v1/embeddings``), started on first use."""

    variant: str = "auto"
    idle_minutes: float = 30.0
    timeout: float = 120.0
    max_chars: int = 12000
    model_id: str = ""
    url: str = ""

    def __post_init__(self) -> None:
        from eic.search import llama

        self.model_id = llama.MODEL_ID

    def _server(self) -> str:
        from eic.search import llama

        try:
            return llama.ensure_server(self.variant, self.idle_minutes)
        except (llama.LlamaError, OSError) as e:
            raise EmbedUnavailable(f"llama-server: {e}") from e

    def _post(self, texts: list[str]) -> list[list[float]]:
        body = json.dumps({"input": texts, "model": "eic"}).encode("utf-8")
        req = urllib.request.Request(
            self.url + "/v1/embeddings", data=body, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
        rows = sorted(data.get("data", []), key=lambda r: int(r.get("index", 0)))
        if len(rows) != len(texts):
            raise ValueError(f"{len(rows)} embeddings for {len(texts)} texts")
        return [[float(x) for x in r["embedding"]] for r in rows]

    def embed(self, texts: list[str]) -> list[list[float]]:
        from eic.search import llama

        texts = [t[: self.max_chars] or " " for t in texts]
        for attempt in (0, 1):  # the server may have been stopped since the last call
            if not self.url or attempt:
                self.url = self._server()
            try:
                out = self._post(texts)
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:300]
                raise EmbedUnavailable(f"llama-server {self.url}: HTTP {e.code} {detail}") from e
            except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
                if attempt:
                    raise EmbedUnavailable(f"llama-server {self.url}: {e}") from e
                continue
            llama.touch()
            return out
        raise EmbedUnavailable("llama-server: no answer")  # pragma: no cover


@dataclass
class FakeBackend:
    """Deterministic vectors from hashed character 3-grams (tests only)."""

    dim: int = 64
    model_id: str = "fake:ngram64"
    calls: int = 0
    texts: list[str] = field(default_factory=list)

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        self.texts += texts
        out: list[list[float]] = []
        for t in texts:
            v = [0.0] * self.dim
            s = f"  {t.lower()}  "
            for i in range(len(s) - 2):
                h = int.from_bytes(hashlib.md5(s[i : i + 3].encode("utf-8")).digest()[:4], "little")
                v[h % self.dim] += 1.0
            out.append(v)
        return out


def make_backend(cfg: dict[str, Any], no_embed: bool = False) -> Backend | None:
    """The configured backend, or None when embeddings are off."""
    e = cfg.get("embedding", {})
    if no_embed or not e.get("enabled"):
        return None
    name = e.get("backend", "llamacpp")
    if name == "fake":
        return FakeBackend()
    if name == "llamacpp":
        return LlamaCppBackend(
            str(e.get("variant", "auto")),
            float(e.get("idle_minutes", 30)),
            float(e.get("timeout", 120)),
        )
    if name == "ollama":
        return OllamaBackend(
            str(e.get("model", "qwen3-embedding:0.6b")),
            str(e.get("url", "http://localhost:11434")),
            float(e.get("timeout", 30)),
        )
    raise EmbedUnavailable(f"unknown embedding backend {name!r}")


def query_prefix(cfg: dict[str, Any]) -> str:
    """Instruction prefix for query texts (qwen3-embedding expects one)."""
    e = cfg.get("embedding", {})
    if "query_prefix" in e:
        return str(e["query_prefix"])
    qwen = e.get("backend", "llamacpp") == "llamacpp" or str(e.get("model", "")).startswith(
        "qwen3-embedding"
    )
    return QWEN_QUERY_PREFIX if qwen else ""


def pack(vec: list[float]) -> bytes:
    """float32 BLOB, L2-normalised."""
    n = math.sqrt(sum(x * x for x in vec)) or 1.0
    return array("f", [x / n for x in vec]).tobytes()


def unpack(blob: bytes) -> array[float]:
    a = array("f")
    a.frombytes(blob)
    return a


@dataclass
class VectorRefresh:
    """What one vector refresh did."""

    embedded: int = 0
    reused: int = 0
    status: str = "off"
    error: str = ""


def refresh_vectors(
    conn: sqlite3.Connection, backend: Backend | None, batch: int = 32
) -> VectorRefresh:
    """Embed unit texts whose hash or model changed; reuse vectors with the same hash."""
    res = VectorRefresh()
    if backend is None:
        return res
    log = get_logger()
    model = backend.model_id
    have = {
        int(r[0]): (str(r[1]), str(r[2]))
        for r in conn.execute("SELECT node_id, content_hash, model_id FROM chunks_vec")
    }
    by_hash: dict[str, bytes] = {
        str(r[0]): bytes(r[1])
        for r in conn.execute(
            "SELECT content_hash, embedding_blob FROM chunks_vec "
            "WHERE model_id=? AND embedding_blob IS NOT NULL",
            (model,),
        )
    }
    todo: list[tuple[int, str, str]] = []
    ts = now_iso()
    for r in conn.execute(
        "SELECT node_id, unit_hash, unit_text FROM search_units ORDER BY node_id"
    ):
        nid, h, text = int(r[0]), str(r[1]), str(r[2])
        if have.get(nid) == (h, model):
            continue
        if h in by_hash:
            _store(conn, nid, text, model, h, by_hash[h], ts)
            res.reused += 1
            continue
        todo.append((nid, h, text))
    res.status = "on"
    for i in range(0, len(todo), batch):
        part = todo[i : i + batch]
        try:
            vecs = backend.embed([t for _, _, t in part])
        except EmbedUnavailable as e:
            log.warning("embedding failed: %s", e)
            res.status, res.error = "unavailable", str(e)
            break
        for (nid, h, text), v in zip(part, vecs, strict=True):
            blob = pack(v)
            _store(conn, nid, text, model, h, blob, ts)
            by_hash[h] = blob
            res.embedded += 1
    conn.execute("DELETE FROM chunks_vec WHERE node_id NOT IN (SELECT id FROM nodes)")
    return res


def pending(conn: sqlite3.Connection, model: str) -> int:
    """Units without a current vector for ``model``."""
    row = conn.execute(
        "SELECT COUNT(*) FROM search_units s LEFT JOIN chunks_vec c ON c.node_id = s.node_id "
        "AND c.content_hash = s.unit_hash AND c.model_id = ? WHERE c.node_id IS NULL",
        (model,),
    ).fetchone()
    return int(row[0])


def _store(
    conn: sqlite3.Connection, nid: int, text: str, model: str, h: str, blob: bytes, ts: str
) -> None:
    conn.execute(
        "INSERT INTO chunks_vec(node_id, unit_text, model_id, content_hash, embedding_blob, "
        "updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(node_id) DO UPDATE SET "
        "unit_text=excluded.unit_text, model_id=excluded.model_id, "
        "content_hash=excluded.content_hash, embedding_blob=excluded.embedding_blob, "
        "updated_at=excluded.updated_at",
        (nid, text, model, h, blob, ts),
    )


class QueryCache:
    """``.eic/cache/qvec.sqlite``: query text -> vector, per model."""

    def __init__(self, root: Path) -> None:
        d = eic_dir(root) / "cache"
        d.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(d / "qvec.sqlite"))
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS qvec (model_id TEXT NOT NULL, text_hash TEXT NOT NULL, "
            "vec BLOB NOT NULL, PRIMARY KEY(model_id, text_hash))"
        )

    def get(self, model: str, text: str) -> bytes | None:
        h = hashlib.sha256(text.encode("utf-8")).hexdigest()
        r = self.conn.execute(
            "SELECT vec FROM qvec WHERE model_id=? AND text_hash=?", (model, h)
        ).fetchone()
        return None if r is None else bytes(r[0])

    def put(self, model: str, text: str, blob: bytes) -> None:
        h = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO qvec(model_id, text_hash, vec) VALUES(?,?,?)",
                (model, h, blob),
            )

    def close(self) -> None:
        self.conn.close()


def query_vector(root: Path, backend: Backend, text: str) -> bytes:
    """The query's vector, from the cache when possible (raises EmbedUnavailable)."""
    cache = QueryCache(root)
    try:
        blob = cache.get(backend.model_id, text)
        if blob is None:
            blob = pack(backend.embed([text])[0])
            cache.put(backend.model_id, text, blob)
        return blob
    finally:
        cache.close()


def similar(conn: sqlite3.Connection, qblob: bytes, model: str, top: int = 50) -> dict[int, float]:
    """D signal: cosine similarity (clipped to [0, 1]) of the ``top`` nearest units."""
    rows = conn.execute(
        "SELECT c.node_id, c.embedding_blob FROM chunks_vec c JOIN search_units s "
        "ON s.node_id = c.node_id AND s.unit_hash = c.content_hash "
        "WHERE c.model_id=? AND c.embedding_blob IS NOT NULL",
        (model,),
    ).fetchall()
    if not rows:
        return {}
    q = unpack(qblob)
    try:
        import numpy as np

        mat = np.frombuffer(b"".join(bytes(r[1]) for r in rows), dtype=np.float32).reshape(
            len(rows), len(q)
        )
        sims = (mat @ np.frombuffer(qblob, dtype=np.float32)).tolist()
    except (ImportError, ValueError):
        sims = [sum(a * b for a, b in zip(unpack(bytes(r[1])), q, strict=False)) for r in rows]
    scored = sorted(
        ((int(r[0]), max(0.0, float(s))) for r, s in zip(rows, sims, strict=True)),
        key=lambda x: -x[1],
    )
    return dict(scored[:top])
