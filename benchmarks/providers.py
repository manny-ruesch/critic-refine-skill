"""Stdlib-only LLM provider clients for critic-refine A/B/C benchmarks.

Supports mock (deterministic offline), Google Gemini, Anthropic Messages,
and OpenAI-compatible Chat Completions endpoints via urllib.request.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import random
import sys
import time
from typing import Any
import urllib.error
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
            with urllib.request.urlopen(request, timeout=timeout_s) as resp:
                raw_bytes = resp.read()
            decoded = raw_bytes.decode("utf-8", errors="replace")
            return json.loads(decoded), None
        except urllib.error.HTTPError as exc:
            status = exc.code
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:500]
            except OSError:
                err_body = ""
            finally:
                exc.close()
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            if status in RETRIABLE_HTTP_STATUS and attempt < max_retries:
                time.sleep(_compute_backoff(attempt, retry_after))
                continue
            detail = _sanitize_error(f"HTTP {status}: {err_body}".strip(), secret)
            return None, detail
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            if attempt < max_retries and not isinstance(exc, json.JSONDecodeError):
                time.sleep(_compute_backoff(attempt, None))
                continue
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


def _call_gemini(
    *,
    system_prompt: str,
    user_prompt: str,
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

    resolved_base = (base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    url = f"{resolved_base}/models/{model}:generateContent"
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": float(temperature)},
    }
    if system_prompt:
        payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

    t0 = time.perf_counter()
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
            input_tokens=None,
            output_tokens=None,
            thinking_tokens=None,
            wall_time_s=wall_time_s,
            provider="gemini",
            model=model,
            error=err or "Unknown Gemini API error",
        )

    usage = data.get("usageMetadata") or {}
    in_tok = usage.get("promptTokenCount")
    out_tok = usage.get("candidatesTokenCount")
    think_tok = usage.get("thoughtsTokenCount")

    candidates = data.get("candidates") or []
    text_parts: list[str] = []
    if candidates:
        content = candidates[0].get("content") or {}
        for part in content.get("parts") or []:
            if isinstance(part, dict) and not part.get("thought") and isinstance(part.get("text"), str):
                text_parts.append(part["text"])

    raw_text = "".join(text_parts)
    if not raw_text:
        finish_reason = candidates[0].get("finishReason") if candidates else data.get("promptFeedback")
        return LLMResponse(
            raw_text="",
            input_tokens=in_tok,
            output_tokens=out_tok,
            thinking_tokens=think_tok,
            wall_time_s=wall_time_s,
            provider="gemini",
            model=model,
            error=f"Empty Gemini response (detail={finish_reason!r})",
        )

    return LLMResponse(
        raw_text=raw_text,
        input_tokens=in_tok,
        output_tokens=out_tok,
        thinking_tokens=think_tok,
        wall_time_s=wall_time_s,
        provider="gemini",
        model=model,
        error=None,
    )


def _call_anthropic(
    *,
    system_prompt: str,
    user_prompt: str,
    model: str,
    temperature: float,
    timeout_s: float,
    max_retries: int,
) -> LLMResponse:
    """Call Anthropic Messages REST API using ANTHROPIC_API_KEY."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY environment variable is not set")

    url = "https://api.anthropic.com/v1/messages"
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": 8192,
        "temperature": float(temperature),
        "messages": [{"role": "user", "content": user_prompt}],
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
    user_prompt: str,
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

    resolved_base = (base_url or "https://api.openai.com/v1").rstrip("/")
    url = f"{resolved_base}/chat/completions"

    messages: list[dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_prompt})

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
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
    """Dispatch prompt execution to the selected LLM provider."""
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
    if normalized == "gemini":
        return _call_gemini(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model=resolved_model,
            temperature=temperature,
            base_url=base_url,
            timeout_s=timeout_s,
            max_retries=max_retries,
        )
    if normalized == "anthropic":
        return _call_anthropic(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model=resolved_model,
            temperature=temperature,
            timeout_s=timeout_s,
            max_retries=max_retries,
        )
    return _call_openai(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        model=resolved_model,
        temperature=temperature,
        base_url=base_url,
        timeout_s=timeout_s,
        max_retries=max_retries,
    )
