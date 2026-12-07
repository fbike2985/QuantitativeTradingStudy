"""Universal multi-provider LLM adapter with auto-detection, model discovery, and reasoning capability mapping.

Inspired by Cherry Studio (model capability registry), LiteLLM (unified reasoning_effort translation),
and OpenRouter / One-API (OpenAI-compatible endpoint standardization).
"""

from __future__ import annotations

import ssl
import time
from typing import Any

import httpx


DOMESTIC_PROVIDERS = {"deepseek", "siliconflow", "dashscope", "moonshot"}


def _http_request(
    method: str,
    url: str,
    headers: dict[str, str],
    provider: str = "",
    json_body: dict[str, Any] | None = None,
    timeout: float = 120.0,
) -> httpx.Response:
    """Resilient HTTP helper avoiding proxy SSL EOF drops.

    - Domestic China AI endpoints (DeepSeek/SiliconFlow/DashScope/Moonshot) try direct TLS first
      (bypassing local Clash/proxy nodes that frequently reset long-running reasoning connections),
      falling back to system proxy only if direct fails.
    - Overseas endpoints use system proxy with automatic retry on transient SSL/transport EOF errors.
    """
    req_headers = dict(headers)
    req_headers.setdefault("Connection", "close")
    is_domestic = provider in DOMESTIC_PROVIDERS
    plans: list[bool] = [False, False, True] if is_domestic else [True, True]

    last_exc: Exception | None = None
    for idx, trust_env in enumerate(plans):
        try:
            with httpx.Client(timeout=timeout, trust_env=trust_env, http2=False) as client:
                if method.upper() == "GET":
                    return client.get(url, headers=req_headers)
                return client.post(url, headers=req_headers, json=json_body)
        except (httpx.TransportError, ssl.SSLError, OSError) as exc:
            last_exc = exc
            if idx + 1 < len(plans):
                time.sleep(0.8)
                continue
            raise
    assert last_exc is not None
    raise last_exc


PROVIDERS: dict[str, dict[str, str]] = {
    "auto": {"id": "auto", "name": "自动识别厂商", "base_url": "", "protocol": "auto"},
    "deepseek": {"id": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "protocol": "openai_chat"},
    "openai": {"id": "openai", "name": "OpenAI", "base_url": "https://api.openai.com/v1", "protocol": "openai_responses"},
    "gemini": {"id": "gemini", "name": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "protocol": "openai_chat"},
    "openrouter": {"id": "openrouter", "name": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "protocol": "openai_chat"},
    "anthropic": {"id": "anthropic", "name": "Anthropic Claude", "base_url": "https://api.anthropic.com/v1", "protocol": "anthropic"},
    "siliconflow": {"id": "siliconflow", "name": "硅基流动 SiliconFlow", "base_url": "https://api.siliconflow.cn/v1", "protocol": "openai_chat"},
    "dashscope": {"id": "dashscope", "name": "阿里云百炼 (通义千问)", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "protocol": "openai_chat"},
    "moonshot": {"id": "moonshot", "name": "月之暗面 Kimi", "base_url": "https://api.moonshot.cn/v1", "protocol": "openai_chat"},
    "custom": {"id": "custom", "name": "自定义中转站 (OpenAI 兼容)", "base_url": "", "protocol": "openai_chat"},
}

THINKING_BUDGETS = {"low": 2048, "medium": 6144, "high": 12288}


def list_providers() -> list[dict[str, str]]:
    return [{"id": v["id"], "name": v["name"], "base_url": v["base_url"]} for v in PROVIDERS.values()]


def describe_model(model_id: str, provider: str = "") -> dict[str, Any]:
    """Infer reasoning capability & UI effort options for any discovered model ID."""
    mid = model_id.lower()

    # Fixed native reasoning models (cannot accept reasoning_effort param, always think deeply)
    if any(k in mid for k in ("deepseek-reasoner", "deepseek-r1", "qwq", "qvq", "kimi-k2-thinking", "o1-mini", "o1-preview")):
        return {
            "id": model_id,
            "reasoning_mode": "fixed_reasoning",
            "supported_efforts": ["high"],
            "badge": "原生深度思考",
            "priority": 95,
        }

    # Configurable reasoning_effort models (OpenAI GPT-5/6/o-series, Gemini 2.5/3, Claude 3.7+/4, Grok 3/4, Qwen3)
    if (
        any(k in mid for k in ("gpt-6", "gpt-5", "astra", "o3", "o4", "o1", "gemini-2.5", "gemini-3", "claude-3-7", "claude-3.7", "claude-4", "claude-sonnet-4", "claude-opus-4", "grok-3", "grok-4", "qwen3"))
        and "nano" not in mid
        and "embedding" not in mid
        and "image" not in mid
        and "audio" not in mid
        and "tts" not in mid
        and "whisper" not in mid
    ):
        prio = 100 if any(k in mid for k in ("astra", "gpt-6.2", "pro", "opus", "sonnet-4", "o3")) else 85
        return {
            "id": model_id,
            "reasoning_mode": "effort",
            "supported_efforts": ["high", "medium", "low"],
            "badge": "支持强度调节",
            "priority": prio,
        }

    # Standard fast chat models (no reasoning_effort param sent)
    prio = 70 if any(k in mid for k in ("deepseek-chat", "gpt-4o", "claude-3-5", "qwen-max", "qwen-plus", "kimi", "gemini-2.0")) else 40
    return {
        "id": model_id,
        "reasoning_mode": "standard",
        "supported_efforts": [],
        "badge": "标准快速模式",
        "priority": prio,
    }


def _is_chat_model(model_id: str) -> bool:
    """Filter out obvious non-text models (embeddings, audio, image, moderation, whisper)."""
    mid = model_id.lower()
    banned = (
        "embedding", "whisper", "tts", "dall-e", "gpt-image", "moderation",
        "transcribe", "realtime", "audio", "sora", "babbage", "davinci",
        "rerank", "flux", "sdxl", "kolors", "speech", "veo", "imagen",
    )
    return not any(b in mid for b in banned)


def _fetch_models_for_endpoint(provider: str, base_url: str, api_key: str) -> list[str]:
    base = base_url.rstrip("/")
    if provider == "anthropic":
        r = _http_request(
            "GET",
            f"{base}/models",
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            provider=provider,
            timeout=12.0,
        )
    else:
        r = _http_request(
            "GET",
            f"{base}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            provider=provider,
            timeout=12.0,
        )
    if r.status_code != 200:
        raise ValueError(f"HTTP {r.status_code}: {r.text[:160]}")
    payload = r.json()
    raw_list = payload.get("data") or payload.get("models") or []
    ids: list[str] = []
    for item in raw_list:
        mid = item.get("id") if isinstance(item, dict) else str(item)
        if not mid:
            continue
        # Gemini OpenAI endpoint sometimes prefixes "models/"
        if mid.startswith("models/"):
            mid = mid[len("models/"):]
        if _is_chat_model(mid):
            ids.append(mid)
    return sorted(set(ids))


def detect_provider_and_models(
    api_key: str,
    provider: str = "auto",
    custom_base_url: str = "",
) -> dict[str, Any]:
    """Auto-detect provider (if auto), query real available models, and infer reasoning capabilities."""
    key = api_key.strip()
    if not key:
        raise ValueError("请输入 API Key。")

    candidates: list[tuple[str, str]] = []
    if provider == "custom":
        if not custom_base_url.strip():
            raise ValueError("选择自定义中转站时，请填写 Base URL（例如 https://your-proxy.com/v1）。")
        candidates.append(("custom", custom_base_url.strip()))
    elif provider != "auto" and provider in PROVIDERS:
        url = custom_base_url.strip() or PROVIDERS[provider]["base_url"]
        candidates.append((provider, url))
    else:
        # Auto-detect by well-known key prefix first
        if key.startswith("AIza"):
            candidates.append(("gemini", PROVIDERS["gemini"]["base_url"]))
        elif key.startswith("sk-or-"):
            candidates.append(("openrouter", PROVIDERS["openrouter"]["base_url"]))
        elif key.startswith("sk-ant-"):
            candidates.append(("anthropic", PROVIDERS["anthropic"]["base_url"]))
        elif key.startswith(("sk-proj-", "sk-svcacct-")):
            candidates.append(("openai", PROVIDERS["openai"]["base_url"]))
        else:
            # Generic sk-... key: probe DeepSeek first (most popular), then OpenAI, SiliconFlow, DashScope, Moonshot
            for pid in ("deepseek", "openai", "siliconflow", "dashscope", "moonshot"):
                candidates.append((pid, PROVIDERS[pid]["base_url"]))

    last_err = ""
    for pid, url in candidates:
        try:
            raw_ids = _fetch_models_for_endpoint(pid, url, key)
            if not raw_ids:
                continue
            described = [describe_model(mid, pid) for mid in raw_ids]
            described.sort(key=lambda m: (-m["priority"], m["id"]))
            # Keep top 80 most relevant models to keep dropdown snappy
            described = described[:80]
            return {
                "provider": pid,
                "provider_name": PROVIDERS[pid]["name"],
                "base_url": url.rstrip("/"),
                "models": described,
                "recommended_model": described[0]["id"],
                "recommended_effort": described[0]["supported_efforts"][0] if described[0]["supported_efforts"] else "standard",
            }
        except Exception as exc:
            last_err = f"{PROVIDERS[pid]['name']}: {exc}"
            continue

    raise ValueError(
        f"无法自动识别该 Key 或拉取模型列表（{last_err}）。如果是中转站或小众平台，请手动选择「自定义中转站」并填入 Base URL。"
    )


def _extract_responses_text(body: dict[str, Any]) -> str:
    if isinstance(body.get("output_text"), str) and body["output_text"].strip():
        return body["output_text"].strip()
    parts: list[str] = []
    for item in body.get("output", []):
        if item.get("type") == "message":
            for c in item.get("content", []):
                if c.get("type") in ("output_text", "text") and c.get("text"):
                    parts.append(str(c["text"]))
    return "\n".join(parts).strip()


def call_llm(
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    reasoning_effort: str,
    prompt: str,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Unified LLM call supporting OpenAI Responses, OpenAI-Compatible Chat (DeepSeek/Gemini/etc.), and Anthropic."""
    cap = describe_model(model, provider)
    base = (base_url or PROVIDERS.get(provider, {}).get("base_url") or "https://api.openai.com/v1").rstrip("/")
    protocol = PROVIDERS.get(provider, {}).get("protocol", "openai_chat")

    # 1. Anthropic Messages API
    if protocol == "anthropic":
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": 16000 if cap["reasoning_mode"] == "effort" else 4096,
            "messages": [{"role": "user", "content": prompt}],
        }
        if cap["reasoning_mode"] == "effort" and reasoning_effort in THINKING_BUDGETS:
            payload["thinking"] = {"type": "enabled", "budget_tokens": THINKING_BUDGETS[reasoning_effort]}
        resp = _http_request(
            "POST",
            f"{base}/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            provider=provider,
            json_body=payload,
            timeout=timeout,
        )
        _check_http_error(resp, "Anthropic")
        body = resp.json()
        text = "\n".join(c.get("text", "") for c in body.get("content", []) if c.get("type") == "text").strip()
        usage = body.get("usage") or {}
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        return {
            "text": text,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "reasoning_tokens": 0,
            "total_tokens": in_tok + out_tok,
        }

    # 2. OpenAI native Responses API (best for gpt-6 / gpt-5 / astra / o-series)
    if protocol == "openai_responses" and cap["reasoning_mode"] == "effort":
        payload = {"model": model, "input": prompt}
        if reasoning_effort in ("low", "medium", "high"):
            payload["reasoning"] = {"effort": reasoning_effort}
        resp = _http_request(
            "POST",
            f"{base}/responses",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            provider=provider,
            json_body=payload,
            timeout=timeout,
        )
        _check_http_error(resp, "OpenAI")
        body = resp.json()
        usage = body.get("usage") or {}
        in_tok = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        reason_tok = int((usage.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)
        total_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
        return {
            "text": _extract_responses_text(body),
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "reasoning_tokens": reason_tok,
            "total_tokens": total_tok,
        }

    # 3. Universal OpenAI-Compatible Chat Completions (DeepSeek, Gemini, OpenRouter, SiliconFlow, DashScope, Kimi, Custom)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
    }
    if cap["reasoning_mode"] == "effort" and reasoning_effort in ("low", "medium", "high"):
        payload["reasoning_effort"] = reasoning_effort

    resp = _http_request(
        "POST",
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        provider=provider,
        json_body=payload,
        timeout=timeout,
    )
    _check_http_error(resp, PROVIDERS.get(provider, {}).get("name", "AI"))
    body = resp.json()
    choices = body.get("choices") or []
    text = (choices[0].get("message", {}).get("content") or "").strip() if choices else ""
    usage = body.get("usage") or {}
    in_tok = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    out_tok = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    reason_tok = int(
        (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        or (usage.get("output_tokens_details") or {}).get("reasoning_tokens")
        or 0
    )
    total_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
    return {
        "text": text,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "reasoning_tokens": reason_tok,
        "total_tokens": total_tok,
    }


class AiBillingOrAuthError(ValueError):
    """Raised on 401/402/429 billing/auth exhaustion so scheduler pauses automatically."""


def _check_http_error(resp: httpx.Response, label: str) -> None:
    if resp.status_code == 200:
        return
    try:
        body = resp.json()
    except Exception:
        body = {}
    err_obj = body.get("error", {}) if isinstance(body, dict) else {}
    err_code = str(err_obj.get("code") or err_obj.get("type") or resp.status_code).lower()
    err_msg = str(err_obj.get("message") or resp.text[:200] or f"HTTP {resp.status_code}")

    if resp.status_code in (402, 429) and any(k in (err_code + " " + err_msg.lower()) for k in ("credit", "quota", "balance", "insufficient", "billing", "arrears")):
        raise AiBillingOrAuthError(
            f"{label} API 余额不足（{err_code}），请充值或更换其他厂商的有余额 Key。已自动暂停定时复盘，绝不反复重试。"
        )
    if resp.status_code in (401, 403):
        raise AiBillingOrAuthError(
            f"{label} API Key 无效或无权限（HTTP {resp.status_code}），请检查或更换 Key。已自动暂停定时复盘。"
        )
    raise ValueError(f"{label} 接口返回错误（HTTP {resp.status_code}）：{err_msg}")
