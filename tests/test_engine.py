"""Windows integration tests with an empty database and local loopback HTTP.

Only the two outbound services are substituted. No installed app or credentials
are needed. All test bindings, messages and file contents are synthetic.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.client import HTTPConnection
import json
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from xbot import ai, profile, wechat
from xbot.engine import Engine
from xbot.panel import Panel
from xbot.store import Store


class LocalChannel:
    def __init__(self, load, save, receive):
        self.load, self.save, self.receive = load, save, receive
        self.sent = []
        self.ended = threading.Event()
        self.fail = False

    def stop(self):
        self.ended.set()

    def state(self):
        return {"bound": bool(self.load()), "status": "connected" if self.load() else "offline"}

    def send(self, context, text, files):
        if self.fail:
            raise TimeoutError
        self.sent.append((context, text, files))

    def typing(self, context, active):
        if not active:
            self.ended.set()

    def logout(self, check=None):
        if check:
            check()
        self.save({})


@unittest.skipUnless(sys.platform == "win32", "Uses Windows per-user storage")
class EngineTests(unittest.TestCase):
    first = "a" * 32
    second = "b" * 32

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.db"
        self.store = Store(self.path)
        self.engine = Engine(self.store, channel=LocalChannel)
        self.addCleanup(self.engine.close)
        self.channel = self.engine.channel
        self.scope = self.first
        self.channel.save({"scope": self.scope, "owner": "test-" + self.scope})
        self.serial = 0
        self.key = secrets.token_urlsafe(24)

        def answer(**kwargs):
            kwargs["usage"](kwargs["model"], 8, 3)
            return "完成", []

        fake = patch.object(ai, "reply", side_effect=answer)
        self.model = fake.start()
        self.addCleanup(fake.stop)
        self.server = Panel(self.engine)
        self.addCleanup(self.server.server_close)
        self.server_thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        self.server_thread.start()
        self.addCleanup(self.server_thread.join, 2)
        self.addCleanup(self.server.shutdown)

        entry = urlsplit(self.server.url).path
        status, headers, _ = self.http(entry, auth=False)
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/")
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]

    def http(self, path, payload=None, *, auth=True, api_header=True, origin=None, epoch=None):
        headers = {"Origin": origin or self.server.origin}
        if auth:
            headers["Cookie"] = self.cookie
        if api_header:
            headers["X-Xbot"] = "1"
            if auth and path.startswith("/api/") and path != "/api/state":
                if epoch is None:
                    epoch = self.api("state").get("epoch")
                if epoch:
                    headers["X-Xbot-Epoch"] = epoch
        method, body = "GET", None
        if payload is not None:
            method, body = "POST", json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            client.request(method, path, body, headers)
            response = client.getresponse()
            return response.status, response.headers, response.read()
        finally:
            client.close()

    def api(self, action, payload=None):
        code, _, body = self.http("/api/" + action, payload)
        self.assertEqual(code, 200)
        return json.loads(body)

    def configure(self):
        self.api("settings", {"key": self.key, "model": "example-chat"})

    def incoming(self, text, files=(), *, scope=None, seq=None):
        self.serial += 1
        account = scope or self.scope
        mid = account + ":" + str(seq or self.serial)
        epoch = self.store.config("binding").get("epoch", "")
        self.channel.receive(mid, text, list(files), account + ":" + epoch + ":local-session", int(time.time()*1000))

    def turn(self, text, files=()):
        self.incoming(text, files)
        item = self.engine.claim()
        self.assertIsNotNone(item)
        self.channel.ended.clear()
        self.engine.process(item)
        self.assertTrue(self.channel.ended.wait(3))
        return self.channel.sent[-1][1]

    def test_local_panel_and_encrypted_settings(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        status, _, body = self.http("/api/state", auth=False)
        self.assertEqual(status, 403)
        self.assertIn("桌面", json.loads(body)["error"])
        self.assertEqual(self.http("/api/state", api_header=False)[0], 403)
        self.assertEqual(self.http("/api/state", origin="https://example.org")[0], 403)
        self.assertEqual(self.http("/api/settings", {"key": self.key}, auth=False)[0], 403)
        self.assertEqual(self.http("/api/settings", {}, api_header=False)[0], 403)
        self.assertFalse(self.api("state")["configured"])
        self.assertEqual(self.http("/")[0], 200)
        self.configure()
        with patch.object(ai, "test", return_value="可用") as check:
            self.assertEqual(self.api("test", {"key": "", "model": "example-chat"})["message"], "可用")
            check.assert_called_once_with(self.key, "example-chat")
        self.api("settings", {"key": "", "model": "other-model"})
        state = self.api("state")
        self.assertTrue(state["configured"])
        self.assertEqual(state["model"], "other-model")
        self.assertNotIn(self.key, json.dumps(state))
        with self.store.db() as db:
            protected = db.execute("SELECT v FROM settings WHERE k='api'").fetchone()[0]
            self.assertNotIn(self.key.encode(), protected)
        reopened = Store(self.path)
        self.assertEqual(reopened.config("api")["key"], self.key)
        self.assertEqual(reopened.scope(), self.first)

    def test_desktop_links_expire_and_cannot_be_replayed(self):
        from xbot.__main__ import launcher_request
        state = {"origin": self.server.origin, "cookie": self.cookie, "launcher": self.server.launcher}
        self.assertEqual(self.http("/api/open", {})[0], 403)
        with self.assertRaises(ValueError):
            launcher_request(dict(state, launcher="invalid"), "open")
        with self.assertRaises(ValueError):
            launcher_request(dict(state, origin="https://example.org"), "open")
        first = urlsplit(launcher_request(state, "open")["url"]).path
        second = urlsplit(launcher_request(state, "open")["url"]).path
        self.assertNotEqual(first, second)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.http, first, auth=False) for _ in range(2)]
            results = sorted(job.result(timeout=5)[0] for job in jobs)
        self.assertEqual(results, [303, 403])
        self.assertEqual(self.http(first)[0], 403)
        self.assertEqual(self.http(second, auth=False)[0], 303)
        with patch("xbot.panel.time") as clock:
            clock.monotonic.return_value = 100
            expired = urlsplit(launcher_request(state, "open")["url"]).path
            clock.monotonic.return_value = 160
            self.assertEqual(self.http(expired, auth=False)[0], 403)
        self.assertEqual(self.http("/")[0], 200)
        self.assertNotIn(state["launcher"], json.dumps(self.api("state")))
        self.assertIn("退出", launcher_request(state, "quit")["message"])

    def test_duplicate_inbox_and_restart(self):
        self.configure()
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(self.incoming, "同一条", seq=10) for _ in range(5)]
            for job in jobs:
                job.result(timeout=10)
        self.assertEqual(self.api("state")["active"], 1)
        other = Engine(Store(self.path), channel=LocalChannel)
        self.addCleanup(other.close)
        row = other.claim()
        self.assertIsNotNone(row)
        self.assertIsNone(other.claim())
        other.process(row)
        self.assertTrue(other.channel.ended.wait(3))
        self.incoming("同一条", seq=10)
        self.assertIsNone(self.engine.claim())
        self.assertEqual(len(other.channel.sent), 1)
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(self.api("state")["usage"], {"calls": 1, "input": 8, "output": 3})
        self.assertEqual([m["state"] for m in self.api("messages")["items"]], ["done", "accepted"])

    def test_dynamic_help_and_hot_changes(self):
        self.assertIn("密钥", self.turn("/帮助"))
        self.configure()
        self.assertNotIn("生图", self.turn("/帮助"))
        self.api("settings", {"model": "other", "image_model": "example-image",
                              "speech_model": "example-speech"})
        help_text = self.turn("/帮助")
        self.assertIn("生图", help_text)
        self.assertIn("语音", help_text)
        self.assertEqual(self.api("state")["help"], help_text)
        self.model.assert_not_called()
        self.turn("第一轮")
        self.api("memory", {"text": "用短句回答"})
        self.turn("第二轮")
        call = self.model.call_args.kwargs
        self.assertEqual(call["model"], "other")
        self.assertIn("第一轮", [entry["content"] for entry in call["history"]])
        self.assertIn("用短句回答", call["memory"])
        self.api("role", {"name": "书友", "description": "一起讨论书籍"})
        role = self.api("roles")["items"][1]
        self.api("switch", {"id": role["id"]})
        self.turn("角色会话")
        call = self.model.call_args.kwargs
        self.assertEqual(call["history"], [])
        self.assertIn("书友", call["persona"])
        self.assertIn("用短句回答", call["memory"])
        self.api("forget", {"id": self.api("memory")["items"][0]["id"]})
        self.api("switch", {"id": 0})
        self.turn("回到助手")
        call = self.model.call_args.kwargs
        self.assertEqual(call["persona"], "")
        self.assertEqual(call["memory"], "")
        self.assertNotIn("角色会话", [entry["content"] for entry in call["history"]])

    def test_attachment_scope_deletion_and_account_switch(self):
        self.configure()
        self.api("memory", {"text": "阅读喜好"})
        data = secrets.token_bytes(32)
        self.turn("读一下", [("note.txt", data)])
        self.assertEqual(self.model.call_args.kwargs["files"], [("note.txt", data)])
        result = self.api("messages?q=note.txt")["items"]
        self.assertEqual(len(result), 1)
        msg = result[0]
        file_id = msg["files"][0]["id"]
        link = "/api/file?id=" + str(file_id)
        self.assertEqual(self.http(link, auth=False)[0], 403)
        status, headers, body = self.http(link, api_header=False)
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertEqual(body, data)
        with self.store.db() as db:
            self.assertNotIn(data, db.execute("SELECT content FROM files WHERE id=?", (file_id,)).fetchone()[0])
        self.turn("继续")
        self.assertEqual(self.model.call_args.kwargs["previous"][0]["load"](), data)
        self.api("logout", {})
        self.scope = self.second
        self.channel.save({"scope": self.scope, "owner": "test-" + self.scope})
        self.assertFalse(self.store.config("reply"))
        self.assertFalse(self.api("messages")["items"])
        self.assertFalse(self.api("memory")["items"])
        self.assertEqual(self.api("state")["usage"]["calls"], 0)
        self.assertNotEqual(self.http(link)[0], 200)
        self.assertNotEqual(self.http("/api/delete", {"id": msg["id"]})[0], 200)
        self.incoming("之前的消息", scope=self.first)
        self.assertIsNone(self.engine.claim())
        self.assertFalse(self.store.config("api"))
        self.configure()
        self.model.reset_mock()
        self.turn("新账号")
        self.model.assert_called_once()
        call = self.model.call_args.kwargs
        self.assertEqual(call["history"], [])
        self.assertEqual(call["previous"], [])
        self.assertEqual(call["memory"], "")
        self.channel.save({"scope": self.first, "owner": "test-" + self.first})
        self.api("delete", {"id": msg["id"]})
        self.assertNotEqual(self.http(link)[0], 200)

    def test_delivery_uncertainty_does_not_redeliver(self):
        self.configure()
        self.channel.fail = True
        self.incoming("生成一个结果", seq=22)
        self.engine.process(self.engine.claim())
        self.assertTrue(self.channel.ended.wait(3))
        self.assertEqual(self.api("messages")["items"][-1]["state"], "unknown")
        self.assertTrue(self.api("state")["notice"])
        self.channel.fail = False
        self.incoming("生成一个结果", seq=22)
        self.assertIsNone(self.engine.claim())
        self.assertEqual(self.channel.sent, [])
        self.assertEqual(self.turn("新的问题"), "完成")
        self.assertFalse(self.api("state")["notice"])

    def test_send_recovery_preserves_unrelated_notice(self):
        self.engine._notice = "其他提示"
        self.channel.fail = True
        self.incoming("/帮助")
        self.engine.process(self.engine.claim())
        warning = self.api("state")["notice"]
        self.assertIn("未确认", warning)
        self.assertIn("其他提示", warning)
        self.channel.fail = False
        self.turn("/帮助")
        self.assertEqual(self.api("state")["notice"], "其他提示")

    def test_scheduled_ai_requires_a_current_session_before_billing(self):
        self.configure()
        def due():
            now = datetime.now()
            self.api("task", {"text": "查询", "mode": "run", "repeat": "once",
                              "when": (now + timedelta(hours=1)).isoformat(timespec="minutes")})
            with self.store.db(True) as db:
                db.execute('UPDATE tasks SET "when"=? WHERE scope=? AND active=1',
                           (now.isoformat(timespec="minutes"), self.scope))
                return profile.claim(db, self.scope, now)

        epoch = self.store.config("binding")["epoch"]
        for token in (None, self.second + ":" + epoch + ":reply", self.first + ":expired:reply",
                      self.first + ":" + epoch + ": "):
            if token:
                with self.store.db(True) as db:
                    self.store.put(db, "reply", {"token": token})
            self.engine.fire(due())
            self.assertIn("未调用模型", self.api("state")["notice"])
            last = self.api("messages")["items"][-1]
            self.assertEqual(last["state"], "interrupted")
            self.assertIn("定时查询已跳过", last["text"])
            self.assertNotIn(epoch, last["text"])
        self.assertEqual(self.channel.sent, [])
        self.turn("/帮助")
        self.assertFalse(self.api("state")["notice"])
        with patch.object(self.channel, "state", return_value={"bound": True, "status": "connecting"}):
            self.engine.fire(due())
        self.model.assert_not_called()
        self.assertEqual(len(self.channel.sent), 1)
        self.turn("/帮助")
        self.engine.fire(due())
        self.model.assert_called_once()
        self.assertEqual(self.channel.sent[-1][1], "完成")
        self.assertFalse(self.api("state")["notice"])

    def test_reply_window_uses_message_time_and_never_catches_up(self):
        self.configure()
        def due(mode):
            now = datetime.now()
            self.api("task", {"text": "定时内容", "mode": mode, "repeat": "once",
                              "when": (now + timedelta(hours=1)).isoformat(timespec="minutes")})
            with self.store.db(True) as db:
                db.execute('UPDATE tasks SET "when"=? WHERE scope=? AND active=1',
                           (now.isoformat(timespec="minutes"), self.scope))
                return profile.claim(db, self.scope, now)

        prefix = self.scope + ":" + self.store.config("epoch") + ":"
        now = int(time.time()*1000)
        self.channel.receive(self.scope + ":old", "延迟消息", [], prefix + "old", now - 86400000)
        self.assertIsNone(self.engine.claim())
        self.assertEqual(self.api("messages")["items"][-1]["state"], "interrupted")
        self.channel.receive(self.scope + ":untimed", "/帮助", [], prefix + "untimed")
        self.engine.process(self.engine.claim())
        self.assertEqual(len(self.channel.sent), 1)
        self.assertFalse(self.store.config("reply"))
        for record in ({"token": prefix + "legacy"}, {"token": prefix + "old", "at": now/1000-86400}):
            with self.store.db(True) as db:
                self.store.put(db, "reply", record)
            self.engine.fire(due("run"))
            self.engine.fire(due("remind"))
        self.model.assert_not_called()
        self.assertEqual(len(self.channel.sent), 1)
        self.assertIn("24 小时", self.api("state")["notice"])
        self.channel.receive(self.scope + ":fresh", "/帮助", [], prefix + "current", str(now-1000))
        self.channel.receive(self.scope + ":older", "/帮助", [], prefix + "earlier", now-60000)
        self.assertEqual(self.store.config("reply"), {"token": prefix+"current", "at": (now-1000)/1000})
        self.assertFalse(self.api("state")["notice"])
        with self.store.db(True) as db:
            self.assertIsNone(profile.claim(db, self.scope, datetime.now()))
        self.engine.fire(due("remind"))
        self.assertEqual(self.channel.sent[-1][:2], (prefix+"current", "定时内容"))
        self.model.assert_not_called()

        def expires_before_send(**kw):
            with self.store.db(True) as db:
                self.store.put(db, "reply", {"token": prefix+"current", "at": now/1000-86400})
            return "过期结果", []

        self.model.side_effect = expires_before_send
        self.engine.fire(due("run"))
        self.model.assert_called_once()
        self.assertEqual(len(self.channel.sent), 2)
        self.assertEqual(self.api("messages")["items"][-1]["state"], "interrupted")

    def test_cancel_expire_and_zero_cost_reminders(self):
        self.configure()
        self.turn("/提醒")
        count = len(self.channel.sent)

        def claim(minutes_ago=0, mode="remind"):
            now = datetime.now()
            stamp = lambda dt: dt.isoformat(timespec="minutes")
            self.api("task", {"text": "休息一下", "when": stamp(now + timedelta(hours=1)),
                               "repeat": "once", "mode": mode})
            with self.store.db(True) as db:
                db.execute('UPDATE tasks SET "when"=? WHERE scope=? AND active=1',
                           (stamp(now - timedelta(minutes=minutes_ago)), self.first))
                return profile.claim(db, self.first, now)

        self.assertIsNone(claim(6))
        cancelled = claim(mode="run")
        self.api("cancel", {"id": cancelled["id"]})
        self.engine.fire(cancelled)
        self.assertEqual(len(self.channel.sent), count)
        self.engine.fire(claim())
        self.assertEqual(len(self.channel.sent), count + 1)
        self.assertEqual(self.channel.sent[-1][1], "休息一下")
        self.model.assert_not_called()
        self.engine.fire(claim(mode="run"))
        self.model.assert_called_once()
        self.assertEqual(self.channel.sent[-1][1], "完成")
        before = len(self.channel.sent)
        delayed = claim(mode="run")

        def cancel_before_answer(**kw):
            self.api("cancel", {"id": delayed["id"]})
            return "迟到的结果", []

        self.model.side_effect = cancel_before_answer
        self.engine.fire(delayed)
        self.assertEqual(len(self.channel.sent), before)

    def test_fixed_reminders_and_management_without_api(self):
        self.assertIn("09:00", self.turn("每天九点提醒我喝水"))
        self.assertIn("喝水", self.turn("查看我的提醒"))
        self.assertIn("暂停", self.turn("暂停提醒1"))
        self.assertIn("启用", self.turn("恢复定时任务 1"))
        self.assertIn("删除", self.turn("取消提醒1"))
        self.assertEqual(self.api("tasks")["items"],[])
        self.model.assert_not_called()
        self.configure()
        self.turn("每天九点提醒我喝水",[("memo.txt", b"doc")])
        self.assertIsNone(self.model.call_args.kwargs["controls"])
        self.turn(wechat.VOICE+"每天九点提醒我喝水")
        self.assertIsNone(self.model.call_args.kwargs["controls"])
        self.turn("每天九点给我发天气")
        self.assertIsNotNone(self.model.call_args.kwargs["controls"])
        self.assertEqual(self.model.call_count,3)
        self.assertEqual(self.api("tasks")["items"],[])

    def test_retry_and_cancellation_do_not_cross_accounts(self):
        self.incoming("第一条")
        first=self.engine.claim()
        self.channel.save({"scope":self.second,"owner":"test-"+self.second})
        self.scope=self.second
        self.incoming("第二条")
        second=self.engine.claim()
        with self.assertRaises(ValueError):
            self.engine.cancel(self.scope,second["id"],first["epoch"])
        with self.assertRaises(ValueError):
            self.engine.cancel(self.first,second["id"],second["epoch"])
        self.incoming("/重试 "+str(first["id"]))
        self.engine.process(self.engine.claim())
        self.assertIn("没有可以重试",self.channel.sent[-1][1])
        self.assertIsNone(self.engine.claim())
        self.assertEqual(self.store.jobs(self.first)["items"][0]["state"],"interrupted")
        self.assertIn("取消",self.engine.cancel(self.scope,second["id"],second["epoch"]))
        self.model.assert_not_called()

    def test_commands_need_direct_text(self):
        self.configure()
        self.model.side_effect = None
        self.model.return_value = ({"action": "memory", "text": "偏好中文"}, [])
        self.turn("请阅读资料", [("readme.txt", b"example")])
        self.assertEqual(self.api("memory")["items"], [])
        self.turn("记住我偏好中文")
        self.assertIn("偏好中文", self.turn("/记忆"))
        self.assertEqual(self.model.call_count, 2)
        self.api("role", {"name": "同学", "description": "多举例子"})
        rid = self.api("roles")["items"][1]["id"]
        self.model.return_value = ({"action": "switch", "id": rid}, [])
        self.turn("换成同学")
        self.assertTrue(self.api("roles")["items"][1]["active"])

    def test_wechat_transcripts_and_mixed_commands_are_not_authorization(self):
        self.configure()
        self.api("memory", {"text": "我的偏好"})
        self.model.side_effect = None
        self.model.return_value = ({"action": "list_memory"}, [])
        for message, files in [
            (wechat.VOICE + "/记忆", []),
            ("请看这个\n" + wechat.VOICE + "列出记忆", []),
            ("/记忆", [("a.txt", b"text")]),
        ]:
            self.assertIn("直接发文字", self.turn(message, files))
            self.assertIsNone(self.model.call_args.kwargs["controls"])
        self.model.return_value = ({"action": "memory", "text": "新偏好"}, [])
        self.assertIn("直接发文字", self.turn(wechat.VOICE + "记住新偏好"))
        self.assertEqual(self.turn("/记忆"), "我的偏好")

    def test_queued_followup_can_see_newly_completed_reply_only(self):
        self.configure()
        self.incoming("画图")
        first = self.engine.claim()
        self.incoming("放大上图")
        self.incoming("另一张图", [("later.png", b"later")])
        self.model.side_effect = None
        self.model.return_value = ("第一张已完成", [("first.png", b"first")])
        self.engine.process(first)
        self.engine.process(self.engine.claim())
        call = self.model.call_args.kwargs
        self.assertEqual(call["history"], [{"role": "user", "content": "画图"},
                                            {"role": "assistant", "content": "第一张已完成"}])
        self.assertEqual([row["name"] for row in call["previous"]], ["first.png"])
        self.assertEqual(call["previous"][0]["load"](), b"first")

    def test_unconfirmed_reply_is_not_in_followup_history(self):
        self.configure()
        self.incoming("生成")
        self.incoming("上条呢")
        self.channel.fail = True
        self.engine.process(self.engine.claim())
        self.channel.fail = False
        self.engine.process(self.engine.claim())
        self.assertEqual(self.model.call_args.kwargs["history"], [{"role": "user", "content": "生成"}])

    def test_rebinding_keeps_owner_data_but_invalidates_old_session(self):
        self.configure()
        self.api("memory", {"text": "保留的偏好"})
        old = self.api("state")["epoch"]
        self.incoming("尚未生成", seq=66)
        self.api("logout", {})
        self.assertNotEqual(self.api("state")["epoch"], old)
        self.channel.save({"scope": "c" * 32, "owner": "test-" + self.first})
        self.assertEqual(self.store.scope(), self.first)
        self.assertNotEqual(self.api("state")["epoch"], old)
        self.assertEqual(self.api("memory")["items"][0]["text"], "保留的偏好")
        self.assertIsNone(self.engine.claim())
        for epoch in ("", old):
            self.assertNotEqual(self.http("/api/memory", epoch=epoch)[0], 200)
            self.assertNotEqual(self.http("/api/memory", {"text": "失效请求"}, epoch=epoch)[0], 200)
        self.assertEqual(len(self.api("memory")["items"]), 1)
        self.channel.receive(self.first + ":late", "迟到的消息", [],
                             self.first + ":" + old + ":local-session")
        self.assertIsNone(self.engine.claim())
        self.assertEqual(self.turn("新的会话"), "完成")

    def test_late_model_result_after_rebind(self):
        self.configure()
        self.incoming("分析资料")
        item = self.engine.claim()
        def rebind(**kw):
            self.channel.save({"scope": self.second, "owner": "test-" + self.second})
            return "回答", []
        self.model.side_effect = rebind
        self.engine.process(item)
        self.assertTrue(self.channel.ended.wait(3))
        self.assertEqual(self.channel.sent, [])
        self.assertEqual(self.api("messages")["items"], [])

    def test_budget_only_blocks_paid_work(self):
        self.configure()
        self.turn("你好")
        self.assertEqual(self.store.month_tokens(self.scope),11)
        with self.store.db(True) as db:
            self.store.put(db,"budget",{"limit":11})
        with self.assertRaisesRegex(ai.Problem,"上限"):
            self.model.call_args.kwargs["usage"].check_budget()
        self.assertIn("上限", self.turn("新问题"))
        self.assertIn("/补领", self.turn("/帮助"))
        self.assertIn("目前没有记录", self.turn("/提醒"))
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(self.store.month_tokens(self.second),0)

    def test_restart_retries_generation_only_after_explicit_command(self):
        self.configure()
        self.incoming("生成资料")
        interrupted=self.engine.claim()
        reopened=Engine(Store(self.path),channel=LocalChannel)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.claim())
        self.incoming("/重试 "+str(interrupted["id"]))
        reopened.process(reopened.claim())
        self.model.assert_not_called()
        reopened.process(reopened.claim())
        self.model.assert_called_once()
        self.assertEqual(self.model.call_args.kwargs["text"],"生成资料")
        self.assertIsNone(reopened.claim())

    def test_retry_preserves_quoted_content_and_command_boundary(self):
        self.configure()
        ctx=self.scope+":"+self.store.config("epoch")+":session"
        self.channel.receive(self.scope+":message_id:104","被引用的文字",[],ctx)
        self.engine.process(self.engine.claim())
        self.channel.receive(self.scope+":message_id:105","/取消",[],ctx,None,["104"])
        self.engine.claim()
        reopened=Engine(Store(self.path),channel=LocalChannel)
        self.addCleanup(reopened.close)
        self.incoming("/重试")
        reopened.process(reopened.claim())
        reopened.process(reopened.claim())
        self.assertEqual(self.model.call_count,2)
        self.assertIn("被引用的文字",self.model.call_args.kwargs["text"])
        self.assertIsNone(self.model.call_args.kwargs["controls"])

    def test_partial_delivery_recovered_only_by_owner_request(self):
        self.configure()
        self.model.side_effect = None
        self.model.return_value = ("说明",[("a.txt",b"first"),("b.txt",b"second")])
        send = self.channel.send
        def partial(ctx,text,files):
            if files and files[0][0] == "b.txt":
                raise TimeoutError
            send(ctx,text,files)
            return len(self.channel.sent)
        with patch.object(self.channel,"send",side_effect=partial):
            self.incoming("生成两份文件")
            self.engine.process(self.engine.claim())
        result = self.store.jobs(self.scope)["items"][0]
        self.assertTrue(result["claimable"])
        self.assertEqual(len(self.channel.sent),2)
        self.assertFalse(self.engine.claim())
        with self.assertRaises(ValueError):
            self.engine.claim_result(self.second,result["id"],self.store.config("epoch"))
        self.incoming("/补领")
        self.engine.process(self.engine.claim())
        self.assertEqual([msg[2] for msg in self.channel.sent],[[],[("a.txt",b"first")],[("b.txt",b"second")]])
        with self.assertRaises(ValueError):
            self.engine.claim_result(self.scope,result["id"],self.store.config("epoch"))
        self.assertEqual(self.model.call_count,1)

    def test_quote_server_id_and_memory_do_not_cross_roles(self):
        self.configure()
        self.api("role",{"name":"搭子","description":"健谈","memory":"只喜欢绿茶","nickname":"同学"})
        role=self.api("roles")["items"][1]
        self.api("memory",{"text":"不喜欢西瓜","role_id":role["id"]})
        self.turn("你好")
        self.assertEqual(self.model.call_args.kwargs["memory"],"")
        self.api("switch",{"id":role["id"]})
        epoch=self.store.config("epoch")
        ctx=self.scope+":"+epoch+":session"
        self.channel.receive(self.scope+":message_id:111","原文",[("abc.txt",b"sample")],ctx)
        self.engine.process(self.engine.claim())
        self.assertIn("不喜欢西瓜",self.model.call_args.kwargs["memory"])
        self.assertIn("只喜欢绿茶",self.model.call_args.kwargs["persona"])
        self.channel.receive(self.scope+":message_id:222","解释",[],ctx,None,["111"])
        self.engine.process(self.engine.claim())
        call=self.model.call_args.kwargs
        self.assertIn("原文",call["text"])
        self.assertEqual(call["files"],[("abc.txt",b"sample")])
        self.assertIsNone(call["controls"])
        self.api("switch",{"id":0})
        self.channel.receive(self.scope+":message_id:333","解释",[],ctx,None,["111"])
        self.engine.process(self.engine.claim())
        self.assertIn("不可用",self.channel.sent[-1][1])

    def test_tool_work_does_not_block_followup_and_can_be_cancelled(self):
        self.configure()
        ready,release,answered,ended=(threading.Event() for _ in range(4))
        def work(**kw):
            if kw["text"]=="长任务":
                self.assertTrue(kw["before_tool"]("compute"))
                ready.set()
                release.wait(6)
                if kw["cancelled"]():
                    ended.set()
                return "不应回传",[]
            answered.set()
            return "简答",[]
        self.model.side_effect=work
        worker=threading.Thread(target=self.engine.chat_loop,daemon=True)
        worker.start()
        try:
            self.incoming("长任务")
            self.assertTrue(ready.wait(3))
            job=self.store.jobs(self.scope)["items"][0]
            self.assertTrue(job["cancellable"])
            self.incoming("短问题")
            self.assertTrue(answered.wait(3))
            self.engine.cancel(self.scope,job["id"],self.store.config("epoch"))
            release.set()
            self.assertTrue(ended.wait(3))
            deadline=time.monotonic()+2
            while time.monotonic()<deadline and not self.channel.sent:
                time.sleep(0.02)
            self.assertEqual([r[1] for r in self.channel.sent],["简答"])
        finally:
            release.set()
            self.engine.close()
            worker.join(3)


if __name__ == "__main__":
    unittest.main()

