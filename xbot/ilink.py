"""Small iLink HTTPS client following Tencent's public protocol reference."""
import base64
import ctypes as ct
import hashlib
import json
import re
import secrets
from urllib.parse import urlsplit

import httpx

API = "https://ilinkai.weixin.qq.com"
CDN = "https://novac2c.cdn.weixin.qq.com/c2c"
MAX_BYTES = 15 * 1024 * 1024
VERSION = "3.0.0/Xbot-1.0.1"


class ProtocolError(Exception):
    """Use numeric status only. Server messages or URLs might include credentials."""

    def __init__(self, code=None):
        super().__init__("微信服务未能完成请求。")
        self.code = code


def _cdn_aes(key, data, *, decrypt=False):
    """Use Windows CNG's AES-128-ECB and block padding for iLink media only."""
    if (not isinstance(key, bytes) or len(key) != 16 or not isinstance(data, bytes)
            or not 0 < len(data) <= MAX_BYTES + (16 if decrypt else 0)
            or (decrypt and len(data) % 16)):
        raise ProtocolError()
    dll = ct.WinDLL("bcrypt.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    handle, size, wide = ct.c_void_p, ct.c_ulong, ct.c_wchar_p
    dll.BCryptOpenAlgorithmProvider.argtypes = [ct.POINTER(handle), wide, wide, size]
    dll.BCryptSetProperty.argtypes = [handle, wide, handle, size, size]
    dll.BCryptGenerateSymmetricKey.argtypes = [handle, ct.POINTER(handle), handle, size, handle, size, size]
    dll.BCryptDestroyKey.argtypes = [handle]
    dll.BCryptCloseAlgorithmProvider.argtypes = [handle, size]
    transform = dll.BCryptDecrypt if decrypt else dll.BCryptEncrypt
    transform.argtypes = [handle, handle, size, handle, handle, size, handle, size, ct.POINTER(size), size]

    def check(status):
        if status != 0:
            raise ProtocolError()

    provider, secret, used = handle(), handle(), size()
    check(dll.BCryptOpenAlgorithmProvider(ct.byref(provider), "AES", None, 0))
    try:
        mode = ct.create_unicode_buffer("ChainingModeECB")
        check(dll.BCryptSetProperty(provider, "ChainingMode", mode, ct.sizeof(mode), 0))
        check(dll.BCryptGenerateSymmetricKey(provider, ct.byref(secret), None, 0, key, len(key), 0))
        try:
            output = ct.create_string_buffer(len(data) + 16)
            block_padding = 1
            check(transform(secret, data, len(data), None, None, 0, output,
                            len(output), ct.byref(used), block_padding))
            return output[:used.value]
        finally:
            dll.BCryptDestroyKey(secret)
    finally:
        dll.BCryptCloseAlgorithmProvider(provider, 0)


def endpoint(url, *, api=False):
    """Only send credentials to iLink. Never follow arbitrary HTTP redirects."""
    if not isinstance(url, str) or len(url) > 8192 or re.search(r"[\s\\\x00-\x1f]", url):
        raise ProtocolError()
    try:
        parsed = urlsplit(url)
        if parsed.port not in (None, 443):
            raise ProtocolError()
    except ValueError:
        raise ProtocolError() from None
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
            or parsed.fragment or not parsed.hostname):
        raise ProtocolError()
    if api:
        if (not re.fullmatch(r"ilinkai[a-z0-9.-]*\.weixin\.qq\.com", parsed.hostname)
                or parsed.path not in ("", "/") or parsed.query):
            raise ProtocolError()
        return url.rstrip("/")
    if not re.fullmatch(r"(?:[a-z0-9-]+\.)+weixin\.qq\.com", parsed.hostname):
        raise ProtocolError()
    return url


def filename(name):
    name = re.split(r"[/\\]", str(name or ""))[-1]
    name = re.sub(r'[^\w .()+\-一-鿿]', "_", name).strip(" .")
    name = name[-120:].strip(" .") or "附件.bin"
    if re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM\d|LPT\d)(?:\..*)?", name):
        name = "_" + name
    return name


def image_suffix(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return ""


def read_limited(response, limit):
    response.raise_for_status()
    result = bytearray()
    for block in response.iter_bytes(chunk_size=65536):
        if len(result) + len(block) > limit:
            raise ProtocolError()
        result.extend(block)
    return bytes(result)


class ILink:
    def __init__(self, http, binding=None):
        self.http = http
        self.binding = binding or {}
        self.base = endpoint(self.binding["base"], api=True) if binding else API

    def call(self, action, body=None, *, base=None, query=None, timeout=15):
        headers = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(3 << 16)}
        if body is not None:
            random_id = str(secrets.randbits(32)).encode()
            headers["AuthorizationType"] = "ilink_bot_token"
            headers["X-WECHAT-UIN"] = base64.b64encode(random_id).decode()
            if self.binding:
                headers["Authorization"] = "Bearer " + self.binding["token"]
                body = {**body, "base_info": {"channel_version": VERSION, "bot_agent": "Xbot/1.0.1"}}
        origin = endpoint(base, api=True) if base and not self.binding else self.base
        method = "POST" if body is not None else "GET"
        with self.http.stream(method, origin + "/ilink/bot/" + action, json=body,
                              params=query, headers=headers, timeout=timeout,
                              follow_redirects=False) as response:
            raw = read_limited(response, 4 * 1024 * 1024)
        try:
            result = json.loads(raw)
        except (ValueError, RecursionError):
            raise ProtocolError() from None
        if not isinstance(result, dict):
            raise ProtocolError()
        codes = [result.get("ret"), result.get("errcode")]
        if -14 in codes:
            raise ProtocolError(-14)
        if any(codes):
            raise ProtocolError(next((c for c in codes if type(c) is int and c), None))
        return result

    def send_item(self, token, item):
        result = self.call("sendmessage", {"msg": {
            "from_user_id": "", "to_user_id": self.binding["owner"],
            "client_id": "xbot-" + secrets.token_hex(16),
            "message_type": 2, "message_state": 2,
            "context_token": token, "item_list": [item],
        }}, timeout=httpx.Timeout(30, connect=7, write=8))
        if not any(field in result for field in ("ret", "errcode", "message_id")):
            raise ProtocolError()
        return result.get("message_id")

    def upload(self, name, data):
        if not 0 < len(data) <= MAX_BYTES:
            raise ProtocolError()
        image = bool(image_suffix(data))
        video = name.lower().endswith(".mp4") and data[4:8] == b"ftyp"
        # Media encryption and MD5 are required by iLink's CDN wire format.
        key = secrets.token_bytes(16)
        ref = secrets.token_hex(16)
        blob = _cdn_aes(key, data)
        ticket = self.call("getuploadurl", {
            "filekey": ref, "media_type": 1 if image else 2 if video else 3,
            "to_user_id": self.binding["owner"], "rawsize": len(data),
            "rawfilemd5": hashlib.md5(data, usedforsecurity=False).hexdigest(),
            "filesize": len(blob), "no_need_thumb": True, "aeskey": key.hex(),
        })
        target = ticket.get("upload_full_url")
        params = None
        if not target:
            if not ticket.get("upload_param"):
                raise ProtocolError()
            target = CDN + "/upload"
            params = {"encrypted_query_param": ticket["upload_param"], "filekey": ref}
        with self.http.stream("POST", endpoint(target), params=params, content=blob,
                              headers={"Content-Type": "application/octet-stream"},
                              timeout=90, follow_redirects=False) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise ProtocolError()
            handle = response.headers.get("x-encrypted-param")
        if not handle:
            raise ProtocolError()
        media = {"encrypt_query_param": handle, "encrypt_type": 1,
                 "aes_key": base64.b64encode(key.hex().encode()).decode()}
        if image:
            return {"type": 2, "image_item": {"media": media, "mid_size": len(blob)}}
        if video:
            return {"type": 5, "video_item": {"media": media, "video_size": len(blob)}}
        return {"type": 4, "file_item": {"media": media, "file_name": filename(name),
                                        "len": str(len(data))}}

    def download(self, item, image, limit):
        media = item.get("media")
        if not isinstance(media, dict) or not (media.get("full_url") or media.get("encrypt_query_param")):
            raise ProtocolError()
        url = media.get("full_url")
        params = None if url else {"encrypted_query_param": media["encrypt_query_param"]}
        for attempt in range(2):
            try:
                with self.http.stream("GET", endpoint(url or CDN + "/download"), params=params,
                                      timeout=httpx.Timeout(30, connect=8),
                                      follow_redirects=False) as response:
                    data = read_limited(response, limit + 16)
                break
            except httpx.TransportError:
                if attempt:
                    raise
        if image and item.get("aeskey"):
            key = bytes.fromhex(item["aeskey"])
        elif media.get("aes_key"):
            key = base64.b64decode(media["aes_key"], validate=True)
            if len(key) == 32:
                key = bytes.fromhex(key.decode("ascii"))
        elif image and len(data) <= limit and image_suffix(data):
            return data
        else:
            raise ProtocolError()
        result = _cdn_aes(key, data, decrypt=True)
        if not 0 < len(result) <= limit:
            raise ProtocolError()
        return result
