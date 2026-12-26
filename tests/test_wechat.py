"""Offline tests. No real login or network calls are used."""
import json
import threading
from collections import deque
from unittest import TestCase
from unittest.mock import Mock, patch

import httpx

from xbot.ilink import API, ILink, ProtocolError, _cdn_aes, endpoint, filename
from xbot.wechat import Channel, MISSING_FILE, VOICE, _chunks, _login_call, Notice


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)


def binding():
    return dict(base=API, bot="test-bot", owner="test-owner", token="test",
                scope="a" * 32, epoch="e" * 32, cursor="")


class WeChatTest(TestCase):
    def setUp(self):
        self.saved = []
        self.inbox = []
        def save(item):
            self.saved.append(item)
            return dict(item, epoch="e" * 32) if item else {}

        self.ch = Channel(binding, save, lambda *args: self.inbox.append(args))
        self.ch._binding = binding()
        self.run = self.ch._run = threading.Event()
        self.context = "a" * 32 + ":" + "e" * 32 + ":reply"

    def test_cdn_aes_interoperability(self):
        # NIST FIPS 197 Appendix C.1 vector, followed by a full block of PKCS#7 padding.
        key = bytes(range(16))
        plain = bytes(range(0, 256, 17))
        expected = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a 954f64f2e4e86e9eee82d20216684899")
        self.assertEqual(_cdn_aes(key, plain), expected)
        self.assertEqual(_cdn_aes(key, expected, decrypt=True), plain)
        for size in (1, 15, 16, 17, 31, 32, 63, 4097, 65536):
            data = bytes(i % 256 for i in range(size))
            blob = _cdn_aes(key, data)
            self.assertEqual(len(blob), (size // 16 + 1) * 16)
            self.assertEqual(_cdn_aes(key, blob, decrypt=True), data)
        with self.assertRaises(ProtocolError):
            _cdn_aes(key, expected[:-1], decrypt=True)
        with self.assertRaises(ProtocolError):
            _cdn_aes(key[:8], plain)

    def test_endpoint(self):
        for bad in ("http://ilinkai.weixin.qq.com", "https://example.org/",
                    "https://example.org@ilinkai.weixin.qq.com/", "https://ilinkai.weixin.qq.com:8443/",
                    "https://ilinkai.weixin.qq.com/redirect", "https://ilinkai.weixin.qq.com.example.org"):
            with self.assertRaises(ProtocolError):
                endpoint(bad, api=True)
        self.assertEqual(filename("../../report.xlsx"), "report.xlsx")
        self.assertEqual(filename("CON.txt"), "_CON.txt")
        self.assertEqual(filename("dir\\folder\\文档.docx"), "文档.docx")

    def test_qr_retry_limits_and_cancel(self):
        api = Mock()
        api.call.side_effect = [httpx.ConnectTimeout("timeout"), {"qrcode": "sample"}]
        with patch.object(self.run, "wait") as wait:
            self.assertEqual(_login_call(api, self.run, "get_bot_qrcode"), {"qrcode": "sample"})
            wait.assert_called_once_with(1)
            api.call.reset_mock()
            api.call.side_effect = httpx.ConnectTimeout("timeout")
            with self.assertRaises(Notice):
                _login_call(api, self.run, "get_qrcode_status")
            self.assertEqual(api.call.call_count, 3)
            api.call.reset_mock()
            with self.assertRaises(Notice):
                _login_call(api, self.run, "get_qrcode_status", query={"verify_code": "1234"})
            self.assertEqual(api.call.call_count, 1)
            self.run.set()
            with self.assertRaises(Notice):
                _login_call(api, self.run, "get_bot_qrcode")
            self.assertEqual(api.call.call_count, 1)

    def test_login_pin_redirect_and_cancel(self):
        steps = iter([
            dict(qrcode="test", qrcode_img_content="sample"),
            dict(status="scaned_but_redirect", redirect_host="ilinkai2.weixin.qq.com"),
            dict(status="need_verifycode"),
            dict(status="confirmed", baseurl=API, bot_token="test", ilink_user_id="test-owner",
                 ilink_bot_id="test-bot"),
        ])
        urls = []

        def respond(req):
            self.assertNotIn("Authorization", req.headers)
            urls.append(req.url)
            if len(urls) == 1:
                self.assertEqual(json.loads(req.content), {"local_token_list": []})
            return httpx.Response(200, json=next(steps))

        self.ch._binding = {}
        with client(respond) as http, patch.object(self.run, "wait", return_value=False):
            th = threading.Thread(target=self.ch._login, args=(http, self.run), daemon=True)
            th.start()
            with self.ch._gate:
                self.ch._gate.wait_for(lambda: self.ch.state()["status"] == "pin", timeout=1)
            self.ch.pin("1234")
            th.join(2)
        self.assertFalse(th.is_alive())
        self.assertEqual(urls[-1].params["verify_code"], "1234")
        self.assertEqual(urls[-1].host, "ilinkai2.weixin.qq.com")
        self.assertEqual(self.saved[-1]["owner"], "test-owner")
        self.assertNotIn("qr", self.ch.state())
        self.assertNotIn("token", self.ch.state())
        self.ch.logout()
        self.assertTrue(self.run.is_set())
        self.assertEqual(self.saved[-1], {})
        self.assertFalse(self.ch.state()["bound"])

    def test_poll_owner_quote_dedup_and_cursor(self):
        item = {"type": 1, "text_item": {"text": "问题"},
                "ref_msg": {"message_item": {"type": 1, "text_item": {"text": "资料"}}}}
        msg = dict(from_user_id="test-owner", message_type=1, context_token="reply", message_id=21,
                   create_time_ms=1700000000000,
                   item_list=[item, {"type": 3, "voice_item": {"text": "语音内容"}}])
        batch = [dict(msg, message_state=1, message_id=20), msg, msg, dict(msg, message_id=22, from_user_id="else"),
                 dict(msg, message_id=23, group_id="group"), dict(msg, message_id=24, message_type=2),
                 dict(msg, message_id=25, delete_time_ms=1)]
        api = ILink(None, self.ch._binding)

        def reply(action, payload, **kwargs):
            self.assertEqual(action, "getupdates")
            if payload["get_updates_buf"]:
                self.run.set()
            return {"msgs": batch, "get_updates_buf": "cursor"}

        api.call = reply
        self.ch._poll(api, self.run)
        self.assertEqual(len(self.inbox), 1)
        mid, text, files, context, created = self.inbox[0]
        self.assertEqual(created, 1700000000000)
        self.assertTrue(mid.startswith("a" * 32 + ":"))
        self.assertIn("问题\n" + VOICE + "语音内容", text)
        self.assertIn("资料", text)
        self.assertEqual(context, self.context)
        self.assertFalse(files)
        self.assertEqual(self.saved, [{**binding(), "cursor": "cursor"}])

    def test_server_id_quote_is_kept_without_embedded_payload(self):
        part={"type":1,"text_item":{"text":"查看"},"ref_msg":{"svr_id":"888"}}
        msg=dict(from_user_id="test-owner",message_type=1,context_token="reply",item_list=[part])
        self.ch._ingest(ILink(None,binding()),self.run,[msg],deque())
        self.assertEqual(self.inbox[0][-1],["888"])
        self.assertEqual(self.inbox[0][1],"查看")

    def test_no_cursor_on_failed_write(self):
        api = ILink(None, self.ch._binding)
        self.ch._receive = Mock(side_effect=OSError)
        api.call = Mock(return_value={"msgs": [{"from_user_id": "test-owner", "message_type": 1,
                                               "context_token": "reply",
                                               "item_list": [{"type": 1, "text_item": {"text": "ok"}}]}],
                                      "get_updates_buf": "next"})
        with self.assertRaises(OSError):
            self.ch._poll(api, self.run)
        self.assertEqual(self.saved, [])

    def test_malformed_media_not_used(self):
        item = {"type": 2, "image_item": {"thumb_media": {"full_url": "https://example.org/test"}}}
        msg = dict(from_user_id="test-owner", message_type=1, context_token="reply", item_list=[item])
        self.ch._ingest(ILink(None, binding()), self.run, [msg], deque())
        self.assertEqual(self.inbox[0][1:3], (MISSING_FILE, []))

    def test_transport(self):
        bodies, cdn = [], []

        def respond(req):
            if req.url.host.startswith("novac2c."):
                self.assertNotIn("Authorization", req.headers)
                if req.method == "POST":
                    cdn.append(req.content)
                    return httpx.Response(200, headers={"x-encrypted-param": "file"})
                return httpx.Response(200, content=cdn[0])
            self.assertEqual(req.headers["Authorization"], "Bearer test")
            body = json.loads(req.content)
            if req.url.path.endswith("/getuploadurl"):
                self.assertEqual(body["media_type"], 3)
                return httpx.Response(200, json={"upload_param": "fixture"})
            bodies.append(body["msg"])
            return httpx.Response(200, json={"ret": 0})

        data = "一份文档".encode()
        with patch("xbot.wechat.httpx.Client", return_value=client(respond)):
            self.ch.send(self.context, "说明", [("资料.txt", data)])
        self.assertEqual([b["item_list"][0]["type"] for b in bodies], [1, 4])
        self.assertTrue(all(b["to_user_id"] == "test-owner" and b["context_token"] == "reply" for b in bodies))
        file = bodies[1]["item_list"][0]["file_item"]
        self.assertNotEqual(cdn[0], data)
        with client(respond) as http:
            self.assertEqual(ILink(http, binding()).download(file, False, 1000), data)

    def test_send_cannot_cross_bindings(self):
        with patch("xbot.wechat.httpx.Client") as http:
            with self.assertRaises(ValueError):
                self.ch.send("b" * 32 + ":reply", "change", [])
            self.ch._binding["epoch"] = "f" * 32
            with self.assertRaises(ValueError):
                self.ch.send(self.context, "old-session", [])
            self.ch.logout()
            with self.assertRaises(ValueError):
                self.ch.send(self.context, "stale", [])
            self.ch.typing(self.context, False)
            http.assert_not_called()

    def test_expired_login_can_rescan_but_stale_tab_cannot_disconnect(self):
        self.ch._show(self.run, "error", "微信授权失效，请重新扫码。")
        with patch("xbot.wechat.threading.Thread") as worker:
            with self.assertRaises(ValueError):
                self.ch.login(check=Mock(side_effect=ValueError))
            self.assertFalse(self.run.is_set())
            worker.assert_not_called()
            self.ch.login()
            worker.return_value.start.assert_called_once()
        self.assertTrue(self.run.is_set())
        self.assertEqual(self.saved, [{}])
        self.assertFalse(self.ch.state()["bound"])
        self.assertEqual(self.ch.state()["status"], "connecting")

    def test_cancelled_qr_confirmation_cannot_rebind(self):
        def respond(req):
            if req.url.path.endswith("/get_bot_qrcode"):
                return httpx.Response(200, json={"qrcode": "test", "qrcode_img_content": "test"})
            self.ch.logout()
            return httpx.Response(200, json=dict(status="confirmed", baseurl=API, bot_token="test",
                                                 ilink_bot_id="test-bot", ilink_user_id="test-owner"))

        self.ch._binding = {}
        with client(respond) as http:
            self.ch._login(http, self.run)
        self.assertEqual(self.saved, [{}])
        self.assertFalse(self.ch.state()["bound"])

    def test_timeout_not_replayed(self):
        sent = Mock(side_effect=httpx.ReadTimeout("timeout"))
        with patch("xbot.wechat.httpx.Client", return_value=client(sent)):
            with self.assertRaisesRegex(ValueError, "未确认"):
                self.ch.send(self.context, "text", [])
            sent.assert_called_once()
        chunks = list(_chunks("你好🌏" * 3000))
        self.assertEqual("".join(chunks), "你好🌏" * 3000)
        self.assertTrue(all(len(x.encode()) <= 3800 for x in chunks))

    def test_typing(self):
        states = []

        def respond(req):
            if req.url.path.endswith("/getconfig"):
                return httpx.Response(200, json={"typing_ticket": "test"})
            states.append(json.loads(req.content)["status"])
            return httpx.Response(200, json={"ret": 0})

        with patch("xbot.wechat.httpx.Client", side_effect=[client(respond), client(respond)]):
            self.ch.typing(self.context, True)
            self.ch.typing(self.context, False)
        self.assertEqual(states, [1, 2])

    def test_cooldown(self):
        api = ILink(None, self.ch._binding)
        api.call = Mock(side_effect=ProtocolError(-14))
        with patch.object(self.run, "wait", side_effect=lambda delay: self.run.set()):
            self.ch._poll(api, self.run)
        self.assertIn("resume", self.saved[-1])
        self.assertEqual(api.call.call_count, 1)
