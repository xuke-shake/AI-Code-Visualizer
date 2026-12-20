from __future__ import annotations

import sys
import types

import pytest
from pydantic import ValidationError

from app.agents.llm_provider import LLMProvider, ModelTimeoutError
from app.agents.orchestrator import AgentOrchestrator
from app.core.config import Settings


def test_llm_settings_normalise_modes_and_bound_context():
    assert Settings(llm_enabled=True).llm_enabled == "model"
    assert Settings(llm_enabled=False).llm_enabled == "off"
    assert Settings(llm_enabled="rule").llm_model_enabled is False
    assert Settings(llm_enabled="auto", llm_api_key="key").llm_model_enabled is True
    assert Settings(llm_enabled="model").llm_model_enabled is False

    with pytest.raises(ValidationError):
        Settings(llm_max_context_chars=999)
    with pytest.raises(ValidationError):
        Settings(llm_timeout_seconds=0)
    with pytest.raises(ValidationError):
        Settings(llm_enabled="unexpected")


def test_non_development_rejects_placeholder_secret_and_disables_debug():
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(app_env="production", debug=True, secret_key="change-me-in-production")

    settings = Settings(app_env="production", debug=True, secret_key="x" * 48)
    assert settings.debug is False


@pytest.mark.parametrize("api_format", ["chat_completions","responses"])
def test_provider_uses_settings_for_client_and_request_options(monkeypatch, api_format):
    calls = {}

    class SDKTimeout(Exception):
        pass

    class FakeCompletions:
        def create(self, **kwargs):
            calls["request"] = kwargs
            if api_format=="responses":
                assert kwargs["store"] is False and "input" in kwargs
                return types.SimpleNamespace(output_text="flowchart TD")
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="flowchart TD"))]
            )

    class FakeOpenAI:
        def __init__(self, **kwargs):
            calls["client"] = kwargs
            if api_format=="responses":
                self.responses = FakeCompletions()
            else:
                self.chat = types.SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=FakeOpenAI, APITimeoutError=SDKTimeout))
    settings = Settings(
        llm_enabled="model",
        llm_api_key="test-api-key", llm_api_format=api_format,
        llm_base_url="https://example.test/",
        llm_model="test-model",
        llm_timeout_seconds=17,
        llm_max_output_tokens=321,
    )
    provider = LLMProvider(settings=settings)
    assert calls["client"] == {"api_key": "test-api-key", "base_url": "https://example.test", "timeout": 17, "max_retries": 0}

    assert provider.chat("system", "user").content == "flowchart TD"
    assert calls["request"]["model"] == "test-model"
    assert calls["request"]["max_tokens" if api_format=="chat_completions" else "max_output_tokens"] == 321
    assert calls["request"]["timeout"] == 17

    def timeout(**kwargs):
        raise SDKTimeout("connection detail")

    monkeypatch.setattr(FakeCompletions, "create", staticmethod(timeout))
    with pytest.raises(ModelTimeoutError):
        provider.chat("system", "user")


def test_orchestrator_reads_settings_without_debug_output(capsys):
    settings = Settings(llm_enabled="rule", llm_max_context_chars=2345)
    orchestrator = AgentOrchestrator(settings=settings)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert orchestrator.llm_enabled is False
    assert orchestrator.max_context_chars == 2345


def test_provider_sends_openai_responses_and_reads_usage(monkeypatch):
    import json

    import httpx
    import openai

    def reply(request: httpx.Request):
        assert request.url.path == "/v1/responses"
        assert request.headers["authorization"] == "Bearer fixture-key"
        body = json.loads(request.content)
        assert body["model"] == "fixture-model"
        assert body["input"] == [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "user prompt"},
        ]
        assert body["max_output_tokens"] == 321
        assert body["store"] is False
        return httpx.Response(200, json={
            "id": "resp_fixture",
            "object": "response",
            "created_at": 0,
            "model": "fixture-model",
            "status": "completed",
            "output": [{
                "type": "message", "id": "msg_fixture", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "annotations": [], "text": " code answer "}],
            }],
            "usage": {"input_tokens": 8, "output_tokens": 13, "total_tokens": 21},
        })

    client_factory = openai.OpenAI
    transport = httpx.MockTransport(reply)
    monkeypatch.setattr(
        openai, "OpenAI", lambda **kwargs: client_factory(http_client=httpx.Client(transport=transport), **kwargs),
    )
    provider = LLMProvider(settings=Settings(
        llm_api_format="responses",
        llm_api_key="fixture-key",
        llm_base_url="https://gateway.example/v1",
        llm_model="fixture-model",
        llm_max_output_tokens=321,
    ))
    try:
        result = provider.chat("system prompt", "user prompt")
        assert (result.content, result.prompt_tokens, result.completion_tokens) == ("code answer", 8, 13)
    finally:
        provider.close()


def test_diagram_model_timeout_is_reported_separately(monkeypatch):
    from app.agents import llm_provider

    class TimedOutProvider:
        def __init__(self, **kwargs):
            pass

        def chat(self, **kwargs):
            raise ModelTimeoutError("private transport details")

    monkeypatch.setattr(llm_provider, "LLMProvider", TimedOutProvider)
    orchestrator = AgentOrchestrator(Settings(llm_api_key="fixture-key", llm_timeout_seconds=90))
    code, error = orchestrator._try_llm_mermaid(
        project_name="demo", prompt="生成流程图", diagram_type="flowchart",
        code_context="def demo(): return 1", node_hints="", baseline_mermaid="flowchart TD",
    )
    assert code is None
    assert error == "模型调用超时"
    assert orchestrator._public_llm_error(error) == "模型调用超时（单次等待上限 90 秒）"
