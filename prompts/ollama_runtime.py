"""Helpers for talking to a local Ollama server."""

from __future__ import annotations

import ipaddress
import json
import re
from urllib.parse import urlparse
from typing import Any, Dict, List, Optional, Sequence

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def response_text(response: Any) -> str:
    message = getattr(response, "message", None)
    if message is None and isinstance(response, dict):
        message = response.get("message")
    if message is None:
        return ""
    if isinstance(message, dict):
        content = message.get("content") or ""
        thinking = message.get("thinking") or ""
    else:
        content = getattr(message, "content", None) or ""
        thinking = getattr(message, "thinking", None) or ""
    text = str(content or "").strip()
    if text:
        return str(content)
    return str(thinking or "")


def parse_model_json(content: str) -> Any:
    text = _THINK_RE.sub("", str(content or "")).strip()
    text = _FENCE_RE.sub("", text).strip()
    if not text:
        raise ValueError("Ollama returned an empty response.")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start:end + 1])
        raise


def normalize_ollama_host(host: str) -> str:
    """Force loopback names onto 127.0.0.1 so Windows DNS suffixes cannot leak."""
    raw = str(host or "").strip() or "http://127.0.0.1:11434"
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urlparse(raw)
    hostname = (parsed.hostname or "127.0.0.1").lower()
    if hostname in {"localhost", "0.0.0.0", "::1", "[::1]"}:
        hostname = "127.0.0.1"
    port = parsed.port or 11434
    path = (parsed.path or "").rstrip("/")
    return f"{parsed.scheme or 'http'}://{hostname}:{port}{path}"


def is_loopback_host(host: str) -> bool:
    hostname = urlparse(normalize_ollama_host(host)).hostname or ""
    if hostname in {"127.0.0.1", "localhost"}:
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def make_ollama_client(host: str):
    """Local Ollama must not inherit HTTP_PROXY / LAN proxies from the environment."""
    import ollama

    return ollama.Client(host=normalize_ollama_host(host), trust_env=False)


def _http_json(url: str, payload: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Any:
    """GET or POST JSON with the standard library. Local servers skip environment proxies."""
    import urllib.error
    import urllib.request

    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="GET" if payload is None else "POST",
    )
    if payload is not None:
        request.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        raise RuntimeError(f"{url} returned HTTP {exc.code}: {detail[:400]}") from exc
    if not raw.strip():
        return {}
    return json.loads(raw)


def _host_parts(host: str):
    return urlparse(normalize_ollama_host(host))


def openai_compatible_base(host: str) -> str:
    """Return the /v1 base URL for an OpenAI-compatible server."""
    parsed = _host_parts(host)
    origin = f"{parsed.scheme or 'http'}://{parsed.hostname}:{parsed.port or 80}"
    path = (parsed.path or "").rstrip("/")
    if path.endswith("/v1"):
        return f"{origin}{path}"
    marker = path.find("/v1/")
    if marker >= 0:
        return f"{origin}{path[:marker + 3]}"
    return f"{origin}/v1"


def _probe_json(url: str) -> bool:
    try:
        _http_json(url, timeout=2.0)
        return True
    except Exception:
        return False


def is_openai_compatible_host(host: str) -> bool:
    """True for /v1 hosts, port 8080, or a server that answers /v1/models after Ollama fails."""
    parsed = _host_parts(host)
    path = parsed.path or ""
    if "/v1" in path or parsed.port == 8080:
        return True
    if parsed.port in (None, 11434):
        return False
    origin = f"{parsed.scheme or 'http'}://{parsed.hostname}:{parsed.port}"
    if _probe_json(f"{origin}/api/tags"):
        return False
    return _probe_json(f"{origin}/v1/models")


def _openai_model_names(listed: Any) -> List[str]:
    rows = []
    if isinstance(listed, dict):
        rows = listed.get("data") or listed.get("models") or []
    names: List[str] = []
    for item in rows or []:
        name = ""
        if isinstance(item, dict):
            name = str(item.get("id") or item.get("name") or item.get("model") or "")
        elif item:
            name = str(item)
        if name:
            names.append(name)
    return names


def _openai_chat_json_object(
    *,
    host: str,
    model: str,
    messages: Sequence[Dict[str, str]],
    options: Optional[Dict[str, Any]] = None,
    allow_prose: bool = False,
) -> Any:
    chat_options = options or {"temperature": 0.1, "top_p": 0.8}
    url = openai_compatible_base(host).rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": list(messages),
        "temperature": chat_options.get("temperature", 0.1),
        "top_p": chat_options.get("top_p", 0.8),
    }
    response = _http_json(url, payload, timeout=120.0)
    choices = response.get("choices") if isinstance(response, dict) else None
    message = {}
    if choices:
        first = choices[0] if isinstance(choices[0], dict) else {}
        message = first.get("message") or {}
    last_text = ""
    if isinstance(message, dict):
        last_text = str(message.get("content") or message.get("reasoning") or "")
    try:
        parsed = parse_model_json(last_text)
    except Exception as exc:
        if allow_prose and _looks_like_prompt_prose(last_text):
            return {"prompt": _THINK_RE.sub("", last_text).strip()}
        snippet = (last_text or "")[:400]
        raise RuntimeError(
            f"OpenAI-compatible server did not return usable JSON ({exc})"
            + (f" Last text: {snippet!r}" if snippet else "")
        ) from exc
    if isinstance(parsed, dict):
        return parsed
    if allow_prose and _looks_like_prompt_prose(last_text):
        return {"prompt": _THINK_RE.sub("", last_text).strip()}
    raise RuntimeError(
        f"OpenAI-compatible JSON was {type(parsed).__name__}, not an object"
    )


def _looks_like_prompt_prose(text: str) -> bool:
    stripped = _THINK_RE.sub("", str(text or "")).strip()
    stripped = _FENCE_RE.sub("", stripped).strip()
    if len(stripped) < 40:
        return False
    if stripped.lstrip().startswith("{"):
        return False
    return True


def chat_json_object(
    *,
    host: str,
    model: str,
    messages: Sequence[Dict[str, str]],
    options: Optional[Dict[str, Any]] = None,
    allow_prose: bool = False,
) -> Any:
    """Chat with Qwen the same way prompt enhancement does, then parse JSON.

    Nested JSON-schema `format=` is skipped. Qwen3 often fails that grammar and
    returns empty content, which previously looked like a silent first-sentence
    fallback with almost no GPU use.
    """
    if is_openai_compatible_host(host):
        return _openai_chat_json_object(
            host=host,
            model=model,
            messages=messages,
            options=options,
            allow_prose=allow_prose,
        )
    client = make_ollama_client(host)
    chat_options = options or {"temperature": 0.1, "top_p": 0.8}
    errors: List[str] = []
    last_text = ""
    for fmt in ("json", None):
        kwargs: Dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "options": chat_options,
            "think": False,
        }
        if fmt is not None:
            kwargs["format"] = fmt
        try:
            response = client.chat(**kwargs)
        except TypeError:
            kwargs.pop("think", None)
            try:
                response = client.chat(**kwargs)
            except Exception as exc:
                errors.append(f"format={fmt!r}: {exc}")
                continue
        except Exception as exc:
            errors.append(f"format={fmt!r}: {exc}")
            continue
        last_text = response_text(response)
        try:
            payload = parse_model_json(last_text)
        except Exception as exc:
            if allow_prose and _looks_like_prompt_prose(last_text):
                return {"prompt": _THINK_RE.sub("", last_text).strip()}
            errors.append(f"format={fmt!r} parse: {exc}")
            continue
        if isinstance(payload, dict):
            return payload
        if allow_prose and _looks_like_prompt_prose(last_text):
            return {"prompt": _THINK_RE.sub("", last_text).strip()}
        errors.append(f"format={fmt!r}: JSON was {type(payload).__name__}, not an object")
    snippet = (last_text or "")[:400]
    detail = " | ".join(errors) or "no response"
    raise RuntimeError(
        f"Qwen did not return usable JSON ({detail})"
        + (f" Last text: {snippet!r}" if snippet else "")
    )


def _model_names(listed: Any) -> List[str]:
    models = getattr(listed, "models", None)
    if models is None and isinstance(listed, dict):
        models = listed.get("models") or []
    names: List[str] = []
    for item in models or []:
        name = getattr(item, "model", None) or getattr(item, "name", None)
        if not name and isinstance(item, dict):
            name = item.get("model") or item.get("name")
        if name:
            names.append(str(name))
    return names


def model_is_available(names: List[str], model: str) -> bool:
    wanted = str(model or "").strip()
    if not wanted:
        return False
    return any(wanted == name or wanted in name or name.startswith(wanted) for name in names)


def ensure_ollama_ready(host: str, model: str) -> List[str]:
    """Raise a user-facing error if Ollama is down or the model is missing."""
    host = normalize_ollama_host(host)
    model = str(model or "").strip() or "qwen3:8b"
    if is_openai_compatible_host(host):
        base = openai_compatible_base(host)
        try:
            listed = _http_json(base.rstrip("/") + "/models", timeout=10.0)
        except Exception as exc:
            raise RuntimeError(
                f"Cannot reach the OpenAI-compatible server at {base} "
                f"({type(exc).__name__}: {exc}). "
                f"Qwen beat extraction uses that host. If the model works from another "
                f"tool, check the host in Settings."
            ) from exc
        names = _openai_model_names(listed)
        if names and not model_is_available(names, model):
            available = ", ".join(names)
            raise RuntimeError(
                f"The OpenAI-compatible server is running at {base}, but model "
                f"'{model}' is not installed. Available models: {available}."
            )
        return names
    try:
        client = make_ollama_client(host)
        listed = client.list()
    except Exception as exc:
        raise RuntimeError(
            f"Cannot reach Ollama at {host} ({type(exc).__name__}: {exc}). "
            f"Qwen beat extraction uses that host. If Qwen works from another "
            f"tool, check the Ollama host in Settings."
        ) from exc
    names = _model_names(listed)
    if not model_is_available(names, model):
        available = ", ".join(names) if names else "none"
        raise RuntimeError(
            f"Ollama is running at {host}, but model '{model}' is not installed. "
            f"Available models: {available}. Run: ollama pull {model}"
        )
    return names
