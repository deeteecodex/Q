"""llm_backend.py - Swappable LLM engine behind Q's brain, memory curator, dictation editor, and vision.

Two backends share one minimal interface:
  - OpenAIBackend       OpenAI Responses API (keeps prompt caching, reasoning effort, hosted web_search, citations)
  - OpenAICompatBackend Any Chat Completions endpoint (Ollama, LM Studio, vLLM, Groq, OpenRouter, llama.cpp server)

All config comes from .env (default stays 100% OpenAI so nothing changes until I opt in):
  LLM_PROVIDER=openai            # openai | ollama | openai_compat
  LLM_BASE_URL=                  # default for ollama: http://localhost:11434/v1
  LLM_API_KEY=                   # optional; falls back to OPENAI_API_KEY (or "ollama" when local)
  LLM_FAST_MODEL=                # default: gpt-6-luna (openai) | llama3.2:3b (ollama)
  LLM_SMART_MODEL=               # default: gpt-6.1-terra (openai) | LLM_FAST_MODEL (compat)
  LLM_FAST_EFFORT=               # default: medium (openai only)
  LLM_SMART_EFFORT=              # default: medium (openai only)
  LLM_VISION=                    # optional true/false (defaults true)

Independent per-module overrides let me keep OpenAI for the smart main brain while offloading tiny
background jobs to a free local model (or vice versa):
  CURATOR_PROVIDER / CURATOR_MODEL / CURATOR_BASE_URL / CURATOR_API_KEY / CURATOR_EFFORT
  DICTATION_PROVIDER / DICTATION_MODEL / DICTATION_BASE_URL / DICTATION_API_KEY / DICTATION_EFFORT
  VISION_PROVIDER / VISION_MODEL / VISION_BASE_URL / VISION_API_KEY / VISION_EFFORT
"""

from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv
from openai import OpenAI

from speech_clean import citations

load_dotenv(Path(__file__).parent / ".env")

DEFAULT_OPENAI_FAST = "gpt-6-luna"
DEFAULT_OPENAI_SMART = "gpt-6.1-terra"
DEFAULT_OPENAI_FAST_EFFORT = "medium"
DEFAULT_OPENAI_SMART_EFFORT = "medium"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434/v1"
DEFAULT_OLLAMA_MODEL = "llama3.2:3b"

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _normalize_provider(raw: str) -> str:
    p = (raw or "openai").strip().lower().replace("-", "_")
    if p in ("ollama", "local"):
        return "ollama"
    if p in ("openai_compat", "compat", "lmstudio", "lm_studio", "vllm", "openrouter", "groq", "llamacpp"):
        return "openai_compat"
    return "openai"


def _strip_json_fence(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("```"):
        s = _FENCE_RE.sub("", s).strip()
    return s


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class StreamResult:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    replay_items: list[Any] = field(default_factory=list)
    searched_web: bool = False


@dataclass(frozen=True)
class BackendConfig:
    role: str
    provider: str           # "openai" | "ollama" | "openai_compat"
    api_key: str
    base_url: str
    fast_model: str
    smart_model: str
    fast_effort: str
    smart_effort: str
    supports_vision: bool
    timeout_s: float = 30.0
    max_retries: int = 2

    @property
    def is_openai(self) -> bool:
        return self.provider == "openai"

    @property
    def is_configured(self) -> bool:
        if self.provider == "openai":
            return bool(self.api_key)
        return bool(self.base_url and self.fast_model)

    def label(self, model: str | None = None, effort: str | None = None) -> str:
        m = model or self.fast_model
        if self.provider == "openai":
            e = effort or self.fast_effort
            return f"{m} ({e})" if e else m
        return f"{m} ({'local' if self.provider == 'ollama' else self.provider})"


def resolve_config(
    role: str = "brain",
    *,
    default_fast_model: str = DEFAULT_OPENAI_FAST,
    default_smart_model: str = DEFAULT_OPENAI_SMART,
    default_fast_effort: str = DEFAULT_OPENAI_FAST_EFFORT,
    default_smart_effort: str = DEFAULT_OPENAI_SMART_EFFORT,
    timeout_s: float = 30.0,
    max_retries: int = 2,
) -> BackendConfig:
    """Resolve effective config for one role ('brain', 'curator', 'dictation', 'vision')."""
    prefix = role.upper()
    base_provider = _normalize_provider(_env("LLM_PROVIDER", "openai"))
    role_provider_raw = _env(f"{prefix}_PROVIDER")
    provider = _normalize_provider(role_provider_raw) if role_provider_raw else base_provider

    # Base URL
    role_base_url = _env(f"{prefix}_BASE_URL")
    global_base_url = _env("LLM_BASE_URL")
    if role_base_url:
        base_url = role_base_url
    elif global_base_url and provider == base_provider:
        base_url = global_base_url
    elif provider == "ollama":
        base_url = DEFAULT_OLLAMA_BASE_URL
    else:
        base_url = ""

    # API key
    role_key = _env(f"{prefix}_API_KEY")
    global_key = _env("LLM_API_KEY")
    openai_key = _env("OPENAI_API_KEY")
    if provider == "openai":
        api_key = role_key or openai_key or global_key
    else:
        api_key = role_key or (global_key if provider == base_provider else "") or (
            "ollama" if provider == "ollama" else openai_key or "local"
        )

    # Models
    role_model = _env(f"{prefix}_MODEL")
    global_fast = _env("LLM_FAST_MODEL")
    global_smart = _env("LLM_SMART_MODEL")
    if provider == "openai":
        fast_model = role_model or (global_fast if base_provider == "openai" else "") or default_fast_model
        smart_model = role_model or (global_smart if base_provider == "openai" else "") or default_smart_model
    else:
        fallback = DEFAULT_OLLAMA_MODEL if provider == "ollama" else default_fast_model
        fast_model = role_model or (global_fast if provider == base_provider else "") or fallback
        smart_model = role_model or (global_smart if provider == base_provider else "") or fast_model

    # Reasoning effort (OpenAI Responses API only)
    fast_effort = _env(f"{prefix}_EFFORT") or _env("LLM_FAST_EFFORT") or default_fast_effort
    smart_effort = _env("LLM_SMART_EFFORT") or default_smart_effort
    if provider != "openai":
        fast_effort = ""
        smart_effort = ""

    supports_vision = _env_bool(f"{prefix}_VISION", _env_bool("LLM_VISION", True))

    return BackendConfig(
        role=role,
        provider=provider,
        api_key=api_key,
        base_url=base_url,
        fast_model=fast_model,
        smart_model=smart_model,
        fast_effort=fast_effort,
        smart_effort=smart_effort,
        supports_vision=supports_vision,
        timeout_s=timeout_s,
        max_retries=max_retries,
    )


def convert_tools_to_chat(schemas: list[dict]) -> list[dict]:
    """Convert Responses API flat tool schemas into Chat Completions tool schemas.
    Hosted OpenAI-only tools (e.g. web_search) are skipped automatically."""
    out: list[dict] = []
    for schema in schemas or []:
        if not isinstance(schema, dict) or schema.get("type") != "function":
            continue
        name = schema.get("name")
        if not name:
            continue
        fn: dict[str, Any] = {
            "name": name,
            "description": schema.get("description", ""),
            "parameters": schema.get("parameters", {"type": "object", "properties": {}}),
        }
        out.append({"type": "function", "function": fn})
    return out


def convert_messages_to_chat(instructions: str, input_items: list[dict], supports_vision: bool = True) -> list[dict]:
    """Convert Responses API input_items (including developer role and input_image blocks)
    into standard Chat Completions messages."""
    msgs: list[dict] = []
    if instructions:
        msgs.append({"role": "system", "content": instructions})
    for item in input_items or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role == "developer":
            role = "system"
        if role in ("system", "user", "assistant", "tool"):
            content = item.get("content")
            if isinstance(content, list):
                converted_parts: list[dict] = []
                text_fallback: list[str] = []
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    ptype = part.get("type")
                    if ptype in ("input_text", "text"):
                        txt = str(part.get("text", ""))
                        converted_parts.append({"type": "text", "text": txt})
                        text_fallback.append(txt)
                    elif ptype == "input_image":
                        if supports_vision and part.get("image_url"):
                            converted_parts.append({
                                "type": "image_url",
                                "image_url": {"url": part["image_url"]},
                            })
                        else:
                            text_fallback.append("(An image was attached, but this local model has vision disabled.)")
                    elif ptype == "image_url":
                        if supports_vision:
                            converted_parts.append(part)
                msg: dict[str, Any] = {
                    "role": role,
                    "content": converted_parts if (supports_vision and any(p.get("type") == "image_url" for p in converted_parts))
                    else "\n".join(text_fallback),
                }
            else:
                msg = {"role": role, "content": content}
            if role == "assistant" and "tool_calls" in item:
                msg["tool_calls"] = item["tool_calls"]
            if role == "tool" and "tool_call_id" in item:
                msg["tool_call_id"] = item["tool_call_id"]
            msgs.append(msg)
    return msgs


class _BaseBackend:
    supports_web_search: bool = False

    def __init__(self, config: BackendConfig) -> None:
        self.config = config
        self._client: OpenAI | None = None

    @property
    def provider(self) -> str:
        return self.config.provider

    @property
    def supports_vision(self) -> bool:
        return self.config.supports_vision

    def is_configured(self) -> bool:
        return self.config.is_configured

    def _make_client(self) -> OpenAI:
        kwargs: dict[str, Any] = {
            "api_key": self.config.api_key,
            "timeout": self.config.timeout_s,
            "max_retries": self.config.max_retries,
        }
        if self.config.base_url:
            kwargs["base_url"] = self.config.base_url
        return OpenAI(**kwargs)

    def client(self) -> OpenAI:
        if self._client is None:
            self._client = self._make_client()
        return self._client

    def drop_reasoning(self, items: list[Any]) -> list[Any]:
        return items

    def build_user_image_content(self, text: str, note: str, jpeg: bytes, detail: str = "high") -> Any:
        b64 = base64.b64encode(jpeg).decode()
        return [
            {"type": "input_text", "text": text},
            {"type": "input_text", "text": note},
            {"type": "input_image", "detail": detail, "image_url": f"data:image/jpeg;base64,{b64}"},
        ]

    def format_tool_output(self, call_id: str, output: str) -> dict:
        raise NotImplementedError

    def warm_up(self, instructions: str, tools_schemas: list[dict], model: str, effort: str = "", timeout: float | None = None) -> None:
        raise NotImplementedError

    def stream_turn(
        self,
        *,
        instructions: str,
        input_items: list[dict],
        tools_schemas: list[dict],
        tool_choice: str,
        model: str,
        effort: str = "",
        on_delta: Callable[[str], None],
        on_web_search: Callable[[], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> StreamResult:
        raise NotImplementedError

    def complete_text(
        self,
        *,
        instructions: str,
        prompt: str,
        model: str | None = None,
        effort: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float | None = None,
    ) -> str:
        raise NotImplementedError

    def complete_json(
        self,
        *,
        instructions: str,
        prompt: str,
        schema_name: str,
        schema: dict,
        model: str | None = None,
        effort: str | None = None,
        timeout: float | None = None,
    ) -> dict:
        raise NotImplementedError

    def describe_image(
        self,
        *,
        jpeg: bytes,
        question: str,
        instructions: str,
        detail: str = "low",
        model: str | None = None,
        effort: str | None = None,
        max_output_tokens: int = 400,
        timeout: float | None = None,
    ) -> str:
        raise NotImplementedError


class OpenAIBackend(_BaseBackend):
    """OpenAI Responses API backend — keeps prompt caching, encrypted reasoning, hosted web_search, and citations."""
    supports_web_search: bool = True

    def drop_reasoning(self, items: list[Any]) -> list[Any]:
        # Drop prior model's encrypted reasoning items before switching models mid-turn.
        return [
            it for it in items
            if not (isinstance(it, dict) and it.get("type") == "reasoning")
            and getattr(it, "type", None) != "reasoning"
        ]

    def format_tool_output(self, call_id: str, output: str) -> dict:
        return {"type": "function_call_output", "call_id": call_id, "output": output}

    def warm_up(self, instructions: str, tools_schemas: list[dict], model: str, effort: str = "", timeout: float | None = None) -> None:
        kwargs: dict[str, Any] = {
            "model": model,
            "instructions": instructions,
            "input": "Say OK.",
            "max_output_tokens": 16,
            "store": False,
        }
        if tools_schemas:
            kwargs["tools"] = tools_schemas
        if effort:
            kwargs["reasoning"] = {"effort": effort}
        if timeout is not None:
            kwargs["timeout"] = timeout
        self.client().responses.create(**kwargs)

    def stream_turn(
        self,
        *,
        instructions: str,
        input_items: list[dict],
        tools_schemas: list[dict],
        tool_choice: str,
        model: str,
        effort: str = "",
        on_delta: Callable[[str], None],
        on_web_search: Callable[[], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> StreamResult:
        kwargs: dict[str, Any] = {
            "model": model,
            "instructions": instructions,
            "input": input_items,
            "tools": tools_schemas,
            "tool_choice": tool_choice,
            "include": ["reasoning.encrypted_content"],
            "store": False,
            "stream": True,
        }
        if effort:
            kwargs["reasoning"] = {"effort": effort}

        result = StreamResult()
        output_items: list[Any] = []
        with self.client().responses.create(**kwargs) as stream:
            for event in stream:
                if should_cancel and should_cancel():
                    break
                if event.type == "response.output_text.delta":
                    result.text += event.delta
                    on_delta(event.delta)
                elif event.type == "response.output_item.added" and event.item.type == "web_search_call":
                    result.searched_web = True
                    if on_web_search:
                        on_web_search()
                elif event.type == "response.completed":
                    output_items = list(event.response.output)
                elif event.type in ("response.failed", "error"):
                    raise RuntimeError(getattr(event, "message", event.type))

        result.sources = citations(output_items)
        result.tool_calls = [
            ToolCall(id=item.call_id, name=item.name, arguments=item.arguments)
            for item in output_items
            if item.type == "function_call"
        ]
        # Replay only function_call + reasoning items (hosted search items aren't valid with store=False).
        result.replay_items = [item for item in output_items if item.type in ("function_call", "reasoning")]
        return result

    def complete_text(
        self,
        *,
        instructions: str,
        prompt: str,
        model: str | None = None,
        effort: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float | None = None,
    ) -> str:
        kwargs: dict[str, Any] = {
            "model": model or self.config.fast_model,
            "instructions": instructions,
            "input": prompt,
            "store": False,
        }
        eff = self.config.fast_effort if effort is None else effort
        if eff:
            kwargs["reasoning"] = {"effort": eff}
        if max_output_tokens is not None:
            kwargs["max_output_tokens"] = max_output_tokens
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = self.client().responses.create(**kwargs)
        return (response.output_text or "").strip()

    def complete_json(
        self,
        *,
        instructions: str,
        prompt: str,
        schema_name: str,
        schema: dict,
        model: str | None = None,
        effort: str | None = None,
        timeout: float | None = None,
    ) -> dict:
        kwargs: dict[str, Any] = {
            "model": model or self.config.fast_model,
            "instructions": instructions,
            "input": prompt,
            "store": False,
            "text": {"format": {"type": "json_schema", "name": schema_name, "strict": True, "schema": schema}},
        }
        eff = self.config.fast_effort if effort is None else effort
        if eff:
            kwargs["reasoning"] = {"effort": eff}
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = self.client().responses.create(**kwargs)
        return json.loads(response.output_text)

    def describe_image(
        self,
        *,
        jpeg: bytes,
        question: str,
        instructions: str,
        detail: str = "low",
        model: str | None = None,
        effort: str | None = None,
        max_output_tokens: int = 400,
        timeout: float | None = None,
    ) -> str:
        b64 = base64.b64encode(jpeg).decode()
        kwargs: dict[str, Any] = {
            "model": model or self.config.fast_model,
            "instructions": instructions,
            "max_output_tokens": max_output_tokens,
            "store": False,
            "input": [{
                "role": "user",
                "content": [
                    {"type": "input_text", "text": question},
                    {"type": "input_image", "image_url": f"data:image/jpeg;base64,{b64}", "detail": detail},
                ],
            }],
        }
        eff = self.config.fast_effort if effort is None else effort
        if eff:
            kwargs["reasoning"] = {"effort": eff}
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = self.client().responses.create(**kwargs)
        return (response.output_text or "").strip()


class OpenAICompatBackend(_BaseBackend):
    """Chat Completions backend for Ollama, LM Studio, vLLM, Groq, OpenRouter, llama.cpp server, etc."""
    supports_web_search: bool = False

    def format_tool_output(self, call_id: str, output: str) -> dict:
        return {"role": "tool", "tool_call_id": call_id, "content": output}

    def warm_up(self, instructions: str, tools_schemas: list[dict], model: str, effort: str = "", timeout: float | None = None) -> None:
        kwargs: dict[str, Any] = {
            "model": model or self.config.fast_model,
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 8,
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        self.client().chat.completions.create(**kwargs)

    def stream_turn(
        self,
        *,
        instructions: str,
        input_items: list[dict],
        tools_schemas: list[dict],
        tool_choice: str,
        model: str,
        effort: str = "",
        on_delta: Callable[[str], None],
        on_web_search: Callable[[], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> StreamResult:
        messages = convert_messages_to_chat(instructions, input_items, supports_vision=self.config.supports_vision)
        chat_tools = convert_tools_to_chat(tools_schemas)
        kwargs: dict[str, Any] = {
            "model": model or self.config.fast_model,
            "messages": messages,
            "stream": True,
        }
        if chat_tools and tool_choice != "none":
            kwargs["tools"] = chat_tools
            kwargs["tool_choice"] = tool_choice
        elif tool_choice == "none" and chat_tools:
            kwargs["tools"] = chat_tools
            kwargs["tool_choice"] = "none"

        result = StreamResult()
        tc_acc: dict[int, dict[str, str]] = {}

        with self.client().chat.completions.create(**kwargs) as stream:
            for chunk in stream:
                if should_cancel and should_cancel():
                    break
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue
                piece = getattr(delta, "content", None)
                if piece:
                    result.text += piece
                    on_delta(piece)
                for tc in getattr(delta, "tool_calls", None) or []:
                    idx = int(getattr(tc, "index", 0) or 0)
                    slot = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    tc_id = getattr(tc, "id", None)
                    if tc_id:
                        slot["id"] = tc_id
                    fn = getattr(tc, "function", None)
                    if fn is not None:
                        fn_name = getattr(fn, "name", None)
                        if fn_name:
                            slot["name"] += fn_name
                        fn_args = getattr(fn, "arguments", None)
                        if fn_args:
                            slot["arguments"] += fn_args

        if tc_acc:
            raw_tcs: list[dict[str, Any]] = []
            for idx in sorted(tc_acc):
                slot = tc_acc[idx]
                call_id = slot["id"] or f"call_{idx}"
                args = slot["arguments"] or "{}"
                result.tool_calls.append(ToolCall(id=call_id, name=slot["name"], arguments=args))
                raw_tcs.append({
                    "id": call_id,
                    "type": "function",
                    "function": {"name": slot["name"], "arguments": args},
                })
            result.replay_items = [{
                "role": "assistant",
                "content": result.text or None,
                "tool_calls": raw_tcs,
            }]
        return result

    def complete_text(
        self,
        *,
        instructions: str,
        prompt: str,
        model: str | None = None,
        effort: str | None = None,
        max_output_tokens: int | None = None,
        timeout: float | None = None,
    ) -> str:
        messages = []
        if instructions:
            messages.append({"role": "system", "content": instructions})
        messages.append({"role": "user", "content": prompt})
        kwargs: dict[str, Any] = {
            "model": model or self.config.fast_model,
            "messages": messages,
        }
        if max_output_tokens is not None:
            kwargs["max_tokens"] = max_output_tokens
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = self.client().chat.completions.create(**kwargs)
        choices = getattr(response, "choices", None) or []
        if not choices:
            return ""
        return (getattr(choices[0].message, "content", None) or "").strip()

    def complete_json(
        self,
        *,
        instructions: str,
        prompt: str,
        schema_name: str,
        schema: dict,
        model: str | None = None,
        effort: str | None = None,
        timeout: float | None = None,
    ) -> dict:
        messages = []
        if instructions:
            messages.append({"role": "system", "content": instructions})
        messages.append({"role": "user", "content": prompt})
        kwargs: dict[str, Any] = {
            "model": model or self.config.fast_model,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": schema},
            },
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        try:
            response = self.client().chat.completions.create(**kwargs)
        except Exception:
            # Fallback for local servers that only support json_object mode.
            schema_hint = f"\n\nRespond with a valid JSON object matching this schema:\n{json.dumps(schema)}"
            fallback_msgs = list(messages)
            if fallback_msgs and fallback_msgs[0]["role"] == "system":
                fallback_msgs[0] = {"role": "system", "content": fallback_msgs[0]["content"] + schema_hint}
            else:
                fallback_msgs.insert(0, {"role": "system", "content": schema_hint.strip()})
            kwargs["messages"] = fallback_msgs
            kwargs["response_format"] = {"type": "json_object"}
            response = self.client().chat.completions.create(**kwargs)
        choices = getattr(response, "choices", None) or []
        raw = (getattr(choices[0].message, "content", None) or "") if choices else ""
        return json.loads(_strip_json_fence(raw))

    def describe_image(
        self,
        *,
        jpeg: bytes,
        question: str,
        instructions: str,
        detail: str = "low",
        model: str | None = None,
        effort: str | None = None,
        max_output_tokens: int = 400,
        timeout: float | None = None,
    ) -> str:
        if not self.config.supports_vision:
            return "Vision is turned off for my current local model."
        b64 = base64.b64encode(jpeg).decode()
        messages = []
        if instructions:
            messages.append({"role": "system", "content": instructions})
        messages.append({
            "role": "user",
            "content": [
                {"type": "text", "text": question},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ],
        })
        kwargs: dict[str, Any] = {
            "model": model or self.config.fast_model,
            "messages": messages,
            "max_tokens": max_output_tokens,
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = self.client().chat.completions.create(**kwargs)
        choices = getattr(response, "choices", None) or []
        if not choices:
            return ""
        return (getattr(choices[0].message, "content", None) or "").strip()


def make_backend(config: BackendConfig) -> OpenAIBackend | OpenAICompatBackend:
    if config.is_openai:
        return OpenAIBackend(config)
    return OpenAICompatBackend(config)


def get_backend(
    role: str = "brain",
    *,
    default_fast_model: str = DEFAULT_OPENAI_FAST,
    default_smart_model: str = DEFAULT_OPENAI_SMART,
    default_fast_effort: str = DEFAULT_OPENAI_FAST_EFFORT,
    default_smart_effort: str = DEFAULT_OPENAI_SMART_EFFORT,
    timeout_s: float = 30.0,
    max_retries: int = 2,
) -> OpenAIBackend | OpenAICompatBackend:
    cfg = resolve_config(
        role,
        default_fast_model=default_fast_model,
        default_smart_model=default_smart_model,
        default_fast_effort=default_fast_effort,
        default_smart_effort=default_smart_effort,
        timeout_s=timeout_s,
        max_retries=max_retries,
    )
    return make_backend(cfg)


def discover_local_models(timeout_s: float = 1.2) -> list[dict[str, str]]:
    """Probe local Ollama (11434) and LM Studio (1234) — plus any custom LLM_BASE_URL — for installed models.
    Never raises; returns [] if no local server is running."""
    import httpx

    found: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(provider: str, base_url: str, model: str, tag: str) -> None:
        m = (model or "").strip()
        if not m or (base_url, m) in seen:
            return
        seen.add((base_url, m))
        found.append({
            "provider": provider,
            "base_url": base_url,
            "model": m,
            "label": f"{m} ({tag})",
        })

    # 1. Ollama native /api/tags
    try:
        with httpx.Client(timeout=timeout_s) as client:
            r = client.get("http://localhost:11434/api/tags")
            if r.status_code == 200:
                for item in (r.json().get("models") or []):
                    name = item.get("name") or item.get("model") or ""
                    _add("ollama", DEFAULT_OLLAMA_BASE_URL, str(name), "Ollama")
    except Exception:
        pass

    # 2. LM Studio + optional custom LLM_BASE_URL via OpenAI-compat /models
    compat_targets: list[tuple[str, str]] = [("http://127.0.0.1:1234/v1", "LM Studio")]
    custom_url = _env("LLM_BASE_URL").rstrip("/")
    if custom_url and custom_url not in (DEFAULT_OLLAMA_BASE_URL.rstrip("/"), "http://127.0.0.1:1234/v1", "http://localhost:1234/v1"):
        compat_targets.append((custom_url, "Compat"))

    for base_url, tag in compat_targets:
        try:
            with httpx.Client(timeout=timeout_s) as client:
                r = client.get(base_url.rstrip("/") + "/models")
                if r.status_code == 200:
                    for item in (r.json().get("data") or []):
                        mid = item.get("id") or ""
                        _add("openai_compat", base_url, str(mid), tag)
        except Exception:
            pass

    return found


def apply_provider_selection(
    provider: str,
    model: str = "",
    base_url: str = "",
    env_path: Path | None = None,
) -> BackendConfig:
    """Persist LLM provider selection to .env atomically and update os.environ for live hot-swap."""
    from env_vault import DEFAULT_ENV_PATH, write_env_updates

    norm = _normalize_provider(provider)
    updates: dict[str, str] = {"LLM_PROVIDER": norm}
    if norm == "openai":
        updates["LLM_FAST_MODEL"] = ""
        updates["LLM_SMART_MODEL"] = ""
        updates["LLM_BASE_URL"] = ""
    else:
        updates["LLM_FAST_MODEL"] = (model or "").strip()
        updates["LLM_SMART_MODEL"] = ""
        updates["LLM_BASE_URL"] = (base_url or "").strip() if norm != "ollama" else (
            (base_url or "").strip() if (base_url or "").strip() != DEFAULT_OLLAMA_BASE_URL else ""
        )

    target = env_path or DEFAULT_ENV_PATH
    write_env_updates(updates, target)
    for k, v in updates.items():
        if v:
            os.environ[k] = v
        else:
            os.environ.pop(k, None)
    return resolve_config("brain")
