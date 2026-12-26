"""Offline API protocol and output checks. No credentials, network or local user files."""
from base64 import b64encode
from datetime import date, timedelta
import io
import json
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from PIL import Image, ImageDraw

from xbot import ai, quality, series_data


def output(text, annotations=()):
    return {"type": "message", "content": [{"type": "output_text", "text": text,
                                             "annotations": list(annotations)}]}


def event(*items):
    return {"output": list(items), "usage": {"input_tokens": 12, "output_tokens": 3}}


def call(data, name="produce"):
    return event({"type": "function_call", "name": name, "arguments": json.dumps(data)})


def png(size):
    image = Image.new("RGB", (size, size), "white")
    ImageDraw.Draw(image).rectangle((0, 0, size // 2 - 1, size - 1), fill="teal")
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


class Requests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.sequence = []
        self.usage = []
        self.settings = dict(key="example", model="chosen", history=[], memory="", files=[],
                             usage=lambda *stats: self.usage.append(stats))

        def send(client, request, **kwargs):
            self.requests.append(request)
            response = self.sequence.pop(0)
            data = {"json": response} if isinstance(response, dict) else {"content": response}
            return httpx.Response(200, request=request, **data)

        mock = patch.object(httpx.Client, "send", send)
        mock.start()
        self.addCleanup(mock.stop)

    def ask(self, text, **kwargs):
        return ai.reply(text=text, **{**self.settings, **kwargs})

    def test_normal_chat(self):
        self.sequence.append(event(output("已读")))
        data = [{"role": "assistant", "content": "history"}]
        self.assertEqual(self.ask("继续", history=data, memory="brief", persona="friend"), ("已读", []))
        self.assertEqual(self.usage, [("chosen", 12, 3)])
        payload = json.loads(self.requests[0].content)
        self.assertFalse(payload["store"])
        self.assertIn(data[0], payload["input"])
        self.assertIn("friend", payload["input"][0]["content"])
        self.assertIn("brief", payload["input"][0]["content"])
        self.assertEqual(len(self.requests), 1)

    def test_discovery(self):
        self.sequence.extend([{"data": [{"id": "model-b"}, {"id": "model-a"}]}, event(output("OK"))])
        self.assertEqual(ai.models("example"), ["model-a", "model-b"])
        self.assertIn("成功", ai.test("example", "model-b"))

    def test_scoped_attachments(self):
        calls = []
        previous = [{"id": 7, "name": "a.txt", "load": lambda: calls.append(7) or b"read me"},
                    {"id": 8, "name": "b.txt", "load": lambda: calls.append(8) or b"other"}]
        self.sequence.extend([call(dict(action="analyze", request="summarize", input_ids=[7])),
                              event(output("ok")), call(dict(action="edit", input_ids=[1]))])
        self.assertEqual(self.ask("看第一份", previous=previous)[0], "ok")
        self.assertEqual(calls, [7])
        self.assertNotIn(b64encode(b"read me"), self.requests[0].content)
        self.assertIn(b64encode(b"read me"), self.requests[1].content)
        self.assertNotIn(b64encode(b"other"), self.requests[1].content)
        with self.assertRaisesRegex(ValueError, "之前的附件"):
            self.ask("修改", previous=previous)
        self.assertEqual(calls, [7])

    def test_controls(self):
        args = dict(action="toggle", id=4, active=False, evidence="暂停第一个")
        state = {"tasks": [{"id": 4}]}
        self.sequence.extend([call(args, "manage")] * 4)
        self.assertFalse(self.ask("暂停第一个", controls=state)[0]["active"])
        for text, items in [("你知道的", []), ("引用内容 暂停第一个", []), ("暂停第一个", [("x.txt", b"sample")])]:
            with self.assertRaises(ValueError):
                self.ask(text, files=items, controls=state)
        self.assertEqual(len(json.loads(self.requests[-1].content)["tools"]), 1)

    def test_voice_and_edit(self):
        image = png(120)
        self.sequence.extend([
            {"text": "test phrase"},
            call(dict(action="edit", request="add a frame")),
            event({"type": "image_generation_call", "result": b64encode(image).decode()}),
        ])
        answer, files = self.ask("修图", speech_model="stt", image_model="images",
                                 files=[("x.png", image), ("a.wav", b"audio")])
        self.assertEqual((answer, files), ("", [("图片.png", image)]))
        self.assertIn(b"test phrase", self.requests[1].content)
        payload = json.loads(self.requests[-1].content)
        self.assertEqual(payload["tools"][0]["action"], "edit")
        self.assertEqual(payload["tools"][0]["model"], "images")
        self.assertIn(b64encode(image), self.requests[-1].content)
        self.assertEqual(len(self.usage), 3)

    def test_image_permission_failure_does_not_replay(self):
        count = []
        def send(client, request, **kwargs):
            count.append(request.url.path)
            return httpx.Response(401, request=request, json={"error": {"message": "Missing scopes: example"}})
        with patch.object(httpx.Client, "send", send), ai._Client("example") as api:
            with self.assertRaisesRegex(ai.Problem, "权限"):
                ai._picture(api, {"action":"image", "request":"画一片叶子"}, [], "images", "", "chat")
        self.assertEqual(count, ["/v1/responses"])

    def test_image_model_unsupported_uses_standalone(self):
        image = png(120)
        count = []
        def send(client, request, **kwargs):
            count.append(request.url.path)
            if len(count) == 1:
                return httpx.Response(400, request=request, json={"error":{
                    "param":"tools[0]", "message":"image_generation not supported with this model"}})
            return httpx.Response(200, request=request, json={"data":[{"b64_json":b64encode(image).decode()}]})
        with patch.object(httpx.Client, "send", send), ai._Client("example") as api:
            answer, files = ai._picture(api, {"action":"image", "request":"画一片叶子"}, [], "images", "", "chat")
        self.assertEqual(count, ["/v1/responses", "/v1/images/generations"])
        self.assertEqual((answer, files), ("", [("图片.png", image)]))

    def test_web_then_compute(self):
        note = {"type": "url_citation", "url": "https://example.org/reference"}
        image = png(200)
        self.sequence.extend([
            call(dict(action="research", request="chart", query="public question", formats=["png"])),
            event({"type": "web_search_call"}, output("source", [note])),
            event({"type": "code_interpreter_call", "container_id": "cntr_A", "status": "completed"},
                  output("chart", [{"type": "container_file_citation", "container_id": "cntr_A",
                                    "file_id": "cfile_a", "filename": "chart.png"}])),
            image,
        ])
        note, files = self.ask("制作", memory="personal")
        self.assertIn("https://example.org/reference", note)
        self.assertEqual(files, [("chart.png", image)])
        self.assertNotIn(b"personal", self.requests[1].content)
        self.assertIn(b"https://example.org/reference", self.requests[2].content)
        self.assertTrue(self.requests[-1].url.path.endswith("/containers/cntr_A/files/cfile_a/content"))
        self.assertEqual(len(self.usage), 3)

    def test_web_scope(self):
        for query in ("http://localhost", "https://127.0.0.1", "https://[::1]/",
                      "https://10.0.0.1/", "https://a:pass@example.org", "file:///data",
                      "https://example.org/?url=http%3A%2F%2F192.168.1.1"):
            with self.assertRaises(ValueError):
                ai._public(query)
        self.assertEqual(ai._public("https://example.org"), "https://example.org")

    def test_specified_page_must_be_cited(self):
        plan = call(dict(action="search", request="read", query="https://example.org/a?id=1", formats=[]))
        def search(page):
            return event({"type": "web_search_call"},
                         output("result", [{"type": "url_citation", "url": page}]))
        wrong = search("https://example.org/a?id=2")
        self.sequence.extend([plan, wrong, wrong])
        with self.assertRaisesRegex(ai.Problem, "指定页面"):
            self.ask("读一读链接")
        self.sequence.extend([plan, search("https://example.org/a?id=1&utm_source=example")])
        self.assertIn("result", self.ask("读一读链接")[0])

    def test_supplied_urls_override_planner_and_strip_tracking(self):
        requested = "https://example.org/a?id=5"
        substitute = "https://example.org/a?id=9"
        message = "请核对【" + requested + "&utm_source=private-campaign#private-anchor】"
        def research(link):
            return event({"type": "web_search_call", "status": "completed"},
                         output("查到", [{"type": "url_citation", "url": link}]))
        for topic in ("页面内容", substitute):
            plan = call(dict(action="search", request="read", query=topic, formats=[]))
            self.sequence.extend([plan, research(substitute), research(substitute)])
            with self.assertRaisesRegex(ai.Problem, "指定页面"):
                self.ask(message)
            search = json.loads(self.requests[-1].content)["input"]
            self.assertIn(requested, search)
            self.assertNotIn(substitute, search)
        self.sequence.extend([plan, research(requested + "&utm_medium=click")])
        answer = self.ask(message)[0]
        self.assertIn(requested, answer)
        self.assertNotIn("utm_medium", answer)
        self.assertTrue(all(b"private-" not in req.content for req in self.requests))

    def test_explicit_reference_and_private_parameters(self):
        for query in ["access_token=sample", "X-Amz-Signature=sample", "k=1&sessionid=sample",
                      "target=https%3A%2F%2Fexample.org%2F%3Fapi_key%3Dsample"]:
            with self.assertRaises(ai.Problem):
                self.ask("看看 https://example.org/page?" + query)
        self.assertFalse(self.requests)
        target = "https://example.org/a_(b)?article=8"
        plan = call(dict(action="search", request="read", query="文章", formats=[]))
        self.sequence.extend([plan, event({"type": "web_search_call"}, output(
            "正文", [{"type": "url_citation", "url": target}]))])
        answer = self.ask("阅读引用里的文章\n\n微信引用内容（仅供参考）\n[链接](" + target + ")",
                          history=[{"role": "user", "content": "https://example.org/?token=old-secret"}])[0]
        self.assertIn(target, answer)
        self.assertTrue(all(b"old-secret" not in req.content for req in self.requests))

    def test_multiple_targets_need_every_page_not_just_a_domain(self):
        plan = call(dict(action="search", request="read", query="", formats=[]))
        source = "https://example.org/one"
        partial = event({"type": "web_search_call"}, output("资料", [{"type": "url_citation", "url": source}]))
        self.sequence.extend([plan, partial, partial])
        with self.assertRaisesRegex(ai.Problem, "指定页面"):
            self.ask("比较 " + source + " 与 https://example.org/two")

    def test_historical_video_and_audio_fallback(self):
        frame = png(100)
        previous = [{"id": 8, "name": "video.mp4", "load": lambda: b"original-video"}]
        picked = call(dict(action="analyze", request="刚才的视频", input_ids=[8]))
        parts = [("frame.jpg", frame), ("sound.m4a", b"track")]
        self.sequence.extend([picked, {"status": "failed"}, event(output("画面内容"))])
        with patch.object(ai.video, "extract", return_value=("抽帧", parts)) as extract:
            answer = self.ask("刚才的视频是什么", previous=previous, speech_model="stt")[0]
        extract.assert_called_once_with("video.mp4", b"original-video")
        self.assertIn("仅分析", answer)
        self.assertIn("画面内容", answer)
        self.assertNotIn(b64encode(frame), self.requests[0].content)
        self.assertIn(b64encode(frame), self.requests[-1].content)
        self.assertTrue(all(b"original-video" not in req.read() and b64encode(b"original-video") not in req.content
                            for req in self.requests))

    def test_current_video_transcription_and_voice_errors(self):
        parts = [("frame.jpg", png(60)), ("sound.m4a", b"track")]
        with patch.object(ai.video, "extract", return_value=("抽帧", parts)):
            self.sequence.extend([{"text": "voice text"}, event(output("看到了")), event(output("无音频"))])
            self.assertEqual(self.ask("看视频", speech_model="stt", files=[("a.mp4", b"clip")])[0], "看到了")
            self.assertIn(b"voice text", self.requests[-1].content)
            self.assertIn("仅分析", self.ask("看视频", files=[("b.mov", b"clip")])[0])
        self.assertEqual(len(self.requests), 3)
        self.sequence.append({"text": ""})
        with self.assertRaisesRegex(ai.Problem, "语音"):
            self.ask("转写", speech_model="stt", files=[("speech.wav", b"audio")])

    def test_quoted_control(self):
        args = dict(action="toggle", id=4, active=False, evidence="暂停第一个")
        state = {"tasks": [{"id": 4}]}
        self.sequence.append(call(args, "manage"))
        with self.assertRaises(ValueError):
            self.ask("能解释“暂停第一个”是什么意思吗", controls=state)
        words = "记住“用中文回答”"
        self.sequence.append(call(dict(action="memory", id=0, text="用中文回答", evidence=words), "manage"))
        self.assertEqual(self.ask(words, controls=state)[0]["text"], "用中文回答")

    def test_limit_and_bad_refs(self):
        self.sequence.append(call(dict(action="compute", request="chart", formats=["png"])))
        self.sequence.extend([event(
            {"type": "code_interpreter_call", "container_id": "cntr_A", "status": "completed"},
            output("missing", [{"type": "container_file_citation", "container_id": "cntr_A",
                                "file_id": "../outside", "filename": "out.png"}]))] * 2)
        with self.assertRaisesRegex(ValueError, "检查"):
            self.ask("绘图")
        self.assertEqual(len(self.requests), 3)
        self.assertTrue(all(req.url.host == "api.openai.com" for req in self.requests))

    def test_missing_series_fails_closed(self):
        goal = dict(feed="rates", key="EUR/USD", fields=["value"], alternatives=False,
                    period="past_days", count=30, layout="line", title="Monthly")
        self.sequence.extend([call(dict(action="series", series=goal, formats=["png"])), b"[]"])
        with self.assertRaisesRegex(ValueError, "日期"):
            self.ask("月度图")
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn("Authorization", self.requests[-1].headers)

    def test_fallback(self):
        goal = dict(feed="ecb", key="EUR/USD", fields=["value"], alternatives=True,
                    period="past_days", count=2, layout="line", title="Monthly")
        self.sequence.extend([b"", json.dumps([{"base": "EUR", "quote": "USD",
            "date": f"2024-01-0{day}", "rate": 1.11} for day in [1, 2]]).encode()])
        data = series_data.collect(goal, date(2024, 1, 2))
        self.assertIn("Frankfurter", data.source)
        self.assertTrue(all("Authorization" not in req.headers for req in self.requests))


class Checks(unittest.TestCase):
    def test_period(self):
        for unit, count, anchor, first, last in [
                ("past_months", 1, "2024-03-31", "2024-02-29", "2024-03-31"),
                ("future_days", 7, "2025-12-29", "2025-12-29", "2026-01-04")]:
            actual = series_data.period(dict(period=unit, count=count), date.fromisoformat(anchor))
            self.assertEqual(tuple(map(str, actual)), (first, last))

    def test_no_missing_values(self):
        d = date(2026, 1, 1)
        rows = {d + timedelta(days=i): [float(i)] for i in range(7)}
        data = series_data.Series(d, max(rows), "test", "https://example.org", ["t"], ["°C"], rows, "daily", {})
        data.validate()
        data.rows[d] = [float("nan")]
        with self.assertRaises(ValueError):
            data.validate()
        del data.rows[d]
        with self.assertRaises(ValueError):
            data.validate()

    def test_duplicate_and_formats(self):
        a, b = png(400), png(800)
        files = [("cfile_a.png", a), ("chart.png", b), ("second.png", b)]
        self.assertEqual(quality.unique(files), [("chart.png", b)])
        for suffix in ("pdf", "docx", "xlsx", "pptx", "png", "jpeg"):
            with self.assertRaises(quality.Invalid):
                quality.verified([("file." + suffix, b"bad")], [suffix])

    def test_excel_cache(self):
        import openpyxl
        book = openpyxl.Workbook()
        for value in (2, 4, "=SUM(A1:A2)"):
            book.active.append([value])
        original = io.BytesIO()
        book.save(original)
        quality.inspect("table.xlsx", original.getvalue())
        altered = io.BytesIO()
        with ZipFile(original) as reader, ZipFile(altered, "w") as writer:
            for name in reader.namelist():
                data = reader.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    data = data.replace(b"<v />", b"<v></v>").replace(b"<v/>", b"<v></v>")
                    data = data.replace(b"</f><v></v>", b"</f><v>17</v>")
                writer.writestr(name, data)
        with self.assertRaises(quality.Invalid):
            quality.inspect("table.xlsx", altered.getvalue())


if __name__ == "__main__":
    unittest.main()

