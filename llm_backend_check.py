"""llm_backend_check.py - Standalone offline verification for llm_backend.py (zero API credits spent).

Run: .\\.venv\\Scripts\\python.exe llm_backend_check.py
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from types import SimpleNamespace as NS
from unittest.mock import patch

import brain
import llm_backend as lb
import tools


@contextmanager
def _fake_env(**overrides):
    keys = [
        "LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY", "LLM_FAST_MODEL", "LLM_SMART_MODEL",
        "LLM_FAST_EFFORT", "LLM_SMART_EFFORT", "LLM_VISION",
        "CURATOR_PROVIDER", "CURATOR_MODEL", "CURATOR_BASE_URL", "CURATOR_API_KEY", "CURATOR_EFFORT",
        "DICTATION_PROVIDER", "DICTATION_MODEL", "VISION_PROVIDER", "VISION_MODEL",
        "OPENAI_API_KEY",
    ]
    cleaned = {k: "" for k in keys}
    cleaned.update(overrides)
    with patch.dict(os.environ, cleaned, clear=False):
        yield


class _FakeCtxStream:
    def __init__(self, events):
        self._events = events

    def __enter__(self):
        return iter(self._events)

    def __exit__(self, *exc):
        return False


def test_configs() -> None:
    with _fake_env(OPENAI_API_KEY="sk-test"):
        cfg = lb.resolve_config("brain")
        assert cfg.provider == "openai" and cfg.is_configured
        assert cfg.fast_model == "gpt-6-luna" and cfg.smart_model == "gpt-6.1-terra"
        assert cfg.fast_effort == "medium" and cfg.smart_effort == "medium"
        assert cfg.label() == "gpt-6-luna (medium)"

    with _fake_env(LLM_PROVIDER="ollama", LLM_FAST_MODEL="qwen2.5:3b"):
        cfg = lb.resolve_config("brain")
        assert cfg.provider == "ollama" and cfg.is_configured
        assert cfg.base_url == lb.DEFAULT_OLLAMA_BASE_URL
        assert cfg.fast_model == "qwen2.5:3b" and cfg.smart_model == "qwen2.5:3b"
        assert cfg.fast_effort == "" and cfg.smart_effort == ""
        assert cfg.label() == "qwen2.5:3b (local)"
        assert brain.has_api_key() is True

    # Hybrid split: OpenAI main brain + free local Ollama curator & dictation
    with _fake_env(
        OPENAI_API_KEY="sk-test",
        LLM_PROVIDER="openai",
        CURATOR_PROVIDER="ollama",
        CURATOR_MODEL="llama3.2:3b",
        DICTATION_PROVIDER="ollama",
    ):
        b_cfg = lb.resolve_config("brain")
        c_cfg = lb.resolve_config("curator", default_fast_model="gpt-6-luna", default_fast_effort="low")
        d_cfg = lb.resolve_config("dictation", default_fast_model="gpt-6-luna", default_fast_effort="low")
        assert b_cfg.provider == "openai" and b_cfg.fast_model == "gpt-6-luna"
        assert c_cfg.provider == "ollama" and c_cfg.fast_model == "llama3.2:3b"
        assert d_cfg.provider == "ollama" and d_cfg.fast_model == lb.DEFAULT_OLLAMA_MODEL

    with _fake_env(LLM_PROVIDER="openai_compat", LLM_BASE_URL="http://127.0.0.1:1234/v1", LLM_FAST_MODEL="local-model"):
        cfg = lb.resolve_config("brain")
        assert cfg.provider == "openai_compat" and cfg.is_configured
        assert cfg.base_url == "http://127.0.0.1:1234/v1"
        assert cfg.label() == "local-model (openai_compat)"

    # OpenAI without key -> not configured (echo bot)
    with _fake_env(LLM_PROVIDER="openai", OPENAI_API_KEY=""):
        assert lb.resolve_config("brain").is_configured is False
        assert brain.has_api_key() is False


def test_tool_and_prompt_conversion() -> None:
    chat_tools = lb.convert_tools_to_chat(tools.SCHEMAS)
    names = [t["function"]["name"] for t in chat_tools]
    assert "web_search" not in names
    assert "list_windows" in names and "add_task" in names
    expected_local = sum(1 for s in tools.SCHEMAS if s.get("type") == "function")
    assert len(chat_tools) == expected_local

    assert "search the web" in tools.abilities(include_hosted=True)
    assert "search the web" in tools.abilities(include_hosted=False)
    oa_names = [s.get("name") or s.get("type") for s in tools.schemas_for(include_hosted=True)]
    loc_names = [s.get("name") or s.get("type") for s in tools.schemas_for(include_hosted=False)]
    assert "web_search" in oa_names and "search_web" not in oa_names
    assert "search_web" in loc_names and "web_search" not in loc_names
    assert "Search the web only when" in brain.build_instructions(include_hosted=True)
    assert "Search the web only when" in brain.build_instructions(include_hosted=False)

    msgs = lb.convert_messages_to_chat("SYS", [
        {"role": "developer", "content": "clock here"},
        {"role": "user", "content": [
            {"type": "input_text", "text": "what is this?"},
            {"type": "input_image", "image_url": "data:image/jpeg;base64,AAA", "detail": "high"},
        ]},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "list_windows", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "Brave"},
    ], supports_vision=True)
    assert msgs[0] == {"role": "system", "content": "SYS"}
    assert msgs[1] == {"role": "system", "content": "clock here"}
    assert msgs[2]["content"][1]["type"] == "image_url"
    assert msgs[3]["tool_calls"][0]["id"] == "c1"
    assert msgs[4]["tool_call_id"] == "c1"

    msgs_no_vis = lb.convert_messages_to_chat("SYS", [
        {"role": "user", "content": [
            {"type": "input_text", "text": "what is this?"},
            {"type": "input_image", "image_url": "data:image/jpeg;base64,AAA", "detail": "high"},
        ]},
    ], supports_vision=False)
    assert isinstance(msgs_no_vis[1]["content"], str) and "vision disabled" in msgs_no_vis[1]["content"]


def test_compat_stream_and_json_fallback() -> None:
    cfg = lb.BackendConfig(
        role="brain", provider="ollama", api_key="ollama",
        base_url="http://localhost:11434/v1", fast_model="qwen2.5:3b",
        smart_model="qwen2.5:3b", fast_effort="", smart_effort="", supports_vision=True,
    )
    backend = lb.OpenAICompatBackend(cfg)

    chunks = [
        NS(choices=[NS(delta=NS(content="One ", tool_calls=None))]),
        NS(choices=[NS(delta=NS(content="moment.", tool_calls=None))]),
        NS(choices=[NS(delta=NS(content=None, tool_calls=[
            NS(index=0, id="tc_1", function=NS(name="open_", arguments='{"app":')),
        ]))]),
        NS(choices=[NS(delta=NS(content=None, tool_calls=[
            NS(index=0, id=None, function=NS(name="app", arguments='"notepad"}')),
        ]))]),
    ]
    fake_client = NS(chat=NS(completions=NS(create=lambda **kw: _FakeCtxStream(chunks))))
    backend._client = fake_client

    seen: list[str] = []
    res = backend.stream_turn(
        instructions="SYS",
        input_items=[{"role": "developer", "content": "ctx"}, {"role": "user", "content": "open notepad"}],
        tools_schemas=tools.SCHEMAS,
        tool_choice="auto",
        model="qwen2.5:3b",
        on_delta=seen.append,
    )
    assert "".join(seen) == "One moment."
    assert res.text == "One moment."
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0].id == "tc_1"
    assert res.tool_calls[0].name == "open_app"
    assert json.loads(res.tool_calls[0].arguments) == {"app": "notepad"}
    assert res.replay_items[0]["role"] == "assistant"
    assert backend.format_tool_output("tc_1", "Opened Notepad.") == {
        "role": "tool", "tool_call_id": "tc_1", "content": "Opened Notepad."
    }

    # Test complete_json falling back from json_schema -> json_object + stripping code fence
    calls_seen = []

    def _fake_create(**kw):
        calls_seen.append(kw["response_format"]["type"])
        if kw["response_format"]["type"] == "json_schema":
            raise RuntimeError("json_schema unsupported")
        return NS(choices=[NS(message=NS(content='```json\n{"ops": []}\n```'))])

    backend._client = NS(chat=NS(completions=NS(create=_fake_create)))
    out = backend.complete_json(
        instructions="Rules",
        prompt="Test",
        schema_name="memory_ops",
        schema={"type": "object"},
    )
    assert calls_seen == ["json_schema", "json_object"]
    assert out == {"ops": []}


def test_openai_stream_and_drop_reasoning() -> None:
    cfg = lb.BackendConfig(
        role="brain", provider="openai", api_key="sk-test",
        base_url="", fast_model="gpt-6-luna", smart_model="gpt-6.1-terra",
        fast_effort="medium", smart_effort="medium", supports_vision=True,
    )
    backend = lb.OpenAIBackend(cfg)

    reasoning_item = NS(type="reasoning", id="r1")
    fn_item = NS(type="function_call", call_id="c1", name="list_schedule", arguments="{}")
    msg_item = NS(type="message", content=[NS(annotations=[
        NS(type="url_citation", url="https://example.com/a?utm_source=openai", title="Example")
    ])])
    events = [
        NS(type="response.output_item.added", item=NS(type="web_search_call")),
        NS(type="response.output_text.delta", delta="Checking now."),
        NS(type="response.completed", response=NS(output=[reasoning_item, fn_item, msg_item])),
    ]
    backend._client = NS(responses=NS(create=lambda **kw: _FakeCtxStream(events)))

    ws_fired = []
    deltas = []
    res = backend.stream_turn(
        instructions="SYS",
        input_items=[{"role": "user", "content": "hi"}],
        tools_schemas=tools.SCHEMAS,
        tool_choice="auto",
        model="gpt-6-luna",
        effort="medium",
        on_delta=deltas.append,
        on_web_search=lambda: ws_fired.append(True),
    )
    assert ws_fired == [True] and res.searched_web is True
    assert "".join(deltas) == "Checking now."
    assert res.sources == [{"title": "Example", "url": "https://example.com/a"}]
    assert len(res.tool_calls) == 1 and res.tool_calls[0].name == "list_schedule"
    assert len(res.replay_items) == 2
    assert len(backend.drop_reasoning(res.replay_items)) == 1
    assert backend.format_tool_output("c1", "ok") == {
        "type": "function_call_output", "call_id": "c1", "output": "ok"
    }


def test_sdk_stream_context_manager() -> None:
    from openai import Stream
    assert hasattr(Stream, "__enter__") and hasattr(Stream, "__exit__")


def test_local_search_and_provider_helpers() -> None:
    import tempfile
    from pathlib import Path
    from tools import local_search

    sample_html = """
    <table>
      <tr><td><a class="result-link" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdoc">Example Doc</a></td></tr>
      <tr><td class="result-snippet">A clean &amp; fast test snippet.</td></tr>
    </table>
    """
    parsed = local_search.parse_ddg_lite(sample_html)
    assert len(parsed) == 1
    assert parsed[0]["title"] == "Example Doc"
    assert parsed[0]["url"] == "https://example.com/doc"
    assert parsed[0]["snippet"] == "A clean & fast test snippet."

    # Test bot-check handling stops honestly instead of retrying/bypassing
    fake_resp = NS(status_code=200, text="<html>Please verify you are human captcha</html>", raise_for_status=lambda: None)
    with patch("tools.local_search.httpx.Client") as mock_cli:
        mock_cli.return_value.__enter__.return_value.post.return_value = fake_resp
        out = local_search.run("test query")
        assert "Search unavailable" in out and "new_tab_search" in out

    # Test apply_provider_selection atomic write + env update on a temp .env
    with tempfile.TemporaryDirectory() as tmp:
        env_file = Path(tmp) / ".env"
        env_file.write_text("# comment\nOPENAI_API_KEY=sk-keep\n", encoding="utf-8")
        with _fake_env(OPENAI_API_KEY="sk-keep"):
            cfg = lb.apply_provider_selection("ollama", model="qwen2.5:7b", env_path=env_file)
            assert cfg.provider == "ollama" and cfg.fast_model == "qwen2.5:7b"
            txt = env_file.read_text(encoding="utf-8")
            assert "# comment" in txt and "OPENAI_API_KEY=sk-keep" in txt
            assert "LLM_PROVIDER=ollama" in txt and "LLM_FAST_MODEL=qwen2.5:7b" in txt

            cfg2 = lb.apply_provider_selection("openai", env_path=env_file)
            assert cfg2.provider == "openai" and cfg2.fast_model == "gpt-6-luna"
            txt2 = env_file.read_text(encoding="utf-8")
            assert "LLM_PROVIDER=openai" in txt2 and "LLM_FAST_MODEL=" not in txt2

    # Smoke-test discover_local_models never raises when no server is running
    assert isinstance(lb.discover_local_models(timeout_s=0.15), list)


if __name__ == "__main__":
    test_configs()
    test_tool_and_prompt_conversion()
    test_compat_stream_and_json_fallback()
    test_openai_stream_and_drop_reasoning()
    test_sdk_stream_context_manager()
    test_local_search_and_provider_helpers()
    print("llm_backend_check: ALL CHECKS PASSED.")
