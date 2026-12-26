"""Retrieval-Augmented Generation: guideline corpus -> chunks -> embeddings -> Qdrant.

Two collections are kept:
  * guidelines_gemini_<dim>  - Gemini embeddings (used when GEMINI_API_KEY is set)
  * guidelines_hash_512      - local hashed bag-of-words vectors (always built; offline
                               fallback so retrieval keeps working if Gemini is down)
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
import uuid
from pathlib import Path

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from .config import Settings
from .llm import GeminiLLM, LLMUnavailable

log = logging.getLogger("maternal.rag")
HASH_DIM = 512
_STOP = set("a an the and or of to in on for with is are be by at as it this that from your you if not".split())


# Lay-language -> clinical vocabulary, so the offline lexical retriever copes with patient wording.
_SYNONYMS = {
    "baby": "fetal", "babies": "fetal", "kick": "movement", "kicks": "movement", "moving": "movement",
    "less": "reduced", "quieter": "reduced", "bp": "blood pressure", "sugar": "glucose", "pee": "urine",
    "peeing": "urine", "tummy": "abdominal", "belly": "abdominal", "stomach": "abdominal", "sad": "mood depression",
    "depressed": "depression", "down": "mood depression", "low": "low", "crying": "mood depression",
    "sleeping": "sleep", "hopeless": "depression", "worried": "anxiety", "throwing": "vomiting", "sick": "nausea", "puking": "vomiting",
    "breathless": "breath", "temperature": "fever", "hot": "fever", "waters": "fluid", "spotting": "bleeding", "delivery": "birth postpartum", "after": "after",
    "itchy": "itching", "tired": "tiredness", "dizzy": "dizziness", "swollen": "swelling", "ankles": "feet",
}


def _stem(word: str) -> str:
    for suffix in ("ments", "ment", "ings", "ing", "ies", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def hash_embed(text: str, dim: int = HASH_DIM) -> list[float]:
    raw = re.findall(r"[a-z0-9]+", text.lower())
    expanded = []
    for w in raw:
        expanded.extend(_SYNONYMS.get(w, w).split())
    words = [_stem(w) for w in expanded if w not in _STOP]
    feats = words + [f"{a}_{b}" for a, b in zip(words, words[1:])]
    vec = [0.0] * dim
    for f in feats:
        h = int(hashlib.md5(f.encode()).hexdigest(), 16)
        vec[h % dim] += 1.0 if (h >> 64) & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def chunk_markdown(path: Path) -> list[dict]:
    """Split a guideline document on '## ' headings; each chunk keeps doc title + source."""
    text = path.read_text(encoding="utf-8")
    title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), path.stem)
    source = next((ln.split(":", 1)[1].strip() for ln in text.splitlines()
                   if ln.lower().startswith("source basis:")), "")
    topic = next((ln.split(":", 1)[1].strip() for ln in text.splitlines()
                  if ln.lower().startswith("topic:")), "")
    chunks = []
    for block in re.split(r"\n(?=## )", text):
        if not block.startswith("## "):
            continue
        heading, _, body = block.partition("\n")
        body = body.strip()
        if not body:
            continue
        section = heading[3:].strip()
        chunks.append({
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{path.name}#{section}")),
            "doc": path.name, "publisher": "Program protocol (synthetic)", "title": title, "section": section,
            "topic": topic, "source": source, "url": None, "page": None, "text": body,
        })
    return chunks


def load_corpus(corpus_dir: Path) -> list[dict]:
    """Passages produced by scripts/build_corpus.py (WHO, NHM India, PubMed)."""
    chunks = []
    for path in sorted(corpus_dir.glob("*.jsonl")):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    p = json.loads(line)
                    p["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"corpus:{p['id']}"))
                    chunks.append(p)
    return chunks


def _diversify(hits: list[dict], k: int, per_doc: int = 2) -> list[dict]:
    """Keep the ranking but allow at most `per_doc` passages from one document, and drop near-duplicates."""
    out, per, seen = [], {}, set()
    for h in hits:
        key = h["text"][:120]
        if key in seen or per.get(h["doc"], 0) >= per_doc:
            continue
        seen.add(key)
        per[h["doc"]] = per.get(h["doc"], 0) + 1
        out.append(h)
        if len(out) == k:
            break
    return out


class LocalEmbedder:
    """Free, offline embeddings: BAAI/bge-small-en-v1.5 via fastembed (ONNX, CPU). No API quota."""

    def __init__(self, model: str):
        from fastembed import TextEmbedding

        self.model_name = model
        self.model = TextEmbedding(model_name=model)
        self.name = "local-" + re.sub(r"[^a-z0-9]+", "-", model.split("/")[-1].lower()).strip("-")

    def docs(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self.model.passage_embed(texts, batch_size=64)]

    def query(self, text: str) -> list[float]:
        return next(iter(self.model.query_embed(text))).tolist()


class GeminiEmbedder:
    """Gemini embeddings. Free-tier quotas are low (~100 texts/min), so large corpora take a long time."""

    def __init__(self, llm: GeminiLLM, model: str):
        self.llm, self.name = llm, "gemini-" + model.replace("gemini-", "")

    def docs(self, texts: list[str]) -> list[list[float]]:
        return self.llm.embed(texts, task_type="RETRIEVAL_DOCUMENT")

    def query(self, text: str) -> list[float]:
        return self.llm.embed([text], task_type="RETRIEVAL_QUERY")[0]


def make_embedder(settings: Settings, llm: GeminiLLM):
    backend = settings.embed_backend
    if backend == "gemini":
        return GeminiEmbedder(llm, settings.gemini_embed_model) if llm.enabled else None
    if backend == "local":
        try:
            return LocalEmbedder(settings.local_embed_model)
        except Exception as exc:  # fastembed missing or model download failed
            log.warning("local embedding model unavailable (%s); using lexical index only", exc)
    return None


class GuidelineStore:
    def __init__(self, settings: Settings, llm: GeminiLLM):
        self.settings = settings
        self.llm = llm
        if settings.qdrant_url:
            self.client = QdrantClient(url=settings.qdrant_url)
        elif settings.qdrant_path == ":memory:":
            self.client = QdrantClient(location=":memory:")
        else:
            Path(settings.qdrant_path).mkdir(parents=True, exist_ok=True)
            self.client = QdrantClient(path=settings.qdrant_path)
        self.hash_collection = f"guidelines_hash_{HASH_DIM}"
        self.embedder = make_embedder(settings, llm)
        self.dense_collection = f"guidelines_{self.embedder.name}" if self.embedder else None

    # -- ingestion -------------------------------------------------------
    def _ensure(self, name: str, dim: int, recreate: bool) -> None:
        if recreate and self.client.collection_exists(name):
            self.client.delete_collection(name)
        if not self.client.collection_exists(name):
            self.client.create_collection(name, vectors_config=VectorParams(size=dim, distance=Distance.COSINE))

    def _upsert(self, name: str, chunks: list[dict], vectors: list[list[float]]) -> None:
        for i in range(0, len(chunks), 256):
            self.client.upsert(name, points=[PointStruct(id=c["id"], vector=v, payload=c)
                                             for c, v in zip(chunks[i:i + 256], vectors[i:i + 256])])

    def all_chunks(self) -> list[dict]:
        md = [c for p in sorted(Path(self.settings.guidelines_dir).glob("*.md")) for c in chunk_markdown(p)]
        return load_corpus(Path(self.settings.corpus_dir)) + md

    def ingest(self, recreate: bool = True) -> dict:
        chunks = self.all_chunks()
        if not chunks:
            raise RuntimeError("No passages found: run `python -m scripts.build_corpus` first")
        texts = [f"{c['title']} - {c['section']}\n{c['text']}" for c in chunks]

        self._ensure(self.hash_collection, HASH_DIM, recreate)
        self._upsert(self.hash_collection, chunks, [hash_embed(t) for t in texts])
        by_pub: dict[str, set] = {}
        for c in chunks:
            by_pub.setdefault(c.get("publisher", "?"), set()).add(c["doc"])
        result = {"chunks": len(chunks), "documents": sum(len(v) for v in by_pub.values()),
                  "by_publisher": {k: len(v) for k, v in by_pub.items()}, "dense": None}

        if self.embedder:
            try:
                started = time.time()
                vectors = self.embedder.docs(texts)
                self._ensure(self.dense_collection, len(vectors[0]), recreate)
                self._upsert(self.dense_collection, chunks, vectors)
                result["dense"] = f"{self.embedder.name} ({len(vectors[0])}d, {time.time() - started:.0f}s)"
            except LLMUnavailable as exc:
                log.warning("dense ingestion skipped (%s); lexical index only", exc)
        return result

    def ensure_ingested(self) -> None:
        expected = len(self.all_chunks())
        count = lambda name: self.client.count(name).count if self.client.collection_exists(name) else -1  # noqa: E731
        stale_hash = count(self.hash_collection) != expected
        stale_dense = bool(self.dense_collection) and count(self.dense_collection) != expected
        if stale_hash or stale_dense:
            log.info("Guideline index missing or stale - ingesting %d passages", expected)
            self.ingest()

    # -- retrieval -------------------------------------------------------
    def search(self, query: str, k: int = 5) -> list[dict]:
        hits, backend = None, "hash"
        if self.embedder and self.client.collection_exists(self.dense_collection):
            try:
                qv = self.embedder.query(query)
                hits = self.client.query_points(self.dense_collection, query=qv, limit=k * 4).points
                backend = self.embedder.name
            except LLMUnavailable:
                hits = None
        if hits is None:
            hits = self.client.query_points(self.hash_collection, query=hash_embed(query), limit=k * 4).points
        return _diversify([{**h.payload, "score": round(float(h.score), 4), "retriever": backend} for h in hits], k)

    def stats(self) -> dict:
        out = {}
        for name in filter(None, (self.dense_collection, self.hash_collection)):
            if self.client.collection_exists(name):
                out[name] = self.client.count(name).count
        return out
