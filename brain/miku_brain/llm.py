"""OpenAI-compatible streaming LLM client with sentence chunking for low-latency Kokoro TTS."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator

import httpx

from .config import LLMConfig, LLMProfile

logger = logging.getLogger("miku_brain.llm")

_MARKDOWN_CODE_FENCE = re.compile(r"```[\s\S]*?```")
_MARKDOWN_INLINE = re.compile(r"[`*_~#]+")
_MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_SENTENCE_BOUNDARY = re.compile(r"^(.*?[.!?。！？\n]+)(\s+|$)", re.DOTALL)


def clean_text_for_speech(text: str) -> str:
    """Strip markdown syntax so Kokoro reads naturally without pronouncing punctuation."""
    text = _MARKDOWN_CODE_FENCE.sub(" bloque de código ", text)
    text = _MARKDOWN_LINK.sub(r"\1", text)
    text = _MARKDOWN_INLINE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


class SentenceAccumulator:
    """Incrementally extracts speakable sentences from an LLM token stream."""

    def __init__(self, min_chars: int = 18, soft_comma_limit: int = 110) -> None:
        self._buf: str = ""
        self._min_chars = min_chars
        self._soft_comma_limit = soft_comma_limit

    def push(self, token: str) -> list[str]:
        self._buf += token
        emitted: list[str] = []

        while True:
            match = _SENTENCE_BOUNDARY.match(self._buf)
            if match:
                candidate = match.group(1).strip()
                rest = self._buf[match.end() :]
                if len(candidate) >= self._min_chars or "\n" in match.group(1):
                    cleaned = clean_text_for_speech(candidate)
                    if cleaned:
                        emitted.append(cleaned)
                    self._buf = rest
                    continue
                else:
                    # Short abbreviation or exclamations like "Sí." — wait if more text is coming
                    if len(rest) > 0:
                        cleaned = clean_text_for_speech(candidate)
                        if cleaned:
                            emitted.append(cleaned)
                        self._buf = rest
                        continue
            # Soft split on comma/colon/semicolon for long clauses to keep latency tiny
            if len(self._buf) >= self._soft_comma_limit:
                split_idx = max(
                    self._buf.rfind(", "),
                    self._buf.rfind("; "),
                    self._buf.rfind(": "),
                )
                if split_idx >= self._min_chars:
                    chunk = clean_text_for_speech(self._buf[: split_idx + 1])
                    if chunk:
                        emitted.append(chunk)
                    self._buf = self._buf[split_idx + 2 :]
                    continue
            break

        return emitted

    def flush(self) -> str:
        remaining = clean_text_for_speech(self._buf)
        self._buf = ""
        return remaining


class LLMClient:
    """Async OpenAI-compatible LLM client (Ollama, llama.cpp, vLLM, LM Studio, custom PC)."""

    def __init__(self, config: LLMConfig) -> None:
        self.cfg = config
        self._histories: dict[str, list[dict[str, str]]] = {}

    def get_history(self, session_id: str) -> list[dict[str, str]]:
        return self._histories.setdefault(session_id, [])

    def clear_history(self, session_id: str) -> None:
        self._histories[session_id] = []

    def _trim_history(self, session_id: str) -> None:
        max_msgs = self.cfg.max_history_turns * 2
        hist = self.get_history(session_id)
        if len(hist) > max_msgs:
            self._histories[session_id] = hist[-max_msgs:]

    async def test_connection(
        self,
        profile: LLMProfile | None = None,
    ) -> dict:
        prof = profile or self.cfg.get_active_profile()
        url = f"{prof.base_url.rstrip('/')}/models"
        headers = {"Authorization": f"Bearer {prof.api_key}"} if prof.api_key else {}
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(url, headers=headers)
                resp.raise_for_status()
                payload = resp.json()
                models = [m.get("id", "") for m in payload.get("data", []) if isinstance(m, dict)]
                return {
                    "ok": True,
                    "base_url": prof.base_url,
                    "configured_model": prof.model,
                    "available_models": models,
                }
        except Exception as exc:
            return {
                "ok": False,
                "base_url": prof.base_url,
                "configured_model": prof.model,
                "error": str(exc),
                "available_models": [],
            }

    async def stream_reply(
        self,
        session_id: str,
        user_text: str,
        profile: LLMProfile | None = None,
    ) -> AsyncIterator[str]:
        """Yield incremental text tokens from the configured AI server."""
        prof = profile or self.cfg.get_active_profile()
        history = self.get_history(session_id)
        messages = [
            {"role": "system", "content": self.cfg.system_prompt},
            *history,
            {"role": "user", "content": user_text},
        ]

        url = f"{prof.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {prof.api_key}",
        }
        body = {
            "model": prof.model,
            "messages": messages,
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
            "stream": True,
        }

        collected: list[str] = []
        async with httpx.AsyncClient(timeout=self.cfg.timeout_seconds) as client:
            async with client.stream("POST", url, headers=headers, json=body) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    if line.startswith("data:"):
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        token = delta.get("content")
                        if token:
                            collected.append(token)
                            yield token

        full_reply = "".join(collected).strip()
        if full_reply:
            history.append({"role": "user", "content": user_text})
            history.append({"role": "assistant", "content": full_reply})
            self._trim_history(session_id)
