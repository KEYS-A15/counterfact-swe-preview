"""Provider-neutral structured model interface."""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from threading import Lock
from typing import Protocol


OLLAMA_API = "http://localhost:11434/api"
_ollama_start_lock = Lock()

PROVIDERS = {
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1/responses"),
    "openrouter": ("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1/responses"),
    "ollama": (None, f"{OLLAMA_API}/chat"),
}


def _ollama_ready() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA_API}/tags", timeout=0.5):
            return True
    except (urllib.error.URLError, TimeoutError):
        return False


def _start_local_ollama() -> None:
    with _ollama_start_lock:
        if _ollama_ready():
            return
        try:
            server = subprocess.Popen(
                ["ollama", "serve"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"},
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
            )
        except FileNotFoundError as exc:
            raise ValueError("Install Ollama and make sure the ollama command is on PATH.") from exc
        except OSError as exc:
            raise ValueError(f"Could not start Ollama: {exc}") from exc
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if _ollama_ready():
                return
            exit_code = server.poll()
            if exit_code is not None:
                raise ValueError(f"Ollama exited during startup ({exit_code}). Run ollama serve to see the error.")
            time.sleep(0.25)
        if server.poll() is None:
            server.kill()
            server.wait(timeout=1)
        raise ValueError("Ollama did not become ready within 15 seconds. Run ollama serve to check startup.")


class EmptyModelReplyError(ValueError):
    def __init__(self, provider: str, usage: dict[str, int], details: dict[str, object]):
        super().__init__(f"{provider} API response contained no message content")
        self.usage = usage
        self.details = details


@dataclass(frozen=True, slots=True)
class ModelReply:
    text: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    truncated: bool = False
    metadata: dict[str, object] = field(default_factory=dict)
    invalid_output_reason: str | None = None

    def __post_init__(self) -> None:
        if not self.text or not self.model:
            raise ValueError("Model replies require nonempty text and model")
        if any(type(value) is not int or value < 0 for value in self.usage.values()):
            raise ValueError("Model usage values must be nonnegative integers")
        object.__setattr__(self, "usage", dict(self.usage))
        object.__setattr__(self, "metadata", dict(self.metadata))


class ModelClient(Protocol):
    @property
    def identity(self) -> dict[str, object]: ...

    def generate(
        self,
        instructions: str,
        prompt: str,
        schema: dict[str, object],
        *,
        seed: int = 0,
        temperature: float = 0.0,
    ) -> ModelReply: ...


@dataclass(frozen=True, slots=True)
class ProviderModel:
    provider: str
    name: str
    max_output_tokens: int | None = None

    def __post_init__(self) -> None:
        if self.provider not in PROVIDERS:
            raise ValueError(f"Unknown model provider: {self.provider}")
        if not self.name:
            raise ValueError("Model name must be nonempty")
        if self.max_output_tokens is not None and self.max_output_tokens < 1:
            raise ValueError("max_output_tokens must be positive")

    @property
    def identity(self) -> dict[str, object]:
        identity: dict[str, object] = {"provider": self.provider, "model": self.name}
        if self.max_output_tokens is not None:
            identity["max_output_tokens"] = self.max_output_tokens
        return identity

    def generate(
        self,
        instructions: str,
        prompt: str,
        schema: dict[str, object],
        *,
        seed: int = 0,
        temperature: float = 0.0,
    ) -> ModelReply:
        key_name, url = PROVIDERS[self.provider]
        api_key = os.environ.get(key_name or "")
        if key_name and not api_key:
            raise ValueError(f"{key_name} is required for the {self.provider} model")
        if self.provider == "ollama":
            payload: dict[str, object] = {
                "model": self.name,
                "messages": [
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": prompt},
                ],
                "format": schema,
                "options": {"num_ctx": 32768, "seed": seed, "temperature": temperature},
                "stream": False,
            }
            if self.name.lower().startswith("gpt-oss"):
                payload["think"] = "low"
            if self.max_output_tokens is not None:
                payload["options"]["num_predict"] = self.max_output_tokens
        else:
            payload = {
                "model": self.name,
                "instructions": instructions,
                "input": prompt,
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": "impact_prediction",
                        "strict": True,
                        "schema": schema,
                    }
                },
                "store": False,
            }
            if self.provider == "openrouter":
                payload["provider"] = {"require_parameters": True}
            if self.max_output_tokens is not None:
                payload["max_output_tokens"] = self.max_output_tokens
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(
            url, data=json.dumps(payload).encode(), headers=headers, method="POST",
        )
        try:
            for attempt in range(2):
                try:
                    with urllib.request.urlopen(
                        request, timeout=600 if self.provider == "ollama" else 60,
                    ) as response:
                        result = json.load(response)
                except urllib.error.URLError as exc:
                    refused = (
                        isinstance(exc.reason, ConnectionRefusedError)
                        or getattr(exc.reason, "winerror", None) == 10061
                    )
                    if self.provider != "ollama" or attempt or not refused:
                        raise
                    _start_local_ollama()
                else:
                    break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:1000]
            if api_key:
                detail = detail.replace(api_key, "[REDACTED]")
            raise ValueError(
                f"{self.provider} API request failed ({exc.code}): {detail}"
            ) from exc
        except urllib.error.URLError as exc:
            raise ValueError(f"{self.provider} API request failed: {exc.reason}") from exc
        except TimeoutError as exc:
            raise ValueError(f"{self.provider} API request timed out") from exc
        if not isinstance(result, dict):
            raise ValueError(f"{self.provider} API returned an invalid response")
        return self._normalize(result)

    def _normalize(self, result: dict[str, object]) -> ModelReply:
        if self.provider == "ollama":
            message = result.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            reason = result.get("done_reason")
            if not isinstance(content, str) or not content.strip():
                reported = {"input_tokens": result.get("prompt_eval_count"),
                            "output_tokens": result.get("eval_count")}
                usage = {key: value for key, value in reported.items() if type(value) is int and value >= 0}
                if len(usage) == 2:
                    usage["total_tokens"] = sum(usage.values())
                thinking = message.get("thinking") if isinstance(message, dict) else None
                details = {"done_reason": reason if isinstance(reason, str) else None,
                           "has_thinking": isinstance(thinking, str) and bool(thinking.strip())}
                raise EmptyModelReplyError(self.provider, usage, details)
            input_tokens = result.get("prompt_eval_count", 0)
            output_tokens = result.get("eval_count", 0)
            usage = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
            }
            metadata = {"done_reason": reason} if reason is not None else {}
            return ModelReply(
                content,
                str(result.get("model") or self.name),
                usage,
                truncated=reason == "length",
                metadata=metadata,
            )

        text = None
        output = result.get("output")
        if isinstance(output, list):
            for item in output:
                if not isinstance(item, dict) or not isinstance(item.get("content"), list):
                    continue
                for content in item["content"]:
                    if isinstance(content, dict) and content.get("type") == "output_text":
                        text = content.get("text")
                        break
                if text is not None:
                    break
        if not isinstance(text, str) or not text:
            raise ValueError(f"{self.provider} API response contained no output text")
        usage = result.get("usage", {})
        if not isinstance(usage, dict):
            raise ValueError(f"{self.provider} API response contained invalid usage")
        usage = {key: value for key, value in usage.items() if type(value) is int}
        metadata = {
            key: result[key]
            for key in ("status", "incomplete_details")
            if key in result
        }
        return ModelReply(
            text,
            str(result.get("model") or self.name),
            usage,
            truncated=result.get("status") == "incomplete",
            metadata=metadata,
        )
