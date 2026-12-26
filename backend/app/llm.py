"""Thin wrapper around the Gemini API (google-genai SDK).

Every method raises LLMUnavailable when no key is configured or a call fails, so
callers can fall back to deterministic behaviour instead of crashing.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable

from .config import Settings

log = logging.getLogger("maternal.llm")


class LLMUnavailable(RuntimeError):
    pass


def _rate_limited(exc: Exception) -> bool:
    text = str(exc)
    return "429" in text or "RESOURCE_EXHAUSTED" in text or "503" in text or "UNAVAILABLE" in text


def _with_retry(fn, what: str, tries: int = 4):
    """Free-tier friendly: back off on 429/503 instead of failing the whole assessment."""
    import time

    for attempt in range(tries):
        try:
            return fn()
        except Exception as exc:
            if not _rate_limited(exc) or attempt == tries - 1:
                log.warning("Gemini %s failed: %s", what, str(exc)[:300])
                raise LLMUnavailable(str(exc)) from exc
            wait = 20 * (attempt + 1)
            log.info("Gemini %s rate-limited; retrying in %ss", what, wait)
            time.sleep(wait)


class GeminiLLM:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = None
        self.types = None
        if settings.gemini_api_key:
            from google import genai
            from google.genai import types

            self.client = genai.Client(api_key=settings.gemini_api_key)
            self.types = types

    @property
    def enabled(self) -> bool:
        return self.client is not None

    def _require(self):
        if not self.enabled:
            raise LLMUnavailable("GEMINI_API_KEY not configured")

    # -- embeddings ------------------------------------------------------
    def embed(self, texts: list[str], task_type: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
        self._require()
        import time

        vectors: list[list[float]] = []
        for i in range(0, len(texts), 50):  # batch to stay within request limits
            for attempt in range(5):
                try:
                    resp = self.client.models.embed_content(
                        model=self.settings.gemini_embed_model,
                        contents=texts[i:i + 50],
                        config=self.types.EmbedContentConfig(
                            task_type=task_type, output_dimensionality=self.settings.embed_dim),
                    )
                    vectors.extend(list(e.values) for e in resp.embeddings)
                    break
                except Exception as exc:  # network / quota / auth
                    rate_limited = "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc)
                    if not rate_limited or attempt == 4:
                        log.warning("Gemini embedding failed: %s", exc)
                        raise LLMUnavailable(str(exc)) from exc
                    time.sleep(15 * (attempt + 1))  # free-tier rate limit: back off and retry
            if len(texts) > 50:
                time.sleep(1.0)
        return vectors

    # -- generation ------------------------------------------------------
    def run_agent(self, system: str, prompt: str, tools: list[Callable[..., Any]], max_calls: int = 6) -> str:
        """Let Gemini plan and call the given Python tools (automatic function calling)."""
        self._require()
        t = self.types
        resp = _with_retry(lambda: self.client.models.generate_content(
            model=self.settings.gemini_model,
            contents=prompt,
            config=t.GenerateContentConfig(
                system_instruction=system,
                temperature=0.2,
                tools=tools,
                automatic_function_calling=t.AutomaticFunctionCallingConfig(maximum_remote_calls=max_calls),
            ),
        ), "agent call")
        return resp.text or ""

    def generate_json(self, system: str, prompt: str, schema: type) -> dict:
        """Structured output validated against a Pydantic model."""
        self._require()
        t = self.types
        resp = _with_retry(lambda: self.client.models.generate_content(
            model=self.settings.gemini_model,
            contents=prompt,
            config=t.GenerateContentConfig(
                system_instruction=system,
                temperature=0.1,
                response_mime_type="application/json",
                response_schema=schema,
            ),
        ), "structured call")
        try:
            if resp.parsed is not None:
                parsed = resp.parsed
                return parsed.model_dump() if hasattr(parsed, "model_dump") else dict(parsed)
            return schema.model_validate(json.loads(resp.text)).model_dump()
        except Exception as exc:
            log.warning("Gemini structured output invalid: %s", exc)
            raise LLMUnavailable(str(exc)) from exc

    def generate_text(self, system: str, prompt: str, temperature: float = 0.3) -> str:
        self._require()
        resp = _with_retry(lambda: self.client.models.generate_content(
            model=self.settings.gemini_model,
            contents=prompt,
            config=self.types.GenerateContentConfig(system_instruction=system, temperature=temperature),
        ), "text call")
        return (resp.text or "").strip()
