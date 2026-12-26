"""Offline protocol and origin-isolation checks. No account or network access."""
import base64
import json
import socket
import unittest
from unittest.mock import patch

import httpx

from xbot import providers as p

BASE = "https://chat.example.org/service/v1"
IMAGE = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
PICTURE = {"type": "input_image", "image_url": "data:image/png;base64," + IMAGE}
TOOL = {"type": "function", "name": "produce", "strict": True, "description": "Make a file",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}
HISTORY = [{"role": "user", "content": "first"},
           {"role": "assistant", "content": "answer"},
           {"role": "user", "content": [{"type": "input_text", "text": "second"}, PICTURE]}]
TEXT = {"choices": [{"message": {"role": "assistant", "content": "Hello"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4}}


def records(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]


class Adapters(unittest.TestCase):
    def client(self, kind, *replies, **opts):
        pending = iter(replies)
        self.sent = []

        def handle(request):
            self.sent.append((request, json.loads(request.content) if request.content else {}))
            item = next(pending)
            return item if isinstance(item, httpx.Response) else httpx.Response(200, json=item)

        base = BASE if kind in {"compatible", "responses"} else ""
        api = p.Provider(kind, base, "demo", transport=httpx.MockTransport(handle), **opts)
        self.addCleanup(api.close)
        return api

    def test_catalog_is_independent_and_no_credentials(self):
        entries = p.catalog()
        self.assertEqual({s["id"] for s in entries if s["custom"]}, {"responses", "compatible"})
        self.assertFalse(any("key" in x for x in entries))
        entries[0]["reasoning"].clear()
        self.assertTrue(p.catalog()[0]["reasoning"])
        self.assertFalse(p.supports("deepseek", "vision"))
        self.assertFalse(p.supports("ollama", "speech"))
        self.assertTrue(p.supports("gemini", "edit"))
        self.assertTrue(p.supports("responses", "code"))

    def test_chat_history_tools_and_images(self):
        api = self.client("compatible", TEXT, reasoning="high", speed="priority")
        result = api.generate("custom", HISTORY, [TOOL], instructions="system rules")
        req, body = self.sent[0]
        self.assertEqual(str(req.url), BASE + "/chat/completions")
        self.assertEqual(req.headers["authorization"], "Bearer demo")
        self.assertEqual(body["tools"][0]["function"]["name"], "produce")
        self.assertEqual(body["messages"][0], {"role": "system", "content": "system rules"})
        self.assertEqual(body["messages"][2], HISTORY[1])
        self.assertEqual(body["messages"][3]["content"][-1]["image_url"]["url"], PICTURE["image_url"])
        self.assertEqual((body["reasoning_effort"], body["service_tier"]), ("high", "priority"))
        self.assertEqual(result["usage"], {"input_tokens": 10, "output_tokens": 4})

    def test_deepseek_reasoning_stays_in_request(self):
        original = {"role": "assistant", "content": None, "reasoning_content": "hidden",
                    "tool_calls": [{"type": "function", "id": "abc",
                                    "function": {"name": "produce", "arguments": '{"name":"test"}'}}]}
        api = self.client("deepseek", {"choices": [{"message": original, "finish_reason": "tool_calls"}]},
                          TEXT, reasoning="high")
        messages = [{"role": "user", "content": "start"}]
        result = api.generate("model", messages, [TOOL])
        self.assertNotIn("hidden", json.dumps(result))
        self.assertEqual(self.sent[0][1]["thinking"], {"type": "enabled"})
        api.generate("model", messages + result["output"] + [
            {"type": "function_call_output", "call_id": "abc", "output": "done"}], [TOOL])
        self.assertEqual(self.sent[1][1]["messages"][1], original)
        self.assertEqual(self.sent[1][1]["messages"][2]["tool_call_id"], "abc")
        other = self.client("deepseek")
        with self.assertRaises(p.ProviderError):
            other.generate("model", result["output"], [TOOL])

    def test_gemini_native_tools_and_result(self):
        part = {"thoughtSignature": "private-signature", "functionCall": {"name": "produce", "args": {}}}
        first = {"candidates": [{"content": {"role": "model", "parts": [part]}}],
                 "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3, "thoughtsTokenCount": 1}}
        answer = {"candidates": [{"content": {"parts": [{"thought": True, "text": "hidden"}, {"text": "ok"}]}}]}
        api = self.client("gemini", first, answer, reasoning="low", speed="standard")
        reply = api.generate("models/example", HISTORY, [TOOL], instructions="test")
        self.assertEqual(reply["usage"]["output_tokens"], 4)
        self.assertNotIn("signature", json.dumps(reply))
        req, packet = self.sent[0]
        self.assertEqual(req.url.path, "/v1beta/models/example:generateContent")
        self.assertEqual(req.headers["x-goog-api-key"], "demo")
        self.assertNotIn("authorization", req.headers)
        self.assertEqual(packet["contents"][1]["role"], "model")
        self.assertEqual(packet["contents"][2]["parts"][1]["inlineData"]["data"], IMAGE)
        self.assertEqual(packet["generationConfig"]["thinkingConfig"]["thinkingLevel"], "LOW")
        self.assertEqual(packet["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"], TOOL["parameters"])
        uid = reply["output"][0]["call_id"]
        result = api.generate("example", HISTORY + reply["output"] + [
            {"type": "function_call_output", "call_id": uid, "output": "ok"}])
        self.assertNotIn("hidden", json.dumps(result))
        self.assertEqual(self.sent[1][1]["contents"][-2]["parts"], [part])
        self.assertEqual(self.sent[1][1]["contents"][-1]["parts"][0]["functionResponse"]["name"], "produce")

    def test_gemini_edit_and_bad_paths(self):
        body = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": IMAGE}}]}}]}
        api = self.client("gemini", body)
        raw = base64.b64decode(IMAGE)
        self.assertEqual(api.image("image", "edit", [("demo.png", raw)]), raw)
        self.assertEqual(self.sent[0][1]["contents"][0]["parts"][1]["inlineData"]["data"], IMAGE)
        with self.assertRaises(p.ProviderError):
            api.generate("../other", "test")
        with self.assertRaises(p.ProviderError):
            api.generate("model", [{"role": "user", "content": [
                {"type": "input_image", "image_url": "https://other.example.org/photo"}]}])

    def test_claude_native_tools(self):
        result = {"content": [{"type": "tool_use", "id": "a1", "name": "produce", "input": {"name": "report"}}],
                  "stop_reason": "tool_use", "usage": {"input_tokens": 10, "cache_read_input_tokens": 4}}
        api = self.client("claude", result, speed="standard_only", reasoning="high")
        reply = api.generate("model", HISTORY, [TOOL], instructions="rules")
        req, body = self.sent[0]
        self.assertEqual(req.headers["x-api-key"], "demo")
        self.assertNotIn("authorization", req.headers)
        self.assertEqual(req.url.path, "/v1/messages")
        self.assertEqual(body["system"], "rules")
        self.assertEqual(body["tools"][0]["input_schema"], TOOL["parameters"])
        self.assertEqual(body["messages"][-1]["content"][-1]["source"]["data"], IMAGE)
        self.assertEqual(reply["usage"]["input_tokens"], 14)
        self.assertEqual(reply["output"][0]["call_id"], "a1")

    def test_sources_require_actual_service_results(self):
        web = [{"type": "web_search"}]
        url = "https://example.org/guide"
        native = {"content": [{"type": "text", "text": "ok",
                               "citations": [{"type": "web_search_result_location", "url": url}]}]}
        api = self.client("claude", native)
        self.assertEqual(api.generate("m", "query", web)["output"][0]["type"], "web_search_call")
        answer = {"type": "message", "content": [{"type": "output_text", "text": "answer"}]}
        search = {"type": "web_search_call", "status": "completed", "action": {"sources": [{"url": url}]}}
        api = self.client("qwen", {"output": [answer]}, {"output": [search, answer]}, reasoning="none")
        self.assertEqual(api.generate("m", "query", web)["output"][0]["type"], "message")
        self.assertFalse(self.sent[0][1]["enable_thinking"])
        self.assertEqual(self.sent[0][0].url.path, "/compatible-mode/v1/responses")
        self.assertEqual(self.sent[0][1]["tools"], web)
        self.assertEqual(api.generate("m", "query", web)["output"][1]["content"][0]["annotations"][0]["url"], url)

    def test_models_and_pagination(self):
        api = self.client("gemini", {"models": [{"name": "models/foo"}], "nextPageToken": "page2"},
                          {"models": [{"name": "models/bar"}, {"name": "models/foo"},
                                      {"name": "models/other", "supportedGenerationMethods": ["embedContent"]}]})
        self.assertEqual(api.models(), ["bar", "foo"])
        self.assertEqual(self.sent[1][0].url.params["pageToken"], "page2")
        api = self.client("claude", {"data": [{"id": "one"}], "has_more": True, "last_id": "one"},
                          {"data": [{"id": "two"}]})
        self.assertEqual(api.models(), ["one", "two"])
        self.assertEqual(self.sent[1][0].url.params["after_id"], "one")

    def test_fixed_local_endpoint_never_sends_key(self):
        api = self.client("ollama", {"data": [{"id": "model"}]}, TEXT)
        self.assertEqual(api.models(), ["model"])
        self.assertIn("连接成功", api.test("model"))
        for request, _ in self.sent:
            self.assertNotIn("authorization", request.headers)
            self.assertEqual(request.url.host, "127.0.0.1")
            self.assertEqual(request.url.port, 11434)
        with self.assertRaises(p.ProviderError):
            p.Provider("ollama", "http://127.0.0.1:8080/v1")

    def test_error_privacy_and_no_retries(self):
        api = self.client("compatible", httpx.Response(401, json={"error": "demo"}), {"choices": []})
        for _ in range(2):
            with self.assertRaises(p.ProviderError) as caught:
                api.test("custom")
            self.assertNotIn("demo", str(caught.exception))
            self.assertNotIn("example.org", str(caught.exception))
        self.assertEqual(len(self.sent), 2)

    def test_text_and_default_params(self):
        for kind in ("qwen", "deepseek", "ollama", "compatible"):
            with self.subTest(kind=kind):
                api = self.client(kind, TEXT)
                api.generate("model", [{"role": "user", "content": [{"type": "input_text", "text": "test"}]}])
                body = self.sent[0][1]
                self.assertEqual(body["messages"][0]["content"], "test")
                for k in ("reasoning_effort", "thinking", "service_tier", "enable_thinking", "tools"):
                    self.assertNotIn(k, body)

    def test_responses_options(self):
        result = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "hello"}]}]}
        api = self.client("responses", result, reasoning="high", speed="flex")
        api.test("m")
        req, body = self.sent[0]
        self.assertEqual(str(req.url), BASE + "/responses")
        self.assertEqual(body["reasoning"]["effort"], "high")
        self.assertEqual(body["service_tier"], "flex")
        self.assertFalse(body["store"])


class Boundaries(unittest.TestCase):
    @patch("xbot.providers.socket.getaddrinfo", return_value=records("198.18.0.1"))
    @patch("httpx.HTTPTransport.handle_request")
    def test_only_immutable_official_origins_use_system_resolution(self, send, lookup):
        send.return_value = httpx.Response(200, json={"data": []})
        with p.Provider("openai", "", "demo") as api:
            api.models()
            self.assertEqual(send.call_args.args[0].url.host, "api.openai.com")
        with self.assertRaises(p.ProviderError):
            p.Provider("openai", BASE, "demo")
        with p.Provider("responses", "https://api.openai.com/v1", "demo") as custom:
            with self.assertRaisesRegex(p.ProviderError, "DNS"):
                custom.models()
        self.assertEqual(send.call_count, 1)

    def test_rejects_non_public_and_ambiguous_hosts(self):
        self.assertEqual(p.validate_base_url(BASE + "/"), BASE)
        self.assertEqual(p.validate_base_url("https://8.8.8.8:8443/v1"), "https://8.8.8.8:8443/v1")
        for value in ("http://chat.example.org", "https://localhost", "https://local.lan",
                      "https://127.0.0.1", "https://[::1]", "https://[::ffff:127.0.0.1]",
                      "https://[64:ff9b::1]", "https://[2002:7f00:1::]", "https://10.0.0.1",
                      "https://169.254.169.254", "https://224.0.0.1", "https://100.64.0.5",
                      "https://2130706433", "https://0x7f000001", "https://127.1", "https://127.0.0.1.",
                      "https://bad@chat.example.org", "https://chat.example.org\\@host",
                      "https://chat.example.org:0", "https://[::1", BASE + "?key=x", BASE + "#frag",
                      BASE + "/../other", BASE + "/%2e/", BASE + "\n"):
            with self.subTest(value=value), self.assertRaises(p.ProviderError):
                p.validate_base_url(value)

    def test_origin_and_redirect_checks(self):
        calls = []

        def handle(req):
            calls.append(req)
            return httpx.Response(302, headers={"Location": "https://other.example.org/"})

        with p.Provider("responses", BASE, "demo", transport=httpx.MockTransport(handle)) as api:
            with self.assertRaises(p.ProviderError):
                api.client.get("https://other.example.org/models")
            with self.assertRaises(p.ProviderError):
                api.client.get("models", headers={"Host": "other.example.org"})
            with self.assertRaises(p.ProviderError):
                api.client.get("models", follow_redirects=True)
        self.assertEqual(len(calls), 1)

    @patch("xbot.providers.socket.getaddrinfo")
    @patch("httpx.HTTPTransport.handle_request")
    def test_pinned_ip_tls_and_rebinding(self, send, lookup):
        lookup.side_effect = [records("8.8.8.8"), records("8.8.8.8", "10.0.0.1")]
        send.return_value = httpx.Response(200, json={"data": []})
        with p.Provider("responses", BASE, "demo") as api:
            api.models()
            pinned = send.call_args.args[0]
            self.assertEqual(pinned.url.host, "8.8.8.8")
            self.assertEqual(pinned.headers["host"], "chat.example.org")
            self.assertEqual(pinned.extensions["sni_hostname"], "chat.example.org")
            with self.assertRaises(p.ProviderError):
                api.models()
        self.assertEqual(send.call_count, 1)

    @patch("xbot.providers.socket.getaddrinfo", return_value=records("8.8.8.8"))
    @patch("httpx.HTTPTransport.handle_request")
    def test_public_links_are_anonymous(self, send, lookup):
        send.return_value = httpx.Response(200, content=b"sample")
        with httpx.Client(transport=p.public_transport(), trust_env=False) as http:
            http.get(BASE + "/example%20title", headers={"Cookie": "a=b", "X-Api-Key": "demo",
                                                       "Authorization": "demo"})
            req = send.call_args.args[0]
            for name in ("authorization", "x-api-key", "cookie"):
                self.assertNotIn(name, req.headers)
            for value in ("http://example.org/", "https://127.0.0.1/", "https://user:pass@example.org/"):
                with self.assertRaises(p.ProviderError):
                    http.get(value)
            with self.assertRaises(p.ProviderError):
                http.post(BASE)
        self.assertEqual(send.call_count, 1)
