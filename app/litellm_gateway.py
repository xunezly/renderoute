from __future__ import annotations

import asyncio
import importlib.metadata
import json
import threading
from typing import Any, AsyncIterator
from urllib.parse import urlparse

import httpx
import litellm

# Strictly configure LiteLLM:
# - Suppress noisy stdout debug banners
# - Drop unsupported params smoothly across heterogeneous providers
# - Route Anthropic /v1/messages calls on OpenAI-compatible backends through
#   /v1/chat/completions so chat-only OpenAI-compatible APIs work directly in Claude Code!
litellm.suppress_debug_info = True
litellm.drop_params = True
litellm.use_chat_completions_url_for_anthropic_messages = True

_ROUTER_CACHE: dict[tuple[str, float], litellm.Router] = {}
_CACHE_LOCK = threading.RLock()


def get_litellm_version() -> str:
    try:
        return importlib.metadata.version("litellm")
    except Exception:
        return "installed"


def _strip_hidden_params(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_hidden_params(v) for k, v in obj.items() if k != "_hidden_params"}
    if isinstance(obj, list):
        return [_strip_hidden_params(v) for v in obj]
    return obj


def to_serializable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    if isinstance(obj, dict):
        return _strip_hidden_params(obj)
    if hasattr(obj, "model_dump"):
        try:
            return _strip_hidden_params(obj.model_dump(exclude_none=False))
        except TypeError:
            return _strip_hidden_params(obj.model_dump())
    if hasattr(obj, "dict"):
        return _strip_hidden_params(obj.dict())
    if isinstance(obj, list):
        return [to_serializable(i) for i in obj]
    return str(obj)


def _extract_usage(data: Any) -> tuple[int | None, int | None]:
    if not isinstance(data, dict):
        return None, None
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None, None
    prompt = usage.get("prompt_tokens")
    if prompt is None:
        prompt = usage.get("input_tokens")
    completion = usage.get("completion_tokens")
    if completion is None:
        completion = usage.get("output_tokens")
    try:
        p_val = int(prompt) if prompt is not None else None
    except (TypeError, ValueError):
        p_val = None
    try:
        c_val = int(completion) if completion is not None else None
    except (TypeError, ValueError):
        c_val = None
    return p_val, c_val


def _normalize_litellm_model(provider: str, model_id: str) -> str:
    clean_model = model_id.strip()
    prov = (provider or "openai").strip().lower()
    if prov == "custom_openai":
        # LiteLLM routes custom_openai via OpenAI-compatible HTTP client
        return f"openai/{clean_model}" if not clean_model.startswith("openai/") else clean_model
    if prov == "openai":
        # Always prefix openai/ when targeting a custom/explicit api_base so LiteLLM
        # never misclassifies third-party model IDs (e.g. deepseek-chat, llama-3, etc.)
        if "/" in clean_model and clean_model.split("/", 1)[0] in {
            "openai",
            "anthropic",
            "openrouter",
            "deepseek",
            "gemini",
            "groq",
            "mistral",
            "xai",
            "together_ai",
            "fireworks_ai",
            "ollama",
            "azure",
            "bedrock",
            "vertex_ai",
        }:
            return clean_model
        return f"openai/{clean_model}"
    if clean_model.startswith(f"{prov}/"):
        return clean_model
    return f"{prov}/{clean_model}"


def _is_native_openai_host(base_url: str) -> bool:
    try:
        host = (urlparse(base_url).hostname or "").lower()
        return host == "api.openai.com"
    except Exception:
        return False


def _build_api_base(provider: str, base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    prov = (provider or "openai").strip().lower()
    if prov == "anthropic" and clean.endswith("/v1"):
        # LiteLLM's Anthropic client appends /v1/messages automatically.
        return clean[:-3]
    return clean


def _build_litellm_router(router_record: dict[str, Any]) -> litellm.Router:
    provider = (router_record.get("provider") or "openai").strip().lower()
    api_base = _build_api_base(provider, router_record["base_url"])
    api_key = router_record["upstream_api_key"]
    models: list[str] = router_record.get("models") or []

    model_list: list[dict[str, Any]] = []
    for model_name in models:
        litellm_model = _normalize_litellm_model(provider, model_name)
        params: dict[str, Any] = {
            "model": litellm_model,
            "api_key": api_key,
            "drop_params": True,
        }
        if api_base:
            params["api_base"] = api_base
        model_list.append(
            {
                "model_name": model_name,
                "litellm_params": params,
            }
        )

    return litellm.Router(
        model_list=model_list,
        num_retries=0,
        allowed_fails=999_999,
        cooldown_time=0,
        set_verbose=False,
    )


def get_litellm_router(router_record: dict[str, Any]) -> litellm.Router:
    cache_key = (router_record["id"], float(router_record["updated_at"]))
    with _CACHE_LOCK:
        cached = _ROUTER_CACHE.get(cache_key)
        if cached is not None:
            return cached
        # Evict any stale version for this router_id
        for k in list(_ROUTER_CACHE.keys()):
            if k[0] == router_record["id"]:
                _ROUTER_CACHE.pop(k, None)
        instance = _build_litellm_router(router_record)
        _ROUTER_CACHE[cache_key] = instance
        return instance


def evict_litellm_router(router_id: str) -> None:
    with _CACHE_LOCK:
        for k in list(_ROUTER_CACHE.keys()):
            if k[0] == router_id:
                _ROUTER_CACHE.pop(k, None)


def resolve_model_name(router_record: dict[str, Any], requested_model: str | None) -> str:
    models: list[str] = router_record.get("models") or []
    if not models:
        raise ValueError("This router has no models configured.")
    req = (requested_model or "").strip()
    if req and req in models:
        return req
    if not req:
        return router_record.get("default_model") or models[0]
    raise ValueError(
        f"Model '{req}' is not enabled on router '{router_record['name']}'. "
        f"Available models: {', '.join(models)}"
    )


def map_litellm_error(exc: Exception) -> tuple[int, str]:
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int) and 400 <= status_code <= 599:
        return status_code, str(exc)
    if isinstance(exc, ValueError):
        return 400, str(exc)
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
        return 504, f"Upstream timeout: {exc}"
    return 502, str(exc) or exc.__class__.__name__


def _format_sse_chunk(chunk: Any) -> bytes:
    if isinstance(chunk, bytes):
        return chunk
    if isinstance(chunk, str):
        return chunk.encode("utf-8")
    # OpenAI Responses streaming events often carry `.type`
    event_type = getattr(chunk, "type", None) if not isinstance(chunk, dict) else chunk.get("type")
    payload = to_serializable(chunk)
    serialized = json.dumps(payload, ensure_ascii=False)
    if isinstance(event_type, str) and event_type.startswith("response."):
        return f"event: {event_type}\ndata: {serialized}\n\n".encode("utf-8")
    return f"data: {serialized}\n\n".encode("utf-8")


async def iter_openai_sse(stream: AsyncIterator[Any]) -> AsyncIterator[bytes]:
    async for chunk in stream:
        yield _format_sse_chunk(chunk)
    yield b"data: [DONE]\n\n"


async def iter_responses_sse(stream: AsyncIterator[Any]) -> AsyncIterator[bytes]:
    async for chunk in stream:
        yield _format_sse_chunk(chunk)


async def iter_anthropic_sse(stream: AsyncIterator[Any]) -> AsyncIterator[bytes]:
    async for chunk in stream:
        if isinstance(chunk, bytes):
            yield chunk
        elif isinstance(chunk, str):
            yield chunk.encode("utf-8")
        else:
            payload = to_serializable(chunk)
            ev = payload.get("type") if isinstance(payload, dict) else None
            data = json.dumps(payload, ensure_ascii=False)
            if ev:
                yield f"event: {ev}\ndata: {data}\n\n".encode("utf-8")
            else:
                yield f"data: {data}\n\n".encode("utf-8")


async def run_chat_completions(
    router_record: dict[str, Any],
    payload: dict[str, Any],
) -> tuple[bool, str, Any]:
    """Route /v1/chat/completions strictly through litellm.Router.acompletion."""
    model = resolve_model_name(router_record, payload.get("model"))
    kwargs = dict(payload)
    kwargs["model"] = model
    stream = bool(kwargs.get("stream", False))
    litellm_router = get_litellm_router(router_record)
    result = await litellm_router.acompletion(**kwargs)
    if stream:
        return True, model, iter_openai_sse(result)  # type: ignore[arg-type]
    return False, model, to_serializable(result)


async def run_anthropic_messages(
    router_record: dict[str, Any],
    payload: dict[str, Any],
) -> tuple[bool, str, Any]:
    """Route /v1/messages strictly through litellm.Router.aanthropic_messages."""
    model = resolve_model_name(router_record, payload.get("model"))
    kwargs = dict(payload)
    kwargs["model"] = model
    # Anthropic Messages API requires max_tokens; default safely if omitted.
    kwargs.setdefault("max_tokens", 4096)
    stream = bool(kwargs.get("stream", False))
    litellm_router = get_litellm_router(router_record)
    result = await litellm_router.aanthropic_messages(**kwargs)
    if stream:
        return True, model, iter_anthropic_sse(result)  # type: ignore[arg-type]
    return False, model, to_serializable(result)


async def run_responses(
    router_record: dict[str, Any],
    payload: dict[str, Any],
) -> tuple[bool, str, Any]:
    """Route /v1/responses strictly through litellm.Router.aresponses.

    For native api.openai.com we hit OpenAI's /v1/responses directly.
    For OpenAI-compatible / third-party chat-only APIs we tell LiteLLM to use
    its built-in Responses -> Chat Completions bridge (`use_chat_completions_api=True`).
    """
    model = resolve_model_name(router_record, payload.get("model"))
    kwargs = dict(payload)
    kwargs["model"] = model
    stream = bool(kwargs.get("stream", False))
    provider = (router_record.get("provider") or "openai").strip().lower()
    if provider != "openai" or not _is_native_openai_host(router_record["base_url"]):
        kwargs.setdefault("use_chat_completions_api", True)
    litellm_router = get_litellm_router(router_record)
    result = await litellm_router.aresponses(**kwargs)
    if stream:
        return True, model, iter_responses_sse(result)  # type: ignore[arg-type]
    return False, model, to_serializable(result)


def count_anthropic_tokens(router_record: dict[str, Any], payload: dict[str, Any]) -> int:
    model = resolve_model_name(router_record, payload.get("model"))
    provider = (router_record.get("provider") or "openai").strip().lower()
    litellm_model = _normalize_litellm_model(provider, model)
    messages: list[dict[str, Any]] = []
    system = payload.get("system")
    if system:
        if isinstance(system, str):
            messages.append({"role": "system", "content": system})
        elif isinstance(system, list):
            text_parts = [
                block.get("text", "") for block in system if isinstance(block, dict) and block.get("text")
            ]
            if text_parts:
                messages.append({"role": "system", "content": "\n".join(text_parts)})
    for msg in payload.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content", "")
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        parts.append(str(block.get("text", "")))
                    elif block.get("type") == "tool_use":
                        parts.append(json.dumps(block.get("input", {})))
                    elif block.get("type") == "tool_result":
                        parts.append(str(block.get("content", "")))
                else:
                    parts.append(str(block))
            content = "\n".join(parts)
        messages.append({"role": msg.get("role", "user"), "content": str(content)})
    try:
        return int(litellm.token_counter(model=litellm_model, messages=messages))
    except Exception:
        return int(litellm.token_counter(model="gpt-4o", messages=messages))


def _candidate_model_urls(base_url: str, provider: str) -> list[str]:
    clean = base_url.strip().rstrip("/")
    prov = (provider or "openai").strip().lower()
    candidates: list[str] = []
    if clean.endswith("/models"):
        candidates.append(clean)
    else:
        candidates.append(f"{clean}/models")
        if not clean.endswith("/v1") and prov in {"openai", "anthropic", "custom_openai", "ollama", "deepseek", "groq", "mistral", "xai", "openrouter"}:
            candidates.append(f"{clean}/v1/models")
    return list(dict.fromkeys(candidates))


async def fetch_upstream_models(
    base_url: str,
    api_key: str,
    provider: str = "openai",
) -> tuple[str, list[str]]:
    prov = (provider or "openai").strip().lower()
    headers: dict[str, str] = {"Accept": "application/json"}
    if prov == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
        headers["Authorization"] = f"Bearer {api_key}"
    else:
        headers["Authorization"] = f"Bearer {api_key}"
        headers["x-api-key"] = api_key

    candidates = _candidate_model_urls(base_url, prov)
    last_error = "Could not reach upstream models endpoint."

    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        for url in candidates:
            try:
                resp = await client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                last_error = f"{url}: {exc}"
                continue

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError:
                    last_error = f"{url} returned non-JSON response."
                    continue

                models: list[str] = []
                items = None
                if isinstance(data, dict):
                    items = data.get("data") or data.get("models") or data.get("items")
                elif isinstance(data, list):
                    items = data

                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, str) and item.strip():
                            models.append(item.strip())
                        elif isinstance(item, dict):
                            mid = item.get("id") or item.get("name") or item.get("model")
                            if isinstance(mid, str) and mid.strip():
                                models.append(mid.strip())

                unique_models = sorted(dict.fromkeys(models))
                if not unique_models:
                    last_error = f"{url} returned 200 OK but no model IDs were found."
                    continue
                return url, unique_models

            body_preview = (resp.text or "").strip()[:240]
            last_error = f"{url} returned HTTP {resp.status_code}: {body_preview}"

    raise RuntimeError(last_error)


extract_usage = _extract_usage
