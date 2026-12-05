"""Stdlib-only LLM provider clients for critic-refine A/B/C benchmarks.

Supports mock (deterministic offline), Google Gemini, Anthropic Messages,
and OpenAI-compatible Chat Completions endpoints via urllib.request.
"""

from __future__ import annotations

from dataclasses import dataclass
import http.client
import inspect
import ipaddress
import json
import os
import random
import re
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

DEFAULT_MODELS: dict[str, str] = {
    "mock": "mock-deterministic-v1",
    "gemini": "gemini-2.5-flash",
    "anthropic": "claude-sonnet-4-20250514",
    "openai": "gpt-4o-mini",
}

RETRIABLE_HTTP_STATUS = frozenset({429, 500, 502, 503, 504, 529})
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")
_STDLIB_URLOPEN = urllib.request.urlopen


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP redirects so API credential headers cannot leak cross-origin."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        del newurl, msg
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP redirect ({code}) blocked for credential safety",
            headers,
            fp,
        )


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """Normalized provider response including usage and timing telemetry."""

    raw_text: str
    input_tokens: int | None
    output_tokens: int | None
    thinking_tokens: int | None
    wall_time_s: float
    provider: str
    model: str
    error: str | None = None


def _sanitize_error(message: str, *secrets: str | None) -> str:
    """Scrub any API keys from error messages before returning or persisting."""
    cleaned = message
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _is_loopback_host(hostname: str | None) -> bool:
    """Return True only when hostname resolves syntactically to localhost or loopback IP."""
    if not hostname:
        return False
    host = hostname.strip().lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_base_url(base_url: str, *, has_api_key: bool) -> str:
    """Validate --base-url scheme, authority, and transport security."""
    raw = base_url.strip()
    if not raw or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError("Invalid base_url: must be non-empty without whitespace or control chars")

    parsed = urllib.parse.urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported base_url scheme {parsed.scheme!r}; expected http or https")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError("Invalid base_url: missing host")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("Invalid base_url: embedded credentials are not allowed")
    if parsed.query or parsed.fragment:
        raise ValueError("Invalid base_url: query strings and fragments are not allowed")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid base_url port: {exc}") from exc

    if scheme == "http" and has_api_key and not _is_loopback_host(parsed.hostname):
        raise ValueError(
            "Refusing to send API credentials over cleartext http:// to non-loopback host"
        )
    return raw.rstrip("/")


def _validate_model_name(model: str) -> str:
    """Validate model identifier against path traversal and URL injection."""
    cleaned = model.strip()
    if (
        not cleaned
        or not _MODEL_NAME_RE.match(cleaned)
        or ".." in cleaned
        or cleaned.startswith("/")
        or cleaned.endswith("/")
        or "//" in cleaned
    ):
        raise ValueError(f"Invalid model identifier: {model!r}")
    return cleaned


def _read_bounded(stream: Any, max_bytes: int, *, truncate: bool = False) -> bytes:
    """Read up to max_bytes from stream; either truncate or raise ValueError on overflow."""
    read_fn = stream.read
    accepts_size = True
    try:
        params = inspect.signature(read_fn).parameters.values()
        accepts_size = any(
            p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.VAR_POSITIONAL)
            for p in params
        )
    except (ValueError, TypeError):
        accepts_size = True

    data = read_fn(max_bytes + 1) if accepts_size else read_fn()
    if data is None:
        return b""
    if len(data) > max_bytes:
        if truncate:
            return data[:max_bytes]
        raise ValueError(f"HTTP response exceeded {max_bytes} byte limit")
    return data


def _open_request(request: urllib.request.Request, *, timeout_s: float) -> Any:
    """Open URL using non-redirecting opener unless urlopen is patched in tests."""
    if urllib.request.urlopen is not _STDLIB_URLOPEN:
        return urllib.request.urlopen(request, timeout=timeout_s)
    return _NO_REDIRECT_OPENER.open(request, timeout=timeout_s)


def _estimate_tokens(text: str) -> int:
    """Deterministic coarse token estimate for offline mock telemetry."""
    return max(1, (len(text) + 3) // 4)


def _compute_backoff(attempt: int, retry_after_header: str | None) -> float:
    """Compute bounded exponential backoff with jitter."""
    if retry_after_header:
        try:
            parsed = float(retry_after_header.strip())
            if parsed > 0:
                return min(30.0, max(0.5, parsed))
        except ValueError:
            pass
    base = float(2**attempt)
    jitter = random.uniform(0.0, 0.5)
    return min(30.0, base + jitter)


def _post_json_with_backoff(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    *,
    timeout_s: float,
    max_retries: int,
    secret: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """POST JSON payload using urllib.request with exponential backoff on 429/5xx."""
    body = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json", **headers}

    for attempt in range(max_retries + 1):
        request = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
        try:
            with _open_request(request, timeout_s=timeout_s) as resp:
                raw_bytes = _read_bounded(resp, MAX_RESPONSE_BYTES)
            decoded = raw_bytes.decode("utf-8", errors="replace")
            return json.loads(decoded), None
        except urllib.error.HTTPError as exc:
            status = exc.code
            err_body = ""
            try:
                err_body = _read_bounded(exc, MAX_ERROR_BYTES, truncate=True).decode(
                    "utf-8", errors="replace"
                )[:500]
            except (OSError, http.client.HTTPException):
                err_body = ""
            finally:
                exc.close()
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            if status in RETRIABLE_HTTP_STATUS and attempt < max_retries:
                time.sleep(_compute_backoff(attempt, retry_after))
                continue
            reason = getattr(exc, "reason", None) or getattr(exc, "msg", "") or ""
            if err_body:
                raw_msg = f"HTTP {status}: {err_body}"
            elif reason:
                raw_msg = f"HTTP {status}: {reason}"
            else:
                raw_msg = f"HTTP {status}"
            detail = _sanitize_error(raw_msg.strip(), secret)
            return None, detail
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            http.client.HTTPException,
            OSError,
        ) as exc:
            if attempt < max_retries and not isinstance(
                exc, (json.JSONDecodeError, http.client.InvalidURL)
            ):
                time.sleep(_compute_backoff(attempt, None))
                continue
            detail = _sanitize_error(f"{type(exc).__name__}: {exc}", secret)
            return None, detail
        except ValueError as exc:
            detail = _sanitize_error(f"{type(exc).__name__}: {exc}", secret)
            return None, detail

    return None, "Exhausted maximum retries"


def _render_mock_arm_c(task: BenchmarkTask) -> str:
    """Build a deterministic contract-compliant 4-block critic-refine response."""
    category_map = {
        "concurrency": "Concurrency",
        "security": "Security",
        "performance": "Performance",
        "edge_case": "Edge-Case",
        "control": "Reliability",
    }
    finding_cat = category_map.get(task.category, "Reliability")
    persona_map = {
        "concurrency": "Principal Concurrency & Systems Engineer",
        "security": "Lead Application Security Architect",
        "performance": "Staff Performance & Data Structures Engineer",
        "edge_case": "Principal Financial & Invariants Engineer",
        "control": "Staff Python Verification Engineer",
    }
    persona = persona_map.get(task.category, "Staff Python Verification Engineer")
    mode_note = f" | `Focus: {task.mode}`" if task.mode else ""

    return "\n".join(
        [
            f"### 1. Audit Report (`Persona: {persona}` | `Audit Mode: Standard`{mode_note})",
            f"- **[BLOCKER] [{finding_cat}]**: Unhardened Draft v1 failed adversarial invariant checks under hostile inputs -> **Injected hardened boundary, concurrency, and precision guards in Block 3**.",
            "- **Checked & Cleared:** Happy-path functional contract, public signature compatibility, and Python 3.10+ stdlib-only compliance.",
            "",
            "### 2. Trade-offs (Judge)",
            "- **[Invariant Safety & Determinism] vs [Minimal Code Footprint]**: Added defensive validation and explicit resource/algorithmic bounds at modest implementation verbosity.",
            "",
            "### 3. Validated Solution (Production-Ready)",
            "```python",
            task.gold_ref.rstrip(),
            "```",
            "",
            "### 4. Confidence Score & Residual Risks (Judge)",
            "- **Confidence Score: `85/100`** — `100 - 15 (Mental-Only (no exec env)) = 85/100`",
            "- **Verification Status:** `Mental-Only (no exec env)`",
            "- **Production Monitoring Alerts:**",
            "  1. **[Validation Rejection Rate]**: Alert if `ValueError` rejections exceed 1% of requests over a 5-minute window.",
            "  2. **[Scale & Latency Ceiling]**: Alert if P99 latency or memory footprint breaches baseline SLA under burst load.",
        ]
    )


def _call_mock(
    *,
    system_prompt: str,
    user_prompt: str,
    model: str,
    arm: str,
    task: BenchmarkTask | None,
) -> LLMResponse:
    """Deterministic offline provider returning calibrated reference code per arm."""
    t0 = time.perf_counter()
    if task is None:
        raise ValueError("Mock provider requires a BenchmarkTask instance")

    normalized_arm = arm.strip().upper()
    if normalized_arm == "A":
        raw_text = f"```python\n{task.naive_ref.rstrip()}\n```"
    elif normalized_arm == "B":
        raw_text = (
            "Draft reviewed for bugs, security issues, and edge cases.\n\n"
            f"```python\n# Self-reviewed implementation\n{task.naive_ref.rstrip()}\n```"
        )
    elif normalized_arm == "C":
        raw_text = _render_mock_arm_c(task)
    else:
        raise ValueError(f"Unsupported arm for mock provider: {arm!r}")

    wall_time_s = round(time.perf_counter() - t0, 6)
    return LLMResponse(
        raw_text=raw_text,
        input_tokens=_estimate_tokens(system_prompt + "\n" + user_prompt),
        output_tokens=_estimate_tokens(raw_text),
        thinking_tokens=0,
        wall_time_s=wall_time_s,
        provider="mock",
        model=model,
        error=None,
    )


def _normalize_chat_messages(messages: list[dict[str, str]] | tuple[dict[str, str], ...]) -> list[dict[str, str]]:
    """Validate and normalize multi-turn chat messages."""
    if not messages:
        raise ValueError("messages must be non-empty")
    normalized: list[dict[str, str]] = []
    for msg in messages:
        role = str(msg.get("role", "")).strip().lower()
        content = msg.get("content")
        if role not in ("user", "assistant"):
            raise ValueError(f"Unsupported chat role {role!r}; expected 'user' or 'assistant'")
        if not isinstance(content, str) or not content:
            raise ValueError("Chat message 'content' must be a non-empty string")
        normalized.append({"role": role, "content": content})
    return normalized


_GEMINI_MALFORMED_CALL_MAX_RETRIES = 2
_GEMINI_PLAIN_TEXT_REMINDER = (
    "IMPORTANT FORMAT REMINDER: Reply ONLY in plain text using the requested XML tags "
    "(<action>, <solution_code>, <test_code>, <status>, <checked_paths>, <summary>). "
    "NEVER invoke native API function calling, tool-call blocks, or JSON tool schemas."
)


def _add_optional_token(acc: int | None, value: Any) -> int | None:
    """Accumulate optional integer token counts across retry attempts."""
    if isinstance(value, int) and not isinstance(value, bool):
        return (acc or 0) + value
    return acc


def _build_gemini_payload(
    *,
    system_prompt: str,
    messages: list[dict[str, str]],
    temperature: float,
    plain_text_reminder: bool = False,
) -> dict[str, Any]:
    """Build Gemini generateContent payload, optionally appending a plain-text reminder."""
    contents = [
        {
            "role": "model" if msg["role"] == "assistant" else "user",
            "parts": [{"text": msg["content"]}],
        }
        for msg in messages
    ]
    if plain_text_reminder:
        if contents and contents[-1]["role"] == "user":
            contents[-1]["parts"].append({"text": _GEMINI_PLAIN_TEXT_REMINDER})
        else:
            contents.append({"role": "user", "parts": [{"text": _GEMINI_PLAIN_TEXT_REMINDER}]})

    sys_text = system_prompt
    if plain_text_reminder:
        sys_text = (
            f"{system_prompt.rstrip()}\n\n{_GEMINI_PLAIN_TEXT_REMINDER}"
            if system_prompt.strip()
            else _GEMINI_PLAIN_TEXT_REMINDER
        )

    payload: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {"temperature": float(temperature)},
    }
    if sys_text:
        payload["systemInstruction"] = {"parts": [{"text": sys_text}]}
    return payload


def _call_gemini(
    *,
    system_prompt: str,
    messages: list[dict[str, str]],
    model: str,
    temperature: float,
    base_url: str | None = None,
    timeout_s: float,
    max_retries: int,
) -> LLMResponse:
    """Call Google Generative Language (or custom Vertex Express --base-url) REST API."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise ValueError("GEMINI_API_KEY environment variable is not set")

    safe_model = _validate_model_name(model)
    resolved_base = (
        _validate_base_url(base_url, has_api_key=bool(api_key))
        if base_url is not None
        else "https://generativelanguage.googleapis.com/v1beta"
    )
    url = f"{resolved_base}/models/{safe_model}:generateContent"

    t0 = time.perf_counter()
    acc_in: int | None = None
    acc_out: int | None = None
    acc_think: int | None = None

    for malformed_attempt in range(_GEMINI_MALFORMED_CALL_MAX_RETRIES + 1):
        payload = _build_gemini_payload(
            system_prompt=system_prompt,
            messages=messages,
            temperature=temperature,
            plain_text_reminder=malformed_attempt > 0,
        )
        data, err = _post_json_with_backoff(
            url,
            headers={"x-goog-api-key": api_key},
            payload=payload,
            timeout_s=timeout_s,
            max_retries=max_retries,
            secret=api_key,
        )
        wall_time_s = round(time.perf_counter() - t0, 4)

        if err is not None or data is None:
            return LLMResponse(
                raw_text="",
                input_tokens=acc_in,
                output_tokens=acc_out,
                thinking_tokens=acc_think,
                wall_time_s=wall_time_s,
                provider="gemini",
                model=model,
                error=err or "Unknown Gemini API error",
            )

        usage = data.get("usageMetadata") or {}
        acc_in = _add_optional_token(acc_in, usage.get("promptTokenCount"))
        acc_out = _add_optional_token(acc_out, usage.get("candidatesTokenCount"))
        acc_think = _add_optional_token(acc_think, usage.get("thoughtsTokenCount"))

        candidates = data.get("candidates") or []
        text_parts: list[str] = []
        if candidates:
            content = candidates[0].get("content") or {}
            for part in content.get("parts") or []:
                if isinstance(part, dict) and not part.get("thought") and isinstance(part.get("text"), str):
                    text_parts.append(part["text"])

        raw_text = "".join(text_parts)
        if raw_text:
            return LLMResponse(
                raw_text=raw_text,
                input_tokens=acc_in,
                output_tokens=acc_out,
                thinking_tokens=acc_think,
                wall_time_s=wall_time_s,
                provider="gemini",
                model=model,
                error=None,
            )

        finish_reason = candidates[0].get("finishReason") if candidates else data.get("promptFeedback")
        is_malformed_call = str(finish_reason or "").strip().upper() == "MALFORMED_FUNCTION_CALL"
        if is_malformed_call and malformed_attempt < _GEMINI_MALFORMED_CALL_MAX_RETRIES:
            time.sleep(0.5 * (malformed_attempt + 1))
            continue

        return LLMResponse(
            raw_text="",
            input_tokens=acc_in,
            output_tokens=acc_out,
            thinking_tokens=acc_think,
            wall_time_s=wall_time_s,
            provider="gemini",
            model=model,
            error=f"Empty Gemini response (detail={finish_reason!r})",
        )

    wall_time_s = round(time.perf_counter() - t0, 4)
    return LLMResponse(
        raw_text="",
        input_tokens=acc_in,
        output_tokens=acc_out,
        thinking_tokens=acc_think,
        wall_time_s=wall_time_s,
        provider="gemini",
        model=model,
        error="Empty Gemini response (detail='MALFORMED_FUNCTION_CALL')",
    )


def _call_anthropic(
    *,
    system_prompt: str,
    messages: list[dict[str, str]],
    model: str,
    temperature: float,
    base_url: str | None = None,
    timeout_s: float,
    max_retries: int,
) -> LLMResponse:
    """Call Anthropic Messages REST API using ANTHROPIC_API_KEY."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY environment variable is not set")

    safe_model = _validate_model_name(model)
    if base_url is not None:
        resolved_base = _validate_base_url(base_url, has_api_key=bool(api_key))
        url = (
            resolved_base
            if resolved_base.endswith("/messages")
            else f"{resolved_base}/messages"
        )
    else:
        url = "https://api.anthropic.com/v1/messages"
    payload: dict[str, Any] = {
        "model": safe_model,
        "max_tokens": 8192,
        "temperature": float(temperature),
        "messages": [{"role": msg["role"], "content": msg["content"]} for msg in messages],
    }
    if system_prompt:
        payload["system"] = system_prompt

    t0 = time.perf_counter()
    data, err = _post_json_with_backoff(
        url,
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
        payload=payload,
        timeout_s=timeout_s,
        max_retries=max_retries,
        secret=api_key,
    )
    wall_time_s = round(time.perf_counter() - t0, 4)

    if err is not None or data is None:
        return LLMResponse(
            raw_text="",
            input_tokens=None,
            output_tokens=None,
            thinking_tokens=None,
            wall_time_s=wall_time_s,
            provider="anthropic",
            model=model,
            error=err or "Unknown Anthropic API error",
        )

    usage = data.get("usage") or {}
    in_tok = usage.get("input_tokens")
    out_tok = usage.get("output_tokens")

    text_blocks = [
        block.get("text", "")
        for block in (data.get("content") or [])
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    raw_text = "".join(text_blocks)
    if not raw_text:
        return LLMResponse(
            raw_text="",
            input_tokens=in_tok,
            output_tokens=out_tok,
            thinking_tokens=None,
            wall_time_s=wall_time_s,
            provider="anthropic",
            model=model,
            error=f"Empty Anthropic response (stop_reason={data.get('stop_reason')!r})",
        )

    return LLMResponse(
        raw_text=raw_text,
        input_tokens=in_tok,
        output_tokens=out_tok,
        thinking_tokens=None,
        wall_time_s=wall_time_s,
        provider="anthropic",
        model=model,
        error=None,
    )


def _call_openai(
    *,
    system_prompt: str,
    messages: list[dict[str, str]],
    model: str,
    temperature: float,
    base_url: str | None,
    timeout_s: float,
    max_retries: int,
) -> LLMResponse:
    """Call OpenAI-compatible Chat Completions API (supports custom --base-url)."""
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key and not base_url:
        raise ValueError("OPENAI_API_KEY environment variable is not set")

    safe_model = _validate_model_name(model)
    resolved_base = (
        _validate_base_url(base_url, has_api_key=bool(api_key))
        if base_url is not None
        else "https://api.openai.com/v1"
    )
    url = f"{resolved_base}/chat/completions"

    chat_messages: list[dict[str, str]] = []
    if system_prompt:
        chat_messages.append({"role": "system", "content": system_prompt})
    chat_messages.extend({"role": msg["role"], "content": msg["content"]} for msg in messages)

    payload: dict[str, Any] = {
        "model": safe_model,
        "messages": chat_messages,
        "temperature": float(temperature),
    }

    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    t0 = time.perf_counter()
    data, err = _post_json_with_backoff(
        url,
        headers=headers,
        payload=payload,
        timeout_s=timeout_s,
        max_retries=max_retries,
        secret=api_key,
    )
    wall_time_s = round(time.perf_counter() - t0, 4)

    if err is not None or data is None:
        return LLMResponse(
            raw_text="",
            input_tokens=None,
            output_tokens=None,
            thinking_tokens=None,
            wall_time_s=wall_time_s,
            provider="openai",
            model=model,
            error=err or "Unknown OpenAI API error",
        )

    usage = data.get("usage") or {}
    in_tok = usage.get("prompt_tokens")
    out_tok = usage.get("completion_tokens")
    details = usage.get("completion_tokens_details") or {}
    think_tok = details.get("reasoning_tokens")

    choices = data.get("choices") or []
    raw_text = ""
    if choices:
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, str):
            raw_text = content
        elif isinstance(content, list):
            raw_text = "".join(
                item.get("text", "")
                for item in content
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            )

    if not raw_text:
        finish_reason = choices[0].get("finish_reason") if choices else None
        return LLMResponse(
            raw_text="",
            input_tokens=in_tok,
            output_tokens=out_tok,
            thinking_tokens=think_tok,
            wall_time_s=wall_time_s,
            provider="openai",
            model=model,
            error=f"Empty OpenAI response (finish_reason={finish_reason!r})",
        )

    return LLMResponse(
        raw_text=raw_text,
        input_tokens=in_tok,
        output_tokens=out_tok,
        thinking_tokens=think_tok,
        wall_time_s=wall_time_s,
        provider="openai",
        model=model,
        error=None,
    )


def generate_chat(
    provider: str,
    *,
    system_prompt: str,
    messages: list[dict[str, str]] | tuple[dict[str, str], ...],
    model: str | None = None,
    temperature: float = 0.2,
    base_url: str | None = None,
    timeout_s: float = 120.0,
    max_retries: int = 4,
) -> LLMResponse:
    """Dispatch multi-turn chat execution to the selected remote/local LLM provider."""
    normalized = provider.strip().lower()
    if normalized not in DEFAULT_MODELS or normalized == "mock":
        raise ValueError(
            f"Unsupported chat provider {provider!r}; expected one of ('gemini', 'anthropic', 'openai')"
        )
    resolved_model = (model or "").strip() or DEFAULT_MODELS[normalized]
    norm_messages = _normalize_chat_messages(messages)

    if normalized == "gemini":
        return _call_gemini(
            system_prompt=system_prompt,
            messages=norm_messages,
            model=resolved_model,
            temperature=temperature,
            base_url=base_url,
            timeout_s=timeout_s,
            max_retries=max_retries,
        )
    if normalized == "anthropic":
        return _call_anthropic(
            system_prompt=system_prompt,
            messages=norm_messages,
            model=resolved_model,
            temperature=temperature,
            base_url=base_url,
            timeout_s=timeout_s,
            max_retries=max_retries,
        )
    return _call_openai(
        system_prompt=system_prompt,
        messages=norm_messages,
        model=resolved_model,
        temperature=temperature,
        base_url=base_url,
        timeout_s=timeout_s,
        max_retries=max_retries,
    )


def generate(
    provider: str,
    *,
    system_prompt: str,
    user_prompt: str,
    model: str | None = None,
    temperature: float = 0.2,
    base_url: str | None = None,
    arm: str = "A",
    task: BenchmarkTask | None = None,
    timeout_s: float = 120.0,
    max_retries: int = 4,
) -> LLMResponse:
    """Dispatch single-turn prompt execution to the selected LLM provider."""
    normalized = provider.strip().lower()
    if normalized not in DEFAULT_MODELS:
        raise ValueError(
            f"Unknown provider {provider!r}; expected one of {tuple(DEFAULT_MODELS)}"
        )
    resolved_model = (model or "").strip() or DEFAULT_MODELS[normalized]

    if normalized == "mock":
        return _call_mock(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model=resolved_model,
            arm=arm,
            task=task,
        )
    return generate_chat(
        normalized,
        system_prompt=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
        model=resolved_model,
        temperature=temperature,
        base_url=base_url,
        timeout_s=timeout_s,
        max_retries=max_retries,
    )
