from __future__ import annotations

import json
import os
from io import BytesIO
from urllib.error import HTTPError, URLError
from unittest.mock import patch

import pytest

from counterfact.model import EmptyModelReplyError, ModelReply, ProviderModel


SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


def test_model_reply_requires_text_model_and_nonnegative_integer_usage() -> None:
    assert ModelReply("{}", "test", {"total_tokens": 3}).usage == {"total_tokens": 3}
    with pytest.raises(ValueError, match="nonnegative integer"):
        ModelReply("{}", "test", {"total_tokens": -1})
    with pytest.raises(ValueError, match="nonnegative integer"):
        ModelReply("{}", "test", {"total_tokens": True})
    with pytest.raises(ValueError, match="nonempty"):
        ModelReply("", "test")


def test_ollama_model_sends_schema_and_normalizes_reply():
    raw = {
        "model": "gpt-oss:20b-q4",
        "message": {"content": "{}"},
        "prompt_eval_count": 10,
        "eval_count": 4,
        "done_reason": "length",
    }
    with patch("counterfact.model.urllib.request.urlopen", return_value=BytesIO(json.dumps(raw).encode())) as urlopen:
        reply = ProviderModel("ollama", "gpt-oss:20b", max_output_tokens=2048).generate(
            "system", "prompt", SCHEMA, seed=7, temperature=0.2,
        )

    request = urlopen.call_args.args[0]
    payload = json.loads(request.data)
    assert request.full_url == "http://localhost:11434/api/chat"
    assert payload["messages"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "prompt"},
    ]
    assert payload["format"] == SCHEMA
    assert payload["options"] == {"num_ctx": 32768, "seed": 7, "temperature": 0.2, "num_predict": 2048}
    assert payload["think"] == "low"
    assert reply == ModelReply(
        "{}", "gpt-oss:20b-q4",
        {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14},
        truncated=True, metadata={"done_reason": "length"},
    )


def test_ollama_connection_refusal_starts_local_server_then_retries():
    refused = URLError(ConnectionRefusedError("Ollama is stopped"))
    response = BytesIO(b'{"model":"test","message":{"content":"{}"}}')
    with patch("counterfact.model.urllib.request.urlopen", side_effect=[
        refused, refused, refused, BytesIO(b'{"models":[]}'), response,
    ]) as urlopen, patch("counterfact.model.subprocess.Popen") as start, patch("counterfact.model.time.sleep"):
        start.return_value.poll.return_value = None
        reply = ProviderModel("ollama", "test").generate("system", "prompt", SCHEMA)
    assert reply.text == "{}"
    start.assert_called_once()
    assert start.call_args.args[0] == ["ollama", "serve"]
    assert start.call_args.kwargs["env"]["OLLAMA_HOST"] == "127.0.0.1:11434"
    requests = [call.args[0] for call in urlopen.call_args_list]
    assert requests[0] is requests[-1]
    assert requests[1:-1] == ["http://localhost:11434/api/tags"] * 3


def test_ollama_missing_executable_reports_how_to_continue():
    refused = URLError(ConnectionRefusedError("Ollama is stopped"))
    with patch("counterfact.model.urllib.request.urlopen", side_effect=refused), patch(
        "counterfact.model.subprocess.Popen", side_effect=FileNotFoundError,
    ), pytest.raises(ValueError, match="Install Ollama.*PATH"):
        ProviderModel("ollama", "test").generate("system", "prompt", SCHEMA)


def test_ollama_startup_timeout_stops_its_child():
    refused = URLError(ConnectionRefusedError("Ollama is stopped"))
    with patch("counterfact.model.urllib.request.urlopen", side_effect=refused), patch(
        "counterfact.model.subprocess.Popen",
    ) as start, patch("counterfact.model.time.monotonic", side_effect=[0, 0, 15]), patch(
        "counterfact.model.time.sleep",
    ), pytest.raises(ValueError, match="did not become ready"):
        start.return_value.poll.return_value = None
        ProviderModel("ollama", "test").generate("system", "prompt", SCHEMA)
    start.return_value.kill.assert_called_once()
    start.return_value.wait.assert_called_once()


def test_ollama_http_error_does_not_launch_or_retry():
    error = HTTPError("http://localhost:11434/api/chat", 404, "Not Found", {}, BytesIO(b"model not found"))
    with patch("counterfact.model.urllib.request.urlopen", side_effect=error) as urlopen, patch(
        "counterfact.model.subprocess.Popen",
    ) as start, pytest.raises(ValueError, match="model not found"):
        ProviderModel("ollama", "test").generate("system", "prompt", SCHEMA)
    start.assert_not_called()
    urlopen.assert_called_once()


def test_openai_model_sends_schema_and_normalizes_reply():
    raw = {
        "model": "resolved-model",
        "status": "incomplete",
        "output": [{"content": [{"type": "output_text", "text": "{}"}]}],
        "usage": {
            "input_tokens": 8,
            "output_tokens": 3,
            "total_tokens": 11,
            "input_tokens_details": {"cached_tokens": 2},
        },
        "incomplete_details": {"reason": "max_output_tokens"},
    }
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-secret"}), patch(
        "counterfact.model.urllib.request.urlopen", return_value=BytesIO(json.dumps(raw).encode()),
    ) as urlopen:
        reply = ProviderModel("openai", "requested-model").generate("system", "prompt", SCHEMA)

    request = urlopen.call_args.args[0]
    payload = json.loads(request.data)
    assert request.full_url == "https://api.openai.com/v1/responses"
    assert request.get_header("Authorization") == "Bearer test-secret"
    assert payload == {
        "model": "requested-model",
        "instructions": "system",
        "input": "prompt",
        "text": {"format": {"type": "json_schema", "name": "impact_prediction",
                            "strict": True, "schema": SCHEMA}},
        "store": False,
    }
    assert reply == ModelReply(
        "{}", "resolved-model", {"input_tokens": 8, "output_tokens": 3, "total_tokens": 11},
        truncated=True, metadata={"status": "incomplete",
                                  "incomplete_details": {"reason": "max_output_tokens"}},
    )


def test_openrouter_requires_structured_parameters():
    raw = {"model": "test", "output": [{"content": [{"type": "output_text", "text": "{}"}]}]}
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-secret"}), patch(
        "counterfact.model.urllib.request.urlopen", return_value=BytesIO(json.dumps(raw).encode()),
    ) as urlopen:
        ProviderModel("openrouter", "test", max_output_tokens=2048).generate("system", "prompt", SCHEMA)

    payload = json.loads(urlopen.call_args.args[0].data)
    assert payload["provider"] == {"require_parameters": True}
    assert payload["max_output_tokens"] == 2048


def test_provider_model_rejects_unknown_provider_and_missing_key():
    with pytest.raises(ValueError, match="Unknown model provider"):
        ProviderModel("unknown", "test")
    with patch.dict(os.environ, {}, clear=True), pytest.raises(ValueError, match="OPENAI_API_KEY"):
        ProviderModel("openai", "test").generate("system", "prompt", SCHEMA)


def test_provider_model_rejects_empty_content():
    raw = {"model": "test", "message": {"content": ""}}
    with patch("counterfact.model.urllib.request.urlopen", return_value=BytesIO(json.dumps(raw).encode())):
        with pytest.raises(EmptyModelReplyError, match="no message content") as raised:
            ProviderModel("ollama", "test").generate("system", "prompt", SCHEMA)
    assert raised.value.usage == {}
    assert raised.value.details == {"done_reason": None, "has_thinking": False}


def test_provider_model_redacts_key_from_http_error():
    key = "do-not-leak"
    error = HTTPError("https://api.openai.com/v1/responses", 401, "Unauthorized", {},
                      BytesIO(f'{{"error":"bad key {key}"}}'.encode()))
    with patch.dict(os.environ, {"OPENAI_API_KEY": key}), patch(
        "counterfact.model.urllib.request.urlopen", side_effect=error,
    ), pytest.raises(ValueError) as raised:
        ProviderModel("openai", "test").generate("system", "prompt", SCHEMA)

    assert key not in str(raised.value)
    assert "[REDACTED]" in str(raised.value)
