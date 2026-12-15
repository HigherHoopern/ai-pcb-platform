"""Exercise the custom API clients and the installed pi CLI against loopback protocol fixtures."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.virgil_custom import config, pi_worker
from core.virgil_custom.model_api import build_custom_chat_model


def fixture_responses(path, body):
    """Return the protocol's non-stream response and its equivalent SSE events."""
    model = body.get("model", "gemini-fixture")
    if path.endswith("/messages"):
        block = {"type": "text", "text": "OK"}
        msg = dict(id="msg_test", type="message", role="assistant", model=model, content=[block],
                   stop_reason="end_turn", usage={"input_tokens": 2, "output_tokens": 1})
        return msg, [
            ("message_start", {"message": {**msg, "content": [], "stop_reason": None}}),
            ("content_block_start", {"index": 0, "content_block": {**block, "text": ""}}),
            ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "OK"}}),
            ("content_block_stop", {"index": 0}),
            ("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}}),
            ("message_stop", {}),
        ]
    if ":generateContent" in path or ":streamGenerateContent" in path:
        msg = {"candidates": [{"index": 0, "content": {"role": "model", "parts": [{"text": "OK"}]},
                               "finishReason": "STOP"}],
               "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 1, "totalTokenCount": 3}}
        return msg, [(None, msg)]
    if path.endswith("/responses"):
        block = {"type": "output_text", "text": "OK", "annotations": []}
        item = dict(type="message", id="msg_test", status="completed", role="assistant", content=[block])
        msg = dict(id="resp_test", object="response", created_at=1, model=model, status="completed",
                   output=[item], usage={"input_tokens": 2, "output_tokens": 1, "total_tokens": 3}, parallel_tool_calls=True)
        pos = {"item_id": item["id"], "output_index": 0, "content_index": 0}
        return msg, [
            ("response.created", {"response": {**msg, "status":"in_progress", "output":[]}}),
            ("response.output_item.added", {"output_index": 0, "item": {**item, "status":"in_progress", "content":[]}}),
            ("response.content_part.added", {**pos, "part":{**block, "text":""}}),
            ("response.output_text.delta", {**pos, "delta": "OK"}),
            ("response.output_text.done", {**pos, "text": "OK"}),
            ("response.content_part.done", {**pos, "part": block}),
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": msg}),
        ]
    assert path.endswith("/chat/completions"), path
    msg = dict(id="chatcmpl-test", created=1, model=model, object="chat.completion",
               choices=[{"index": 0, "message": {"role":"assistant","content":"OK"}, "finish_reason":"stop"}],
               usage={"prompt_tokens":2,"completion_tokens":1,"total_tokens":3})
    chunk = {**msg, "object": "chat.completion.chunk",
             "choices":[{"index":0,"delta":{"role":"assistant","content":"OK"}, "finish_reason":"stop"}]}
    return msg, [(None, chunk), (None, "[DONE]")]


@pytest.fixture
def gateway():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            path = self.path.split("?")[0]
            requests.append((path, dict(self.headers), body))
            response, events = fixture_responses(path, body)
            stream = body.get("stream") or ":streamGenerateContent" in path
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            self.end_headers()
            if not stream:
                self.wfile.write(json.dumps(response).encode())
                return
            for i, (name, event) in enumerate(events):
                if name:
                    self.wfile.write(f"event: {name}\n".encode())
                    event = {"type": name, "sequence_number": i, **event}
                data = event if isinstance(event, str) else json.dumps(event)
                self.wfile.write(f"data: {data}\n\n".encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("provider,protocol,suffix,expected,header,model", [
    ("openai","openai","/v1","/v1/chat/completions","authorization","gpt-fixture"),
    ("openai","openai_responses","/v1","/v1/responses","authorization","gpt-fixture"),
    ("google","gemini","/v1beta","/v1beta/models/gemini-fixture:","x-goog-api-key","gemini-fixture"),
    ("anthropic","anthropic","","/v1/messages","x-api-key","claude-fixture"),
    ("deepseek","openai","/v1","/v1/chat/completions","authorization","deepseek-fixture"),
    ("google","openai","/compat/v1","/compat/v1/chat/completions","authorization","gateway-alias"),
])
@pytest.mark.parametrize("worker", ["langgraph", "pi"])
def test_api_wire_protocol(provider, protocol, suffix, expected, header, model, worker, gateway, monkeypatch, tmp_path):
    url, requests = gateway
    effort = "xhigh" if provider in ("deepseek", "openai") else ""
    cfg = dict(provider=provider, api_protocol=protocol, model_name=model, thinking_level=effort,
               base_url=url+suffix, api_key="fixture-key", max_tokens=4096)
    if worker == "langgraph":
        def read_fixture() -> str:
            """Read fixture data."""
            return "OK"
        messages = ["Hello"]
        if provider == "deepseek":
            from langchain_core.messages import AIMessage, ToolMessage
            messages += [AIMessage(content="", additional_kwargs={"reasoning_content":"fixture-state"},
                                   tool_calls=[dict(name="read_fixture", args={}, id="call_1", type="tool_call")]),
                         ToolMessage(content="OK", tool_call_id="call_1")]
        result = build_custom_chat_model(cfg, timeout=8).bind_tools([read_fixture]).invoke(messages)
        assert result.text == "OK"
    else:
        if not config.probe_pi_cli()["installed"]:
            pytest.skip("pi CLI unavailable")
        monkeypatch.setenv("PI_OFFLINE", "1")
        monkeypatch.setattr(pi_worker, "resolve_custom_role_llm_config", lambda role: cfg)
        monkeypatch.setattr("core.virgil_custom.model_api.record_worker_usage", lambda *args: None)
        events = list(pi_worker.stream_pi_specialist_worker(str(tmp_path), "firmware_c", "Reply OK.", timeout_sec=20))
        assert events[-1]["success"] and events[-1]["reply"] == "OK", events[-1]
    assert len(requests) == 1
    path, headers, body = requests[0]
    assert path.startswith(expected) if protocol == "gemini" else path == expected
    assert model in (path if protocol == "gemini" else [body["model"]])
    headers = {k.lower(): v for k, v in headers.items()}
    # Anthropic SDK versions authenticate using X-Api-Key or Authorization.
    auth = headers.get(header) or (headers.get("authorization") if protocol == "anthropic" else None)
    assert auth in ("fixture-key", "Bearer fixture-key")
    if effort:
        if protocol == "openai_responses":
            assert body["reasoning"]["effort"] == effort
        elif provider == "deepseek":
            assert body["thinking"] == {"type": "enabled"}
            assert body["reasoning_effort"] == "max"
        else:
            assert body["reasoning_effort"] == effort
    assert body["tools"]
    if provider == "deepseek" and worker == "langgraph":
        assert body["messages"][-2]["reasoning_content"] == "fixture-state"
        assert body["max_tokens"] == 4096


def test_one_turn_pins_its_route_across_workers(monkeypatch):
    routes = iter([{"api_key": "fixture", "model_name": name, "provider": provider}
                   for name, provider in [("first", "google"), ("second", "anthropic")]])
    monkeypatch.setattr(config, "_read_custom_route", lambda: next(routes))

    @config.custom_model_turn
    def workers():
        for role in ("assembler", "pi_worker", "critic"):
            yield config.resolve_custom_role_llm_config(role)["model_name"]

    first, second = workers(), workers()
    assert next(first) == "first" and next(second) == "second"
    assert list(first) == ["first", "first"]
    assert list(second) == ["second", "second"]


@pytest.mark.parametrize("provider", ["google", "deepseek"])
def test_new_board_pauses_before_any_model_call(provider, tmp_path, monkeypatch):
    from core.virgil_custom import graph
    from core.virgil_custom.requirement_spec import get_requirement_spec_gate_status

    monkeypatch.setenv("TURBOPCB_DB_PATH", str(tmp_path / "config.db"))
    assert config.save_custom_model_route(dict(provider=provider, api_protocol=config.CUSTOM_PROVIDERS[provider]["api_protocol"],
        api_key="fixture", base_url="https://fixture.invalid", model_name="selected-model"))["success"]
    import core.pcb_agent_graph as main_graph
    monkeypatch.setattr(main_graph, "stream_virgil_agent", lambda **kwargs: pytest.fail("approval was skipped"))
    board = tmp_path / "board"
    board.mkdir()
    events = list(graph.stream_custom_virgil_agent(str(board), "设计一块 STM32 温湿度传感器板", eda_mode="kicad"))
    assert events[-1]["type"] == "done" and events[-1]["requirement_spec_pending"]
    assert get_requirement_spec_gate_status(str(board))["status"] == "draft"


def test_custom_test_reports_which_key_was_rejected(tmp_path, monkeypatch):
    from core.virgil_custom import model_api
    from web.server import api_admin_test_tier_model

    monkeypatch.setenv("TURBOPCB_DB_PATH", str(tmp_path / "custom.db"))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://fixture.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "env-fixture")
    draft = dict(provider="openai", api_protocol="openai", base_url="https://fixture.invalid/v1", model_name="fixture")
    keys = []

    class Rejected(Exception):
        status_code = 401

    def reject(cfg, timeout, max_retries):
        assert max_retries == 0
        keys.append(cfg["api_key"])
        raise Rejected("sensitive authentication details")

    monkeypatch.setattr(model_api, "build_custom_chat_model", reject)
    for key, source, label in [("", "server", "服务器配置的密钥"), ("form-fixture", "saved", "后台保存的密钥")]:
        public = config.save_custom_model_route({**draft, "api_key": key})["custom"]
        assert public["api_key_source"] == source and "api_key" not in public
        result = api_admin_test_tier_model({"plan_tier": "custom"})
        assert not result["success"] and label in result["error"] and "401" in result["error"]
        assert "sensitive" not in result["error"] and keys[-1] not in result["error"]
    assert keys == ["env-fixture", "form-fixture"]


def test_custom_gemini_picker_saves_ids_and_uses_only_matching_credentials(tmp_path, monkeypatch):
    from core import model_router
    from web.server import api_admin_custom_gemini_models

    monkeypatch.setenv("TURBOPCB_DB_PATH", str(tmp_path / "custom.db"))
    draft = dict(provider="google", api_protocol="gemini", base_url="https://fixture.invalid/v1beta",
                 api_key="stored-fixture", model_name="Gemini 4 Neon")
    assert config.save_custom_model_route(draft)["custom"]["model_name"] == "gemini-4-neon"
    assert not config.save_custom_model_route({**draft, "model_name": "unknown display name"})["success"]
    assert not config.save_custom_model_route({**draft, "provider": "openai"})["success"]
    assert config.get_custom_model_route()["model_name"] == "gemini-4-neon"

    calls = []
    def catalog(key, base_url, api_version):
        calls.append((key, base_url, api_version))
        return [{"id": "gemini-test", "label": "Gemini Test"}]
    monkeypatch.setattr(model_router, "fetch_gemini_models", catalog)
    def read(url, key=""):
        return api_admin_custom_gemini_models({"base_url": url, "api_key": key})
    assert not read("https://other.invalid")["success"]
    assert read(draft["base_url"])["models"][0]["id"] == "gemini-test"
    assert read("https://other.invalid/v1", "draft-fixture")["success"]
    assert calls == [("stored-fixture", "https://fixture.invalid", "v1beta"), ("draft-fixture", "https://other.invalid", "v1")]
    assert config.get_custom_model_route()["base_url"] == draft["base_url"]


def test_gemini_model_catalog_reads_pages_from_configured_endpoint():
    from core.model_router import fetch_gemini_models

    requests = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            from urllib.parse import parse_qs, urlsplit
            url = urlsplit(self.path)
            requests.append((url.path, self.headers.get("x-goog-api-key")))
            page = [
                {"name": "models/gemini-4-neon", "displayName": "Gemini 4 Neon", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-embedding", "supportedGenerationMethods": ["embedContent"]},
            ]
            body = {"models": page, "nextPageToken": "next"}
            if parse_qs(url.query).get("pageToken") == ["next"]:
                body = {"models": [{"name": "models/gemini-new", "displayName": "Gemini New", "supportedGenerationMethods": ["generateContent"]}]}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            models = fetch_gemini_models("fixture", f"http://127.0.0.1:{server.server_port}", "v1beta")
        finally:
            server.shutdown()
            thread.join()
    assert models == [{"id": "gemini-4-neon", "label": "Gemini 4 Neon"}, {"id": "gemini-new", "label": "Gemini New"}]
    assert requests == [("/v1beta/models", "fixture")] * 2


@pytest.mark.parametrize("code,error_type,expected", [
    ("credit_balance_exhausted", "insufficient_quota", "预付余额已用完"),
    ("project_spend_limit_exceeded", "insufficient_quota", "项目已达到支出上限"),
    ("insufficient_quota", "insufficient_quota", "可用 API 额度不足"),
    ("rate_limit_exceeded", "requests", "在 12 秒后重试"),
    ("private-gateway-value", "private-identifier", "未提供可识别的细分原因"),
])
def test_admin_probe_classifies_429_without_retry_or_secret_leak(code, error_type, expected, monkeypatch, tmp_path):
    import httpx
    from web.server import api_admin_test_tier_model

    monkeypatch.setenv("TURBOPCB_DB_PATH", str(tmp_path / "custom.db"))
    config.save_custom_model_route(dict(provider="openai", api_protocol="openai",
        base_url="https://fixture.invalid/v1", model_name="fixture", api_key="sensitive-key"))
    calls = []

    def limited(client, request, **kwargs):
        calls.append(request.url.path)
        return httpx.Response(429, request=request, headers={"retry-after": "12"}, json={
            "error": {"message": "contains sensitive-key", "code": code, "type": error_type},
        })

    monkeypatch.setattr(httpx.Client, "send", limited)
    result = api_admin_test_tier_model({"plan_tier": "custom"})
    assert calls == ["/v1/chat/completions"]
    assert not result["success"] and expected in result["error"] and "429" in result["error"]
    assert "sensitive-key" not in result["error"] and "private-" not in result["error"]
    if error_type == "insufficient_quota":
        assert code in result["error"] and "秒后重试" not in result["error"]
