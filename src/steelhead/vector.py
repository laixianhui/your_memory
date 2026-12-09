"""Optional vector retrieval.

The default provider is fastembed. Tests and fully offline development can use a
deterministic FakeEmbeddingProvider. Vectors are derived data stored in
memory_vectors and never replace the linear time model.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Protocol, Sequence

from .config import Settings
from .errors import ModeUnavailable, ValidationFailure
from .store import Store


class EmbeddingProvider(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]:
        ...


class FakeEmbeddingProvider:
    def __init__(self, dim: int = 8):
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        result = []
        for text in texts:
            vector = [0.0] * self.dim
            for index, char in enumerate(text):
                digest = hashlib.sha256(char.encode("utf-8")).digest()
                slot = digest[0] % self.dim
                sign = -1.0 if digest[1] & 1 else 1.0
                vector[slot] += sign * (1.0 + (index % 3) * 0.1)
            norm = math.sqrt(sum(value * value for value in vector)) or 1.0
            result.append([value / norm for value in vector])
        return result


class FastEmbedProvider:
    def __init__(self, model: str, dim: int):
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise ModeUnavailable("fastembed is not installed; install the vector extra") from exc
        self.model_name = model
        self.dim = dim
        self._model = TextEmbedding(model_name=model)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, vector)) for vector in self._model.embed(texts)]


class VectorIndex:
    def __init__(self, store: Store, settings: Settings, provider: EmbeddingProvider | None = None):
        self.store = store
        self.settings = settings
        self.model = settings.embedding_model
        self.dim = provider.dim if provider is not None else settings.embedding_dim
        self.provider = provider
        if self.provider is None and settings.embeddings_enabled:
            self.provider = FastEmbedProvider(settings.embedding_model, self.dim)
        self.vec_enabled = False
        if self.available:
            self._init_vec_table()

    @property
    def available(self) -> bool:
        return self.provider is not None

    def _init_vec_table(self) -> None:
        try:
            import sqlite_vec
        except ImportError:
            return
        try:
            self.store.conn.enable_load_extension(True)
            sqlite_vec.load(self.store.conn)
            self.store.conn.enable_load_extension(False)
            current = self.store.conn.execute(
                "SELECT value FROM meta WHERE key='embedding_dim'"
            ).fetchone()
            if current is None or int(current[0]) != self.dim:
                self.store.conn.execute("DROP TABLE IF EXISTS memory_vec")
                self.store.conn.execute("DELETE FROM memory_vectors")
            self.store.conn.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS memory_vec USING vec0(item_id TEXT PRIMARY KEY, embedding float[{self.dim}])"
            )
            self.store.conn.execute(
                "INSERT INTO meta(key,value) VALUES('embedding_model',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (self.model,),
            )
            self.store.conn.execute(
                "INSERT INTO meta(key,value) VALUES('embedding_dim',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(self.dim),),
            )
            self.vec_enabled = True
        except Exception:
            self.vec_enabled = False

    def delete_item(self, item_id: str) -> None:
        self.store.conn.execute("DELETE FROM memory_vectors WHERE item_id=?", (item_id,))
        if self.vec_enabled:
            self.store.conn.execute("DELETE FROM memory_vec WHERE item_id=?", (item_id,))

    def index_item(self, item_id: str) -> None:
        if not self.available:
            return
        item = self.store.get_item(item_id, raw=True)
        if item["status"] in {"deleted", "purged", "rejected", "stale"}:
            self.delete_item(item_id)
            return
        text = item.get("content") or ""
        if not text:
            return
        vector = self.provider.embed([text])[0]
        self.store.conn.execute(
            "INSERT INTO memory_vectors(item_id, model, dim, vector_json, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(item_id) DO UPDATE SET model=excluded.model, dim=excluded.dim, "
            "vector_json=excluded.vector_json, updated_at=excluded.updated_at",
            (item_id, self.model, len(vector), json.dumps(vector), self.store._now().isoformat()),
        )
        if self.vec_enabled:
            self.store.conn.execute("DELETE FROM memory_vec WHERE item_id=?", (item_id,))
            self.store.conn.execute(
                "INSERT INTO memory_vec(item_id, embedding) VALUES(?,?)",
                (item_id, json.dumps(vector)),
            )

    def search(
        self,
        query: str,
        *,
        scopes: Sequence[str],
        category: str | None = None,
        project: str | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        include_archived: bool = False,
        limit: int = 20,
        diary_visibility: str | None = None,
    ) -> list[dict]:
        if not self.available:
            raise ModeUnavailable("semantic retrieval is disabled")
        if not query.strip():
            return []
        candidates = self.store.search(
            "",
            scopes=scopes,
            category=category,
            project=project,
            start_ms=start_ms,
            end_ms=end_ms,
            include_archived=include_archived,
            limit=1000,
            diary_visibility=diary_visibility,
        )
        if not candidates:
            return []
        ids = [item["item_id"] for item in candidates]
        placeholders = ",".join("?" for _ in ids)
        rows = self.store.conn.execute(
            f"SELECT item_id, vector_json FROM memory_vectors WHERE model=? AND item_id IN ({placeholders})",
            (self.model, *ids),
        ).fetchall()
        vectors = {str(row["item_id"]): json.loads(row["vector_json"]) for row in rows}
        query_vector = self.provider.embed([query])[0]
        candidate_by_id = {item["item_id"]: item for item in candidates}
        scored = []
        if self.vec_enabled:
            try:
                vec_rows = self.store.conn.execute(
                    "SELECT item_id, distance FROM memory_vec WHERE embedding MATCH ? ORDER BY distance LIMIT ?",
                    (json.dumps(query_vector), max(limit * 10, 50)),
                ).fetchall()
            except Exception:
                vec_rows = []
            for row in vec_rows:
                item = candidate_by_id.get(str(row["item_id"]))
                if item is None:
                    continue
                item = dict(item)
                item["score"] = round(1.0 / (1.0 + float(row["distance"])), 6)
                item["why"] = "语义相似度"
                scored.append((item["score"], item))
        else:
            for item in candidates:
                vector = vectors.get(item["item_id"])
                if vector is None:
                    continue
                score = _cosine(query_vector, vector)
                item = dict(item)
                item["score"] = round(score, 6)
                item["why"] = "语义相似度"
                scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:limit]]

    def rebuild(self) -> int:
        if not self.available:
            raise ModeUnavailable("semantic retrieval is disabled")
        with self.store._tx():
            self.store.conn.execute("DELETE FROM memory_vectors")
            if self.vec_enabled:
                self.store.conn.execute("DELETE FROM memory_vec")
            rows = self.store.conn.execute(
                "SELECT item_id FROM memory_items WHERE status NOT IN ('deleted','purged','rejected','stale')"
            ).fetchall()
            for row in rows:
                self.index_item(str(row[0]))
        return int(self.store.conn.execute("SELECT count(*) FROM memory_vectors").fetchone()[0])


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left)) or 1.0
    right_norm = math.sqrt(sum(b * b for b in right)) or 1.0
    return dot / (left_norm * right_norm)
