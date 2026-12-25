"""Text embeddings for semantic search (multilingual: English, Hindi, Hinglish).

An embedder turns text into a vector; similar meanings give nearby vectors.
Anything with `name`, `embed_documents(texts)` and `embed_query(text)` works,
so the model can be swapped (tests use a small fake one).

The model is set by EMBEDDING_MODEL in .env and must be one FastEmbed supports
(`TextEmbedding.list_supported_models()`). Changing it rebuilds the index.
"""
import os
from pathlib import Path

from backend.core.config import BASE_DIR

DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
# FASTEMBED_CACHE_PATH overrides it (the Docker image keeps models in a volume).
MODEL_CACHE_DIR = Path(os.getenv("FASTEMBED_CACHE_PATH") or BASE_DIR / ".cache" / "fastembed")

# Some model families are trained with prefixes that mark queries and passages.
PREFIXES = {
    "intfloat/multilingual-e5": ("query: ", "passage: "),
}


class FastEmbedModel:
    """A FastEmbed (ONNX, CPU) embedding model, downloaded once into .cache/fastembed."""

    def __init__(self, model_name: str = None):
        # Windows without Developer Mode can't make symlinks; the download still works.
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        from fastembed import TextEmbedding
        self.name = model_name or os.getenv("EMBEDDING_MODEL", "").strip() or DEFAULT_MODEL
        self._query_prefix, self._passage_prefix = next(
            (p for family, p in PREFIXES.items() if self.name.startswith(family)), ("", ""))
        # Cached in the project (.cache/ is git-ignored) so it survives temp-folder cleanups.
        self._model = TextEmbedding(model_name=self.name, cache_dir=str(MODEL_CACHE_DIR))

    def embed_documents(self, texts):
        return [v.tolist() for v in self._model.embed([self._passage_prefix + t for t in texts])]

    def embed_query(self, text):
        return next(iter(self._model.embed([self._query_prefix + text]))).tolist()
