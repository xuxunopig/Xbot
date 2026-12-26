"""One credential, one origin, one conversation. No global provider state."""
import base64
import binascii
import ipaddress
import json
import re
import secrets
import socket
from urllib.parse import urlsplit

import httpx


class ProviderError(ValueError):
    """Only messages safe to display to the user."""


_CHAT = ("vision", "tools")
_RESPONSES = _CHAT + ("search", "image", "edit", "speech", "code")
_EFFORT = ("none", "minimal", "low", "medium", "high", "xhigh")
_SPEED = ("default", "flex", "priority")
# Empty option values always mean "omit the setting".
_PRESETS = {
    "openai": ("OpenAI", "https://api.openai.com/v1", _EFFORT, _SPEED, _RESPONSES),
    "deepseek": ("DeepSeek", "https://api.deepseek.com", ("none", "low", "high", "max"), (), ("tools",)),
    "qwen": ("通义千问", "https://dashscope.aliyuncs.com/compatible-mode/v1",
             ("none", "enabled"), (), _CHAT + ("search",)),
    "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta",
               ("minimal", "low", "medium", "high", "xhigh"), ("standard", "flex", "priority"),
               _CHAT + ("image", "edit")),
    "claude": ("Anthropic Claude", "https://api.anthropic.com/v1",
               ("low", "medium", "high", "xhigh", "max"), ("auto", "standard_only"), _CHAT + ("search",)),
    "responses": ("自定义 Responses", "", _EFFORT, _SPEED, _RESPONSES),
    "compatible": ("自定义 Chat Completions", "", _EFFORT, _SPEED, _CHAT + ("image", "edit", "speech")),
    "ollama": ("本机 Ollama", "http://127.0.0.1:11434/v1", (), (), _CHAT),
}
_ADDRESS = "请输入公开的 HTTPS 接口地址，不要包含账号、参数、内网地址或特殊编码。"
_INVALID = "接口返回的格式无法识别，请检查供应商和模型是否匹配。"
_IMAGE = "请提供支持识图的模型和有效的 PNG、JPEG、GIF 或 WebP 图片。"
_TOOL = "当前接口不支持这项工具，请切换到支持该功能的供应商或模型。"
_MODEL = "请选择或填写可用的模型名称。"
_LIMIT = 32 * 1024 * 1024


def catalog():
    return [
        dict(id=k, label=label, base_url=base, custom=not base,
             reasoning=list(effort), speed=list(speed), capabilities=list(features))
        for k, (label, base, effort, speed, features) in _PRESETS.items()
    ]


def supports(kind, feature, model="", disabled=()):
    """Protocol support only. A model list does not prove individual entitlements."""
    if kind not in _PRESETS or feature in disabled:
        return False
    if feature == "chat":
        return True
    return feature in _PRESETS[kind][4]


def _public(address):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        raise ProviderError(_ADDRESS) from None
    if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
            or ip.is_link_local or ip.is_unspecified or "%" in address):
        raise ProviderError(_ADDRESS)
    # Block IPv4-mapped, NAT64 and transition addresses as well as documentation ranges.
    if ip.version == 6 and (ip not in ipaddress.ip_network("2000::/3")
                            or ip in ipaddress.ip_network("2001::/23")
                            or ip in ipaddress.ip_network("2002::/16")
                            or ip in ipaddress.ip_network("3fff::/20")):
        raise ProviderError(_ADDRESS)
    return str(ip)


def validate_base_url(base_url, kind="compatible"):
    """Canonical syntax check. DNS is checked at connection time, before any data leaves."""
    if kind not in _PRESETS or not isinstance(base_url, str):
        raise ProviderError("请先选择供应商。")
    fixed = _PRESETS[kind][1]
    if fixed:
        if base_url and base_url.rstrip("/") != fixed:
            raise ProviderError("该供应商使用固定地址。如需自定义，请选择兼容接口。")
        return fixed
    if (not re.fullmatch(r"https://[a-zA-Z0-9._:/\[\]~-]{1,500}", base_url)
            or "//" in base_url[8:]):
        raise ProviderError(_ADDRESS)
    try:
        parsed = urlsplit(base_url)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise ProviderError(_ADDRESS) from None
    if not host or port == 0 or any(x in (".", "..") for x in parsed.path.split("/")):
        raise ProviderError(_ADDRESS)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        if (len(host) > 253 or len(labels) < 2 or not re.fullmatch("[a-z]{2,63}", labels[-1])
                or labels[-1] in {"local", "localhost", "lan", "home", "internal", "test",
                                  "localdomain", "invalid", "onion", "arpa", "corp", "private"}
                or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x)
                       or x.startswith("xn--") for x in labels)):
            raise ProviderError(_ADDRESS)
        authority = host
    else:
        ip = _public(host)
        authority = f"[{ip}]" if address.version == 6 else ip
    if port is not None:
        authority += f":{port}"
    if authority != parsed.netloc.lower():
        raise ProviderError(_ADDRESS)
    return "https://" + authority + parsed.path.rstrip("/")


def _resolve(host, port):
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise ProviderError("无法解析供应商域名，请检查地址和网络。") from None
    if not records:
        raise ProviderError("供应商域名没有可用的公网地址。")
    # Reject the entire answer when even one address is unsafe.
    try:
        addresses = [_public(r[4][0]) for r in records]
    except ProviderError:
        raise ProviderError("域名解析到内网或保留地址，已停止连接。请检查 DNS 或代理是否使用了虚拟地址。") from None
    return next((addr for addr in addresses if ":" not in addr), addresses[0])


class _PublicHTTPS(httpx.HTTPTransport):
    """Resolve exactly once, then keep TLS verification bound to the original host."""

    def handle_request(self, request):
        url = request.url
        addr = _resolve(url.host, url.port or 443)
        pinned = httpx.Request(request.method, url.copy_with(host=addr), headers=request.headers,
                               stream=request.stream, extensions={**request.extensions, "sni_hostname": url.host})
        return super().handle_request(pinned)


class _ScopedTransport(httpx.BaseTransport):
    def __init__(self, base, fixed, transport):
        self.base = httpx.URL(base + "/") if base else None
        if transport is not None:
            self.inner = transport
        elif fixed:
            # Only immutable vendor origins (TLS verified by hostname) or the
            # fixed, credential-free Ollama loopback may use system resolution.
            self.inner = httpx.HTTPTransport(trust_env=False)
        else:
            # A public link session can visit multiple hosts on the same IP.
            # Never pool across them by literal IP.
            self.inner = _PublicHTTPS(trust_env=False, limits=httpx.Limits(max_keepalive_connections=10 if base else 0))

    def handle_request(self, request):
        url, base = request.url, self.base
        path = url.raw_path.split(b"?", 1)[0]
        if base is None:
            if request.method not in ("GET", "HEAD") or url.userinfo or url.scheme != "https":
                raise ProviderError(_ADDRESS)
            origin = validate_base_url("https://" + url.netloc.decode("ascii"))
            base = httpx.URL(origin + "/")
            for key in list(request.headers):
                if key not in {"accept", "accept-encoding", "accept-language", "user-agent", "range",
                               "if-modified-since", "if-none-match", "host", "connection"}:
                    del request.headers[key]
        if (url.scheme != base.scheme or url.netloc != base.netloc or url.userinfo
                or url.fragment or not path.startswith(base.raw_path)
                or (self.base is not None and (b"%" in path or b"\\" in path or b"//" in path))
                or request.headers.get("host") != base.netloc.decode("ascii")):
            raise ProviderError(_ADDRESS)
        result = self.inner.handle_request(request)
        if 300 <= result.status_code < 400:
            result.close()
            raise ProviderError("供应商要求跳转到其他地址，已停止发送。请直接填写最终接口地址。")
        return result

    def close(self):
        self.inner.close()


def _model(value):
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,240}", value):
        raise ProviderError(_MODEL)
    return value


def _gem_model(model):
    short = _model(model).removeprefix("models/")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", short):
        raise ProviderError(_MODEL)
    return "models/" + short + ":generateContent"


def _decode(data):
    if not isinstance(data, str) or len(data) > _LIMIT:
        raise ProviderError(_IMAGE)
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ProviderError(_IMAGE) from None
    for magic, mime in ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"),
                        (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif")):
        if raw.startswith(magic):
            return raw, mime
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return raw, "image/webp"
    raise ProviderError(_IMAGE)


def _part(p, kind):
    if p.get("type") in ("input_text", "output_text", "text"):
        text = p["text"]
        return {"text": text} if kind == "gemini" else {"type": "text", "text": text}
    if p.get("type") != "input_image" or not supports(kind, "vision"):
        raise ProviderError(_TOOL)
    url = p.get("image_url", "")
    if not isinstance(url, str) or not url.startswith("data:image/"):
        raise ProviderError(_IMAGE)
    header, _, data = url.partition(",")
    _, mime = _decode(data)
    if header != f"data:{mime};base64":
        raise ProviderError(_IMAGE)
    if kind == "gemini":
        return {"inlineData": {"mimeType": mime, "data": data}}
    if kind == "claude":
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
    return {"type": "image_url", "image_url": {"url": url}}


def _messages(items, kind, calls):
    """Normalize history. Never accept a system instruction from user content."""
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    result = []
    key = "parts" if kind == "gemini" else "content"
    other = "model" if kind == "gemini" else "assistant"
    for row in items:
        if row.get("type") == "function_call":
            call_id = row["call_id"]
            if call_id not in calls:
                raise ProviderError(_TOOL)
            saved = calls[call_id][1]
            if not result or result[-1] is not saved:
                result.append(saved)
            continue
        if row.get("type") == "function_call_output":
            call_id = row["call_id"]
            if call_id not in calls:
                raise ProviderError(_TOOL)
            name = calls[call_id][0]
            output = str(row["output"])
            if kind == "claude":
                part = {"type": "tool_result", "tool_use_id": call_id, "content": output}
            elif kind == "gemini":
                part = {"functionResponse": {"name": name, "response": {"result": output}}}
            else:
                result.append({"role": "tool", "tool_call_id": call_id, "content": output})
                continue
            if result and result[-1]["role"] == "user":
                result[-1][key].append(part)
            else:
                result.append({"role": "user", key: [part]})
            continue
        role = row.get("role")
        if role not in {"assistant", "user"}:
            raise ProviderError("对话记录格式不正确。")
        content = row["content"]
        if isinstance(content, str):
            if kind not in {"claude", "gemini"}:
                result.append({"role": role, "content": content})
                continue
            content = [{"type": "input_text", "text": content}]
        parts = [_part(p, kind) for p in content]
        if kind not in {"claude", "gemini"} and all(part["type"] == "text" for part in parts):
            # Text-only chat APIs, including DeepSeek, require a string.
            result.append({"role": role, "content": "\n".join(part["text"] for part in parts)})
        elif role == "user" and result and result[-1]["role"] == role and kind in {"claude", "gemini"}:
            result[-1][key].extend(parts)
        else:
            result.append({"role": other if role == "assistant" else "user", key: parts})
    return result


def _features(tools, kind, required, limit):
    functions = []
    web = False
    for tool in tools:
        if tool["type"] == "web_search" and supports(kind, "search"):
            web = True
        elif tool["type"] == "function":
            functions.append({k: tool[k] for k in ("name", "description", "parameters") if k in tool})
        else:
            raise ProviderError(_TOOL)
    if web and functions:
        raise ProviderError(_TOOL)
    if web:
        if kind == "claude":
            return {"tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": limit}]}
        raise ProviderError(_TOOL)
    if not functions:
        return {}
    if kind == "gemini":
        for fn in functions:
            fn["parametersJsonSchema"] = fn.pop("parameters")
        return {"tools": [{"functionDeclarations": functions}],
                "toolConfig": {"functionCallingConfig": {"mode": "ANY" if required else "AUTO"}}}
    if kind == "claude":
        for fn in functions:
            fn["input_schema"] = fn.pop("parameters")
        return {"tools": functions, "tool_choice": {"type": "any" if required else "auto",
                                                    "disable_parallel_tool_use": True}}
    result = {"tools": [{"type": "function", "function": fn} for fn in functions]}
    if required:
        result["tool_choice"] = "required"
    return result


def _output(text, calls, links, inp, out):
    items = []
    if links:
        items.append({"type": "web_search_call", "status": "completed"})
    if text:
        citations = [{"type": "url_citation", "url": u} for u in dict.fromkeys(links)
                     if isinstance(u, str) and u.startswith("https://")]
        items.append({"type": "message", "role": "assistant",
                      "content": [{"type": "output_text", "text": text, "annotations": citations}]})
    items.extend(calls)
    if not items:
        raise ProviderError("模型未给出可用回复，请检查模型能力或调整问题。")
    return {"output": items, "usage": {"input_tokens": max(0, int(inp or 0)),
                                       "output_tokens": max(0, int(out or 0))}}


def _normalize(data, kind, saved):
    calls, texts, links = [], [], []

    def call(uid, name, args, original):
        uid = uid or "call_" + secrets.token_hex(12)
        if isinstance(args, dict):
            args = json.dumps(args, ensure_ascii=False)
        if (not isinstance(uid, str) or not isinstance(name, str) or not isinstance(args, str)
                or not isinstance(json.loads(args), dict)):
            raise ProviderError(_INVALID)
        saved[uid] = (name, original)
        calls.append({"type": "function_call", "call_id": uid, "name": name, "arguments": args})

    if kind == "gemini":
        candidate = data["candidates"][0]
        finish = candidate.get("finishReason", "STOP")
        for part in candidate["content"]["parts"]:
            if fn := part.get("functionCall"):
                call(fn.get("id"), fn["name"], fn.get("args", {}), candidate["content"])
            elif not part.get("thought") and part.get("text"):
                texts.append(part["text"])
        usage = data.get("usageMetadata") or {}
        inp = usage.get("promptTokenCount", 0)
        out = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
    elif kind == "claude":
        usage = data.get("usage") or {}
        inp = sum(usage.get(k, 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        out = usage.get("output_tokens")
        finish = data.get("stop_reason")
        original = {"role": "assistant", "content": data["content"]}
        for part in data["content"]:
            if part.get("type") == "tool_use":
                call(part["id"], part["name"], part["input"], original)
            if part.get("type") == "text" and part.get("text"):
                texts.append(part["text"])
                links.extend(c["url"] for c in part.get("citations", []) if c.get("type") == "web_search_result_location")
            if part.get("type") == "web_search_tool_result" and isinstance(part.get("content"), list):
                links.extend(c["url"] for c in part["content"] if c.get("type") == "web_search_result")
    else:
        usage = data.get("usage") or {}
        inp, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
        choice = data["choices"][0]
        finish = choice.get("finish_reason")
        msg = choice["message"]
        if msg.get("content"):
            texts.append(msg["content"])
        for item in msg.get("tool_calls") or []:
            fn = item["function"]
            call(item.get("id"), fn["name"], fn["arguments"], msg)
    if finish not in (None, "stop", "tool_calls", "STOP", "tool_use", "end_turn", "stop_sequence"):
        raise ProviderError("模型未完成回复。请缩小任务范围，或检查模型与输入内容是否匹配。")
    return _output("\n".join(texts), calls, links, inp, out)


def public_transport():
    """For a dedicated anonymous httpx.Client. Never reuse a provider session for public URLs."""
    return _ScopedTransport(None, False, None)


class Provider:
    def __init__(self, kind, base_url="", key="", *, reasoning="", speed="", transport=None):
        self.kind = kind
        self.base_url = validate_base_url(base_url, kind)
        self._calls = {}
        self.exclusions = {}
        self.disabled = ()
        self.image_usage = {}
        if kind != "ollama" and (not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,1024}", key.strip())):
            raise ProviderError("请填写有效的供应商 API 密钥。")
        if (reasoning and reasoning not in _PRESETS[kind][2]) or (speed and speed not in _PRESETS[kind][3]):
            raise ProviderError("当前供应商不支持所选思考或速度选项，请恢复默认后重试。")
        self.reasoning, self.speed = reasoning, speed
        headers = {"Accept-Encoding": "identity"}
        if kind == "claude":
            headers.update({"x-api-key": key.strip(), "anthropic-version": "2023-06-01"})
        elif kind == "gemini":
            headers["x-goog-api-key"] = key.strip()
        elif kind != "ollama":
            headers["Authorization"] = "Bearer " + key.strip()
        self.client = httpx.Client(
            base_url=self.base_url + "/", headers=headers, trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(220, connect=12),
            transport=_ScopedTransport(self.base_url, bool(_PRESETS[kind][1]), transport),
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._calls.clear()
        self.client.close()

    def supports(self, feature, model=""):
        return supports(self.kind, feature, model, self.disabled)

    def url(self, path):
        return self.base_url + "/" + path.lstrip("/")

    def _request(self, path, body=None, *, params=None, timeout=220):
        try:
            with self.client.stream("POST" if body is not None else "GET", path, json=body,
                                    params=params, timeout=httpx.Timeout(timeout, connect=12)) as response:
                if not response.is_success:
                    raise ProviderError({
                        400: "请求未被接受，请确认模型、工具和思考选项是否兼容。",
                        401: "密钥无效或已过期，请核对当前供应商的密钥。",
                        402: "账户额度不足，请检查供应商账单。",
                        403: "当前账户没有访问权限，请检查模型权限及可用地区。",
                        404: "找不到接口或模型，请核对地址和模型名称。",
                        413: "文件或对话过大，请缩小后重试。",
                        422: "模型不支持这些参数，请检查工具和模型设置。",
                        429: "调用频率或额度已达上限，请核对额度或稍后重试。",
                    }.get(response.status_code, "供应商暂时不可用，请稍后再试。"))
                data = bytearray()
                for chunk in response.iter_bytes(65536):
                    if len(data) + len(chunk) > _LIMIT:
                        raise ProviderError("模型返回内容太大，请缩小任务后再试。")
                    data.extend(chunk)
                result = json.loads(data)
                if not isinstance(result, dict) or result.get("error"):
                    raise ProviderError(_INVALID)
                return result
        except ProviderError:
            raise
        except httpx.TimeoutException:
            raise ProviderError("连接或处理超时，请稍后再试。") from None
        except (httpx.HTTPError, OSError):
            if self.kind == "ollama":
                raise ProviderError("无法连接本机 Ollama，请确认服务正在运行。") from None
            raise ProviderError("无法连接供应商，请核对地址、网络和系统时间。") from None
        except (TypeError, ValueError, RecursionError, OverflowError):
            raise ProviderError(_INVALID) from None

    def models(self):
        params = {}
        ids = set()
        for _ in range(10):
            raw = self._request("models", params=params, timeout=25)
            google = self.kind == "gemini"
            rows = raw.get("models" if google else "data")
            if not isinstance(rows, list):
                raise ProviderError("无法读取模型列表，请检查接口权限或手动填写模型名称。")
            for row in rows:
                if not isinstance(row, dict):
                    continue
                value = row.get("name" if google else "id")
                if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,240}", value):
                    continue
                if google:
                    if row.get("supportedGenerationMethods") and "generateContent" not in row["supportedGenerationMethods"]:
                        continue
                    value = value.removeprefix("models/")
                # Only narrow capabilities when the service explicitly describes the model.
                disabled = set()
                declared = row.get("capabilities")
                if isinstance(declared,dict):
                    for feature in ("tools","vision","search","code","speech","image","edit"):
                        flag=declared.get(feature)
                        if flag is False or (isinstance(flag,dict) and flag.get("supported") is False):
                            disabled.add(feature)
                inputs=row.get("input_modalities")
                if not inputs and isinstance(row.get("architecture"),dict):
                    inputs=row["architecture"].get("input_modalities")
                if isinstance(inputs,list) and inputs and "image" not in inputs:
                    disabled.add("vision")
                params_list=row.get("supported_parameters")
                if isinstance(params_list,list) and params_list and "tools" not in params_list:
                    disabled.add("tools")
                if disabled:
                    self.exclusions[value]=sorted(disabled)
                ids.add(value)
            cursor = (raw.get("nextPageToken") if google else
                      raw.get("last_id") if self.kind == "claude" and raw.get("has_more") else None)
            if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in params.values():
                break
            params = {"pageToken" if google else "after_id": cursor}
        return sorted(ids)

    def test(self, model):
        result = self.generate(model, "请只回答 OK。", tokens=1024)
        if not any(isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip()
                   for item in result.get("output", []) if isinstance(item, dict) and item.get("type") == "message"
                   and isinstance(item.get("content"), list) for part in item["content"]):
            raise ProviderError("模型没有返回文字，请确认所选模型支持对话。")
        return "连接成功，模型可以正常回复。"

    def _qwen_search(self, model, query, instructions, tokens):
        # Qwen Chat Completions exposes search counts, not verifiable source URLs.
        # Use the same Qwen origin's Responses endpoint for public queries only.
        if not isinstance(query, str):
            raise ProviderError(_TOOL)
        body = dict(model=model, input=query, instructions=instructions,
                    tools=[{"type": "web_search"}], max_output_tokens=tokens)
        if self.reasoning:
            body["enable_thinking"] = self.reasoning == "enabled"
        data = self._request("responses", body)
        if data.get("status") not in ("completed", None):
            raise ProviderError(_INVALID)
        links, texts = [], []
        for row in data["output"]:
            if row.get("type") == "web_search_call" and row.get("status") == "completed":
                links.extend(s["url"] for s in row.get("action", {}).get("sources", []) if s.get("url"))
            if row.get("type") == "message":
                texts.extend(s["text"] for s in row["content"] if s.get("type") == "output_text")
        usage = data.get("usage") or {}
        return _output("\n".join(texts), [], links, usage.get("input_tokens"), usage.get("output_tokens"))

    def _generate(self, model, items, tools, instructions, required, limit, tokens):
        model = _model(model)
        kind, level, speed = self.kind, self.reasoning, self.speed
        if kind == "qwen" and len(tools) == 1 and tools[0].get("type") == "web_search":
            return self._qwen_search(model, items, instructions, tokens)
        if kind in ("openai", "responses"):
            body = dict(model=model, store=False, input=items, instructions=instructions, max_output_tokens=tokens)
            if tools:
                body.update(tools=list(tools), tool_choice="required" if required else "auto",
                            parallel_tool_calls=False, max_tool_calls=limit)
            if level:
                body["reasoning"] = {"effort": level}
            if speed:
                body["service_tier"] = speed
            data = self._request("responses", body)
            if data.get("status") not in (None, "completed") or not isinstance(data.get("output"), list):
                raise ProviderError(_INVALID)
            return data
        messages = _messages(items, kind, self._calls)
        options = _features(tools, kind, required, limit)
        if kind == "gemini":
            path = _gem_model(model)
            config = {"maxOutputTokens": tokens}
            if level:
                config["thinkingConfig"] = {"thinkingLevel": level.upper()}
            body = dict(contents=messages, generationConfig=config, **options)
            if instructions:
                body["systemInstruction"] = {"parts": [{"text": instructions}]}
            if speed:
                body["serviceTier"] = speed
        elif kind == "claude":
            path = "messages"
            body = dict(model=model, max_tokens=tokens, messages=messages, **options)
            if instructions:
                body["system"] = instructions
            if level:
                body["output_config"] = {"effort": level}
            if speed:
                body["service_tier"] = speed
        else:
            path = "chat/completions"
            if instructions:
                messages.insert(0, {"role": "system", "content": instructions})
            body = dict(model=model, messages=messages, stream=False, **options)
            if kind == "compatible" and level:
                body["max_completion_tokens"] = tokens
            else:
                body["max_tokens"] = tokens
            if level:
                if kind == "qwen":
                    body["enable_thinking"] = level == "enabled"
                elif kind == "deepseek":
                    body["thinking"] = {"type": "disabled" if level == "none" else "enabled"}
                    if level != "none":
                        body["reasoning_effort"] = level
                else:
                    body["reasoning_effort"] = level
            if speed:
                body["service_tier"] = speed
        return _normalize(self._request(path, body), kind, self._calls)

    def generate(self, model, items, tools=(), *, instructions="", required=False, limit=4, tokens=6000):
        try:
            return self._generate(model, items, tools, instructions, required, limit, tokens)
        except ProviderError:
            raise
        except (TypeError, KeyError, ValueError, AttributeError, IndexError, RecursionError, OverflowError):
            raise ProviderError(_INVALID) from None

    def image(self, model, prompt, images):
        if self.kind != "gemini":
            raise ProviderError(_TOOL)
        parts = [{"text": prompt}]
        for _, raw in images:
            encoded = base64.b64encode(raw).decode("ascii")
            _, mime = _decode(encoded)
            parts.append({"inlineData": {"mimeType": mime, "data": encoded}})
        body = {"contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}}
        data = self._request(_gem_model(model), body)
        self.image_usage = data.get("usageMetadata") or {}
        try:
            for candidate in data.get("candidates", []):
                if candidate.get("finishReason", "STOP") != "STOP":
                    continue
                for part in candidate.get("content", {}).get("parts", []):
                    blob = part.get("inlineData") or part.get("inline_data")
                    if blob and not part.get("thought"):
                        raw, mime = _decode(blob.get("data"))
                        if mime == blob.get("mimeType", blob.get("mime_type")):
                            return raw
        except (AttributeError, TypeError):
            raise ProviderError(_INVALID) from None
        raise ProviderError("没有收到可用图片，请检查生图模型及输入内容。")
