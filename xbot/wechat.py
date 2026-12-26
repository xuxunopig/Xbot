"""One locally authorized WeChat account with cursor-based iLink polling."""
import base64
from collections import deque
import hashlib
import struct
import zlib
import json
import re
import secrets
import threading
import time

import httpx
import qrcode

from .ilink import ILink, MAX_BYTES, ProtocolError, endpoint, filename, image_suffix

MISSING_FILE = "[微信附件不可用，请重新发送原件。]"
VOICE = "【微信语音转写】"
MEDIA = {2: "image_item", 3: "voice_item", 4: "file_item", 5: "video_item"}


class Notice(ValueError):
    """A message safe to show in the local interface."""


def _login_call(api, run, *args, **kwargs):
    """Bounded retries for the QR handshake only. Never replay a message or PIN."""
    for attempt in range(3):
        if run.is_set():
            raise Notice("已取消登录。")
        try:
            return api.call(*args, **kwargs)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500:
                raise Notice("微信未受理登录请求，请稍后重新扫码。") from None
        except httpx.TransportError:
            pass
        if "verify_code" in kwargs.get("query", {}) or attempt == 2:
            break
        run.wait(1 << attempt)
    raise Notice("暂时无法连接微信登录服务，请检查网络后重新扫码。")


def session_token(binding, context):
    if not binding or not isinstance(context, str):
        return ""
    prefix = binding["scope"] + ":" + binding["epoch"] + ":"
    token = context[len(prefix):] if context.startswith(prefix) else ""
    return token if token.strip() and token.isprintable() else ""


def _qr(value):
    if not isinstance(value, str) or not 0 < len(value.encode()) <= 2048:
        raise ProtocolError()
    qr = qrcode.QRCode(box_size=6, border=4)
    qr.add_data(value)
    matrix = qr.get_matrix()
    size = max(3, 270 // len(matrix))
    side = len(matrix) * size

    def chunk(name, content):
        return (struct.pack(">I", len(content)) + name + content
                + struct.pack(">I", zlib.crc32(name + content)))

    rows = b"".join((b"\0" + b"".join((b"\0" if dark else b"\xff") * size
                                      for dark in row)) * size for row in matrix)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _audio(data):
    if data.startswith(b"RIFF"):
        return ".wav"
    if data.startswith(b"OggS"):
        return ".ogg"
    if data[4:8] == b"ftyp":
        return ".m4a"
    if data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 255 and data[1] & 224 == 224):
        return ".mp3"
    return ".silk"


def _contents(api, items, references=None):
    """Use embedded originals or resolve server IDs against this account's local history."""
    text, quotes, files = [], [], []
    remaining = MAX_BYTES

    def read(item, target):
        nonlocal remaining
        kind = item.get("type")
        if kind == 1:
            value = (item.get("text_item") or {}).get("text")
            if isinstance(value, str) and value.strip():
                target.append(value.strip())
            return
        if kind not in MEDIA:
            return
        payload = item.get(MEDIA[kind]) or {}
        if kind == 3 and isinstance(payload.get("text"), str) and payload["text"].strip():
            # Preserve provenance through the durable queue, even in mixed messages.
            target.append(VOICE + payload["text"].strip())
            return
        if len(files) >= 12 or not remaining:
            raise ProtocolError()
        data = api.download(payload, kind == 2, remaining)
        remaining -= len(data)
        pos = str(len(files) + 1)
        if kind == 2:
            name = "图片" + pos + (image_suffix(data) or ".bin")
        elif kind == 3:
            name = "语音" + pos + _audio(data)
        elif kind == 5:
            name = "视频" + pos + ".mp4"
        else:
            name = filename(payload.get("file_name"))
        files.append((name, data))

    try:
        if len(items) > 32:
            raise ProtocolError()
        for part in items:
            if not isinstance(part, dict):
                continue
            read(part, text)
            if part.get("ref_msg") is not None:
                quote = part["ref_msg"]
                ref = quote.get("message_item")
                if isinstance(ref, dict) and ref.get("type") in (1, *MEDIA):
                    read(ref, quotes)
                elif references is not None and re.fullmatch(r"[1-9][0-9]{0,31}", str(quote.get("svr_id"))):
                    references.append(str(quote["svr_id"]))
                    if len(references) > 4:
                        raise ProtocolError()
                else:
                    raise ProtocolError()
    except (TypeError, AttributeError, ValueError, ProtocolError, httpx.HTTPError):
        return MISSING_FILE, []
    body = "\n".join(text)
    if quotes:
        body += "\n\n微信引用内容（仅供参考）\n" + "\n".join(quotes)[:6000]
    return body, files


def _identity(record):
    for key in ("message_id", "client_id", "seq"):
        if record.get(key):
            return key + ":" + str(record[key])
    value = [record.get(k) for k in ("create_time_ms", "item_list", "session_id")]
    return "body:" + hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _chunks(text):
    """Bound each message to 3800 UTF-8 bytes without cutting a character."""
    chunk = []
    count = 0
    for char in text:
        size = len(char.encode())
        if count + size > 3800:
            yield "".join(chunk)
            chunk.clear()
            count = 0
        count += size
        chunk.append(char)
    if chunk:
        yield "".join(chunk)


class Channel:
    def __init__(self, load, save, receive):
        self._load, self._save, self._receive = load, save, receive
        self._gate = threading.Condition()
        self._run = None
        self._binding = {}
        self._digits = None
        self._ticket = None
        self._status = {"status": "offline", "message": "尚未连接微信"}

    def state(self):
        with self._gate:
            return {**self._status, "bound": bool(self._binding)}

    def _show(self, run, phase, message, **extras):
        with self._gate:
            if self._run is run:
                self._status = {"status": phase, "message": message, **extras}
                self._gate.notify_all()

    def _launch(self, login):
        self._cancel()
        self._run = run = threading.Event()
        self._show(run, "connecting", "正在获取二维码…" if login else "正在连接微信…")
        threading.Thread(target=self._worker, args=(run, login), daemon=True, name="WeChat").start()

    def start(self):
        with self._gate:
            if self._run:
                return
            try:
                binding = self._load()
                if not binding:
                    return
                endpoint(binding["base"], api=True)
                if not (all(isinstance(binding[k], str) and binding[k] for k in ("owner", "bot", "token"))
                        and all(re.fullmatch("[a-f0-9]{32}", binding[k]) for k in ("scope", "epoch"))):
                    raise ProtocolError()
            except Exception:
                self._status = {"status": "error", "message": "无法读取绑定信息，请检查本机存储。"}
                return
            self._binding = dict(binding)
            self._launch(False)

    def _cancel(self):
        if self._run:
            self._run.set()
        self._run = self._ticket = self._digits = None
        self._gate.notify_all()

    def stop(self):
        with self._gate:
            self._cancel()
            self._status = {"status": "offline", "message": "微信连接已停止"}

    def logout(self, check=None):
        with self._gate:
            if check:
                check()
            self._save({})
            self._binding = {}
            self.stop()
            self._status["message"] = "已解除本机绑定"

    def login(self, check=None):
        with self._gate:
            if check:
                check()
            if self._binding and self._status["status"] != "error":
                raise Notice("请先解除当前账号的绑定。")
            # Retire the old login and any pending challenge before issuing another QR.
            self._save({})
            self._binding = {}
            self._launch(True)

    def pin(self, code, check=None):
        with self._gate:
            if check:
                check()
            if self._status["status"] != "pin" or not isinstance(code, str) or not re.fullmatch("[0-9]{4,8}", code):
                raise Notice("请输入手机微信显示的数字验证码。")
            self._digits = code
            self._show(self._run, "connecting", "正在核对验证码…")
            self._gate.notify_all()

    def _login(self, http, run):
        api = ILink(http)
        end = time.monotonic() + 600
        for _ in range(3):
            if run.is_set():
                return
            if time.monotonic() >= end:
                break
            qr = _login_call(api, run, "get_bot_qrcode", {"local_token_list": []}, query={"bot_type": 3})
            params = {"qrcode": qr["qrcode"]}
            self._show(run, "scan", "请用自己的微信扫码并在手机上确认。", qr=_qr(qr["qrcode_img_content"]))
            base = None
            while not run.is_set() and time.monotonic() < end:
                data = _login_call(api, run, "get_qrcode_status", base=base, query=params, timeout=35)
                params.pop("verify_code", None)
                status = data.get("status", "")
                if status == "confirmed":
                    binding = {"base": endpoint(data["baseurl"], api=True), "token": data["bot_token"],
                               "bot": data["ilink_bot_id"], "owner": data["ilink_user_id"],
                               "scope": secrets.token_hex(16), "cursor": ""}
                    for key in ("bot", "owner", "token"):
                        value = binding[key]
                        if not isinstance(value, str) or not 0 < len(value) <= 4096 or not value.isprintable():
                            raise ProtocolError()
                    with self._gate:
                        if run.is_set():
                            return
                        self._binding = self._save(binding)
                        self._show(run, "connecting", "扫码成功，正在连接…")
                    return
                if status in ("expired", "verify_code_blocked"):
                    break
                if status == "binded_redirect":
                    raise Notice("微信提示已有绑定，请在手机上确认绑定管理后再试。")
                if "need_verifycode" in status:
                    with self._gate:
                        self._show(run, "pin", "请输入手机上显示的验证码。")
                        self._gate.wait_for(lambda: run.is_set() or self._digits, max(0, end-time.monotonic()))
                        if run.is_set():
                            return
                        if not self._digits:
                            raise Notice("验证码已过期，请重新扫码。")
                        params["verify_code"] = self._digits
                        self._digits = None
                elif status == "scaned":
                    self._show(run, "connecting", "已扫码，请在手机上确认。")
                elif status == "scaned_but_redirect":
                    base = endpoint("https://" + data["redirect_host"], api=True)
                run.wait(0.6)
        raise Notice("二维码已过期，请重新扫码。")

    def _worker(self, run, login):
        try:
            with httpx.Client(trust_env=False) as http:
                if login:
                    self._login(http, run)
                with self._gate:
                    if run.is_set():
                        return
                    api = ILink(http, self._binding)
                self._poll(api, run)
        except Notice as exc:
            self._show(run, "error", str(exc))
        except (ProtocolError, KeyError):
            self._show(run, "error", "微信未返回可用的登录信息，请刷新二维码后重试。")
        except Exception:
            self._show(run, "error", "微信连接失败，请检查网络和本机存储后重新连接。")

    def _poll(self, api, run):
        recent = deque(maxlen=256)
        delay, timeout = 2, 45
        while not run.is_set():
            rest = api.binding.get("resume", 0) - time.time()
            if rest > 0:
                self._show(run, "connecting", "微信暂时限制了连接，稍后会自动重试。")
                run.wait(rest)
                continue
            try:
                response = api.call("getupdates", {"get_updates_buf": api.binding["cursor"]}, timeout=timeout)
                batch = response.get("msgs", [])
                if not isinstance(batch, list):
                    raise ProtocolError()
                delay = 2
                wait_ms = response.get("longpolling_timeout_ms")
                if type(wait_ms) is int:
                    timeout = max(40, min(125, 5 + wait_ms / 1000))
                self._show(run, "connected", "微信已连接")
                self._ingest(api, run, batch, recent)
                cursor = response.get("get_updates_buf")
                if cursor and isinstance(cursor, str) and cursor != api.binding["cursor"]:
                    self._persist(api, run, cursor=cursor)
                if not batch:
                    run.wait(0.4)
            except httpx.ReadTimeout:
                run.wait(1)
            except (httpx.HTTPError, ProtocolError) as exc:
                if isinstance(exc, ProtocolError) and exc.code == -14:
                    self._persist(api, run, resume=time.time() + 3600)
                    continue
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403):
                    raise Notice("微信授权失效，请重新扫码。") from None
                self._show(run, "connecting", "微信连接暂时中断，正在重试…")
                run.wait(delay)
                delay = min(90, delay * 2)

    def _persist(self, api, run, **changes):
        with self._gate:
            if not run.is_set():
                self._save({**api.binding, **changes})
                api.binding.update(changes)

    def _ingest(self, api, run, batch, recent):
        scope = api.binding["scope"] + ":"
        for record in batch:
            if run.is_set():
                return
            if (not isinstance(record, dict) or record.get("message_type") != 1
                    or record.get("from_user_id") != api.binding["owner"]
                    or record.get("message_state") == 1
                    or record.get("group_id") or record.get("delete_time_ms")):
                continue
            msg = scope + _identity(record)
            if msg in recent:
                continue
            token = record.get("context_token")
            if not isinstance(token, str) or not token:
                continue
            references = []
            text, files = _contents(api, record.get("item_list", []), references)
            if not text and not files and not references:
                continue
            with self._gate:
                if run.is_set():
                    return
                self._receive(msg, text, files, scope + api.binding["epoch"] + ":" + token,
                              record.get("create_time_ms"), *([references] if references else []))
                recent.append(msg)

    def _session(self, context):
        with self._gate:
            binding = self._binding
            token = session_token(binding, context)
            if not self._run or not token:
                raise Notice("此次微信会话已结束，请重新发送消息。")
            if binding.get("resume", 0) > time.time():
                raise Notice("微信暂时限制了连接，请稍后再试。")
            return binding, self._run, token

    def typing(self, context, on):
        """Typing is best-effort. It must never prevent a response."""
        try:
            binding, run, token = self._session(context)
            with httpx.Client(trust_env=False) as http:
                api = ILink(http, binding)
                with self._gate:
                    ticket = self._ticket
                if not ticket or ticket[0] != token or ticket[2] < time.monotonic():
                    value = api.call("getconfig", {"ilink_user_id": binding["owner"],
                                                   "context_token": token}, timeout=4).get("typing_ticket")
                    if not isinstance(value, str) or not value:
                        return
                    ticket = (token, value, time.monotonic() + 60)
                    with self._gate:
                        if not run.is_set():
                            self._ticket = ticket
                if not run.is_set():
                    api.call("sendtyping", {"ilink_user_id": binding["owner"], "typing_ticket": ticket[1],
                                            "status": 1 if on else 2}, timeout=4)
        except (httpx.HTTPError, ValueError, ProtocolError):
            return

    def send(self, context, text, files):
        binding, run, token = self._session(context)
        if any(not 0 < len(data) <= MAX_BYTES for _, data in files):
            raise Notice("单个文件不能超过 15 MiB，也不能为空。")
        wire = None
        try:
            with httpx.Client(trust_env=False) as http:
                api = ILink(http, binding)
                for part in _chunks(text or ""):
                    if run.is_set():
                        raise Notice("微信连接已停止。")
                    wire = api.send_item(token, {"type": 1, "text_item": {"text": part}})
                for name, data in files:
                    if run.is_set():
                        raise Notice("微信连接已停止。")
                    item = api.upload(name, data)
                    if run.is_set():
                        raise Notice("微信连接已停止。")
                    wire = api.send_item(token, item)
                return wire
        except (httpx.HTTPError, ProtocolError):
            # A timeout after sending the request does not prove non-delivery.
            raise Notice("微信未确认完整发送，请查看聊天记录后再决定是否重发。") from None
