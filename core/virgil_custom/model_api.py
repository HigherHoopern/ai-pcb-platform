"""API clients shared by the custom LangGraph workflow and its specialist tasks."""
import base64
import json
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage
from langchain_deepseek import ChatDeepSeek

from core.virgil_custom.config import resolve_custom_role_llm_config


class _DeepSeekToolModel(ChatDeepSeek):
    """Replay the provider-specific assistant field on subsequent tool turns."""
    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        for message, wire in zip(self._convert_input(input_).to_messages(), payload["messages"]):
            if isinstance(message, AIMessage):
                wire["reasoning_content"] = message.additional_kwargs.get("reasoning_content", "")
        return payload


def google_endpoint(url):
    root, _, suffix = url.rstrip("/").rpartition("/")
    if suffix in ("v1", "v1alpha", "v1beta"):
        return root, suffix
    return url.rstrip("/"), "v1beta"


def build_custom_chat_model(cfg, timeout=180, *, max_retries=1):
    if not cfg["api_key"]:
        raise ValueError("请在后台配置定制版模型的 API Key")
    protocol = cfg["api_protocol"]
    effort = cfg["thinking_level"]
    args = dict(model=cfg["model_name"], api_key=cfg["api_key"], base_url=cfg["base_url"],
                max_tokens=cfg["max_tokens"], timeout=timeout, max_retries=max_retries)

    if protocol == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI
        # Google counts the initial attempt, the other SDKs count retries.
        args["max_retries"] = max(1, max_retries)
        args["vertexai"] = False
        args["base_url"], args["api_version"] = google_endpoint(cfg["base_url"])
        if effort:
            args["reasoning_effort"] = "high" if effort == "xhigh" else effort
        return ChatGoogleGenerativeAI(**args)
    if protocol == "anthropic":
        from langchain_anthropic import ChatAnthropic
        if effort:
            args["reasoning_effort"] = effort
        return ChatAnthropic(**args)
    if protocol == "openai" and cfg["provider"] == "deepseek":
        if effort:
            args["extra_body"] = {"thinking": {"type": "enabled"}}
            args["reasoning_effort"] = "max" if effort == "xhigh" else "high"
        args["stream_usage"] = True
        return _DeepSeekToolModel(**args)
    if protocol in ("openai", "openai_responses"):
        from langchain_openai import ChatOpenAI
        args["stream_usage"] = True
        args["use_responses_api"] = protocol == "openai_responses"
        if effort:
            args["reasoning_effort"] = effort
        return ChatOpenAI(**args)
    raise ValueError(f"不支持的 API 协议：{protocol}")


_QUOTA_REASONS = {
    "credit_balance_exhausted": "API 预付余额已用完，请在服务商的组织账单中补充余额。",
    "organization_spend_limit_exceeded": "组织已达到支出上限，请检查组织的 API 支出设置。",
    "project_spend_limit_exceeded": "项目已达到支出上限，请检查项目的 API 支出设置。",
    "api_key_spend_limit_exceeded": "此 API Key 已达到支出上限，请检查密钥的支出设置。",
    "organization_usage_limit_exceeded": "组织已达到用量上限，请检查服务商分配的 API 额度。",
    "insufficient_quota": "可用 API 额度不足，请检查服务商账户的余额和用量上限。",
}
_RATE_REASONS = {"rate_limit_exceeded", "rate_limit_error", "slow_down", "rate_limit_reached"}


def _retry_delay(headers):
    raw = headers.get("retry-after", "").strip()
    if raw.isascii() and raw.isdigit() and len(raw) < 12:
        return int(raw)
    try:
        deadline = parsedate_to_datetime(raw)
        return max(0, ceil((deadline - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


def custom_connection_error(cfg, exc):
    """Only expose recognized error codes. Upstream messages can echo API keys."""
    cause = exc
    while cause is not None:
        status = getattr(cause, "status_code", None) or getattr(cause, "code", None)
        if isinstance(status, int):
            break
        cause = cause.__cause__
    else:
        return "连接失败，请检查接口地址、协议和网络。"
    provider = cfg["provider_name"]
    if status == 401:
        source = "后台保存的密钥" if cfg["api_key_source"] == "saved" else "服务器配置的密钥"
        return f"{provider} 接口鉴权失败（401）。当前使用{source}，请核对密钥是否有效及所属项目。"
    if status != 429:
        return f"连接失败（{status}），请检查模型、协议、地址和密钥。"

    body = getattr(cause, "body", None) or getattr(cause, "details", None)
    error = body.get("error", body) if isinstance(body, dict) else {}
    codes = [str(error.get(field, "")) for field in ("code", "type")] if isinstance(error, dict) else []
    headers = getattr(getattr(cause, "response", None), "headers", {})
    delay = _retry_delay(headers)
    for code in codes:
        if code in _QUOTA_REASONS:
            return f"{provider}（429 · {code}）：{_QUOTA_REASONS[code]}"
        if code in _RATE_REASONS:
            retry = f"请在 {delay} 秒后重试。" if delay is not None else "请降低请求频率，稍后重试。"
            return f"{provider}（429 · {code}）：已达到请求速率限制。{retry}"
    retry = f"服务商建议在 {delay} 秒后重试。" if delay is not None else ""
    return f"{provider} 返回 429，未提供可识别的细分原因。请检查服务商的 API 额度和请求速率限制。{retry}"


def invoke_custom_json(prompt, *, role, project_dir, images=(), timeout=180):
    cfg = resolve_custom_role_llm_config(role)
    parts = [{"type": "text", "text": prompt}]
    for path in images:
        encoded = base64.b64encode(Path(path).read_bytes()).decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
    model = build_custom_chat_model(cfg, timeout=timeout)
    response = model.invoke([HumanMessage(content=parts if images else prompt)])
    usage = response.usage_metadata or {}
    if usage:
        record_worker_usage(cfg, project_dir, role, usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                            (usage.get("input_token_details") or {}).get("cache_read", 0))
    # Only parse the model's text reply. Providers can also return non-text blocks.
    raw = response.text
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型未返回 JSON 对象")
    return json.loads(raw[start:end + 1])


def record_worker_usage(cfg, project_dir, task, input_tokens, output_tokens, cache_read=0):
    from core.billing_engine import record_token_usage
    from core.user_auth import get_current_user_ctx

    user = get_current_user_ctx() or {}
    record_token_usage(
        username=user.get("username") or "admin", role=user.get("role", "user"), project_dir=project_dir,
        model_tier="pro", model_name=cfg["model_name"], provider_id=cfg["provider"], engine_type="virgil_custom",
        task_type=f"virgil_custom_{task}", prompt_tokens=input_tokens, completion_tokens=output_tokens,
        cached_tokens=cache_read,
    )
