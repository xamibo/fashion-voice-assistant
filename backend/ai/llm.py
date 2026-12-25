"""Thin wrapper around the Google Gemini API (google-genai SDK).

Everything that talks to Gemini goes through this module, so the rest of the
app never handles API keys or SDK errors directly.
"""
import logging
import os

from backend.core.config import GEMINI_MODEL

log = logging.getLogger(__name__)
REQUEST_TIMEOUT_MS = 30_000

_client = None


class LLMUnavailable(Exception):
    """Gemini cannot be used right now (no key, network error, API error)."""


def is_configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def _get_client():
    global _client
    if not is_configured():
        raise LLMUnavailable("GEMINI_API_KEY is not set in .env.")
    if _client is None:
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise LLMUnavailable("Install the google-genai package.") from exc
        _client = genai.Client(
            api_key=os.getenv("GEMINI_API_KEY").strip(),
            http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
        )
    return _client


def generate(contents, system_instruction: str, function_declarations=None):
    """One Gemini call. Returns the SDK's GenerateContentResponse.

    Tool calls are never executed automatically: the caller (backend/agent.py)
    decides what runs, so the model cannot act outside the tools we give it.
    """
    from google.genai import types

    client = _get_client()
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        tools=[types.Tool(function_declarations=function_declarations)] if function_declarations else None,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    try:
        return client.models.generate_content(model=GEMINI_MODEL, contents=contents, config=config)
    except Exception as exc:
        # Log the type and message only; never the request (it holds customer text).
        log.warning(f"Gemini request failed ({type(exc).__name__}): {exc}")
        raise LLMUnavailable("The Gemini API request failed.") from exc
