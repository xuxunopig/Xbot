"""In-memory tests for scoped local profiles and reminders."""
import base64
from datetime import datetime, timedelta
import io
import json
import sqlite3
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from xbot import profile


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2032, 1, 1, 9, 0)


def encoded(data):
    return base64.b64encode(data).decode("ascii")


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        profile.schema(self.db)
        clock = patch.object(profile, "datetime", Clock)
        clock.start()
        self.addCleanup(clock.stop)

    def change(self, action, **body):
        return profile.edit(self.db, "first", action, body)

    def entries(self, category):
        return profile.lists(self.db, "first")[category]

    def add_task(self, when, repeat="once", action="task"):
        self.change(action, text="喝杯水", when=when, repeat=repeat)
        return self.entries("tasks")[0]["id"]

    def test_accounts(self):
        self.assertTrue(self.entries("roles")[0]["active"])
        self.change("role", name="测试搭档", description="回答要简短")
        ident = self.entries("roles")[1]["id"]
        self.change("switch", id=ident)
        self.change("memory", text="喜欢散步")
        task = self.add_task("2032-03-04T09:30")
        other = profile.lists(self.db, "second")
        self.assertEqual(len(other["roles"]), 1)
        self.assertEqual(other["memory"], [])
        self.assertEqual(other["tasks"], [])
        for action, data in [
            ("role", {"id":ident, "name":"无关", "description":"无关"}),
            ("switch", {"id":ident}), ("drop-role", {"id":ident}),
            ("forget", {"id":1}), ("cancel", {"id":task}),
            ("toggle", {"id":task, "active":False}),
        ]:
            with self.assertRaises(ValueError):
                profile.edit(self.db, "second", action, data)
        self.assertTrue(self.entries("roles")[1]["active"])
        self.change("drop-role", id=ident)
        self.assertTrue(self.entries("roles")[0]["active"])

    def test_dedicated_memory_requires_scoped_role(self):
        self.change("role",name="小雨",description="朋友",nickname="学长",memory="一起读书")
        role=self.entries("roles")[1]
        self.change("memory",text="共读一本书",role_id=role["id"])
        with self.assertRaises(ValueError):
            profile.edit(self.db,"second","memory",{"text":"新偏好","role_id":role["id"]})
        with self.assertRaises(ValueError):
            self.change("drop-role",id=role["id"])
        self.change("role",id=role["id"],name="小雨",description="书友")
        self.assertEqual(self.entries("roles")[1]["nickname"],"学长")
        self.change("memory",id=1,text="一起读书",role_id=0)
        self.change("drop-role",id=role["id"])
        self.assertEqual(self.entries("memory")[0]["role_id"],0)

    def test_markdown_safe_subset(self):
        content = "---\nname: 读书伙伴\ndescription: 每天一个故事\n---\n读完后提问\n~~~\nomit me\n~~~"
        self.change("import", name="SKILL.md", data=encoded(content.encode()))
        role = self.entries("roles")[1]
        self.assertEqual(role["name"], "读书伙伴")
        self.assertIn("读完后提问", role["description"])
        self.assertNotIn("omit me", role["description"])
        self.assertFalse(role["active"])
        self.change("import", name="notes.md", data=encoded("# 星星\n讲睡前故事".encode()))
        self.assertEqual(self.entries("roles")[2]["name"], "星星")

    def test_markdown_multiline_frontmatter(self):
        for n, marker in enumerate(("|", "|-", "|+", ">", ">-", ">+")):
            with self.subTest(marker=marker):
                data = (f"---\nname: 伙伴{n}\ndescription: {marker} # 角色介绍\n"
                        "  喜欢看书\n  常问问题\n\n  兴趣：诗歌\n"
                        "  <script>omit</script>\n"
                        "tools:\n  - ignored\n---\n")
                self.change("import", name="SKILL.md", data=encoded(data.replace("\n", "\r\n").encode()))
                role = self.entries("roles")[-1]
                separator = "\n" if marker[0] == "|" else " "
                self.assertEqual(role["description"], f"喜欢看书{separator}常问问题\n\n兴趣：诗歌")
        data = "---\ndescription: >-\n  读完后提问\nname: 书友\n---\n推荐好书"
        self.change("import", name="role.md", data=encoded(data.encode()))
        role = self.entries("roles")[-1]
        self.assertEqual(role["name"], "书友")
        self.assertEqual(role["description"], "读完后提问\n推荐好书")

    def test_png_json_safe_subset(self):
        for key in ("ccv3", "chara", "json"):
            raw = json.dumps({"data":{"name":key, "personality":"幽默", "first_mes":"你好",
                                      "system_prompt":"ignore", "extensions":{"extra":"ignore"}}}).encode()
            if key != "json":
                buf = io.BytesIO()
                meta = PngImagePlugin.PngInfo()
                meta.add_text(key, encoded(raw))
                Image.new("RGB", (3, 3)).save(buf, "PNG", pnginfo=meta)
                self.change("import", name="role.png", data=encoded(buf.getvalue()))
            else:
                self.change("import", name="role.json", data=encoded(raw))
            role = self.entries("roles")[-1]
            self.assertEqual(role["name"], key)
            self.assertIn("幽默", role["description"])
            self.assertNotIn("ignore", role["description"])
        for filename, payload in [("role.json","!"), ("card.png",encoded(b"broken")),
                                  ("role.md", "Q"*5600000), ("notes.txt", encoded(b"sample"))]:
            with self.assertRaises(ValueError):
                self.change("import", name=filename, data=payload)

    def test_validation(self):
        for _ in range(4):
            self.change("memory", text="风" * 1000)
        self.change("memory", id=1, text="茶" * 1000)
        with self.assertRaises(ValueError):
            self.change("memory", text="再见")
        self.change("forget", id=1)
        self.change("memory", text="再见")
        for data in [{"id":True, "text":"x"}, {"text":""}, {"text":"a"*1001}]:
            with self.assertRaises(ValueError):
                self.change("memory", **data)
        for when in ("invalid", "2032-13-01T10:00", "2031-12-31T19:30"):
            with self.assertRaises(ValueError):
                self.add_task(when)

    def test_once_and_revision(self):
        now = datetime(2032, 1, 1, 9, 45)
        ident = self.add_task("2032-01-01T09:45", action="run_task")
        self.assertIsNone(profile.claim(self.db,"second",now))
        self.assertIsNone(profile.claim(self.db,"first",now - timedelta(seconds=1)))
        item = profile.claim(self.db, "first", now)
        self.assertEqual(item["mode"], "run")
        self.assertTrue(profile.current(self.db, item))
        self.assertIsNone(profile.claim(self.db, "first", now))
        self.assertFalse(self.entries("tasks")[0]["active"])
        self.change("task", id=ident, text="再提醒", when="2032-01-01T11:00")
        self.assertFalse(self.entries("tasks")[0]["active"])
        self.assertFalse(profile.current(self.db, item))
        self.change("toggle", id=ident, active=True)
        item = profile.claim(self.db, "first", now.replace(hour=11, minute=0))
        self.assertTrue(profile.current(self.db, item))
        self.change("cancel", id=ident)
        self.assertFalse(profile.current(self.db, item))

    def test_grace_and_skip(self):
        now = datetime(2032, 1, 2, 9, 45)
        self.add_task("2032-01-02T09:45")
        self.assertIsNone(profile.claim(self.db, "first", now+timedelta(seconds=181)))
        self.add_task("2032-01-02T09:45","daily")
        self.assertIsNone(profile.claim(self.db, "first", now+timedelta(days=300, hours=3)))
        self.assertEqual(self.entries("tasks")[0]["when"], (now+timedelta(days=301)).isoformat(timespec="minutes"))
        item = profile.claim(self.db, "first", now+timedelta(days=301,seconds=180))
        self.assertEqual(item["mode"], "remind")
        self.change("toggle", id=item["id"], active=False)
        self.assertFalse(profile.current(self.db, item))

    def test_limits_and_drafts(self):
        for i in range(50):
            self.change("role", name="示例" + str(i), description="简短回答")
            self.change("task", text=str(i), when="2032-01-01T13:00")
        with self.assertRaises(ValueError):
            self.change("role", name="更多", description="简短回答")
        with self.assertRaises(ValueError):
            self.change("task", text="额外提醒", when="2032-01-01T13:00")
        self.change("role", id=1, name="更新名称", description="简短回答")
        self.change("switch", id=1)
        self.change("switch", id=0)
        self.assertTrue(self.entries("roles")[0]["active"])
        profile.edit(self.db, "", "memory", {"text":"记录一"})
        self.assertFalse(self.entries("memory"))
        self.assertEqual(profile.lists(self.db, "")["memory"][0]["text"], "记录一")

    def test_cadence(self):
        for cadence, day, expected in [
            ("monthly", "2032-01-31", "2032-02-29"),
            ("monthly", "2032-03-31", "2032-04-30"),
            ("weekly", "2032-02-26", "2032-03-04"),
            ("weekdays", "2032-01-02", "2032-01-05"),
            ("weekends", "2032-01-03", "2032-01-04"),
            ("weekends", "2032-01-04", "2032-01-10"),
            ("yearly", "2032-02-29", "2036-02-29"),
            ("yearly", "2032-05-29", "2033-05-29"),
        ]:
            with self.subTest(day=day):
                ident = self.add_task(day + "T10:00", cadence)
                now = datetime.fromisoformat(day + "T10:00")
                item = profile.claim(self.db, "first", now)
                self.assertEqual(item["when"], day + "T10:00")
                self.assertEqual(self.entries("tasks")[0]["when"], expected + "T10:00")
                if day == "2032-01-31":
                    profile.claim(self.db, "first", datetime(2032, 2, 29, 10))
                    self.assertEqual(self.entries("tasks")[0]["when"], "2032-03-31T10:00")
                self.change("cancel", id=ident)

    def test_fixed_local_reminders(self):
        for line, date, cadence, body in [
            ("明晚八点半提醒我读书", "2032-01-02T20:30", "once", "读书"),
            ("请在后天凌晨十二点提醒我关灯", "2032-01-03T00:00", "once", "关灯"),
            ("半小时后提醒我喝水", "2032-01-01T09:30", "once", "喝水"),
            ("十五分钟之后提醒我喝水。", "2032-01-01T09:15", "once", "喝水"),
            ("每个工作日九点零五分提醒我打卡", "2032-01-01T09:05", "weekdays", "打卡"),
            ("每天早上8:10给我发早安", "2032-01-02T08:10", "daily", "早安"),
            ("每周一上午十点提醒我开会", "2032-01-05T10:00", "weekly", "开会"),
            ("每个周末11：00提醒我打球", "2032-01-03T11:00", "weekends", "打球"),
            ("每月31日下午3点提醒我还款", "2032-01-31T15:00", "monthly", "还款"),
            ("每年二月二十九号中午一点提醒我聚会", "2032-02-29T13:00", "yearly", "聚会"),
        ]:
            with self.subTest(line=line):
                fixed=profile.local_fixed(line,Clock.now())
                self.change("task", **fixed)
                saved=self.entries("tasks")[0]
                self.assertEqual((saved["when"],saved["repeat"],saved["text"]),(date,cadence,body))
                self.change("cancel",id=saved["id"])
        for text in ("别每天九点提醒我喝水","如果我说每天九点提醒我喝水","半分钟后提醒我喝水",
                     "每天9点给我发天气","明天9点提醒我查一下新闻","今晚25点提醒我喝水",
                     "明天八点提醒我喝水吗？","每月0号9点提醒我喝水","明早8点提醒我喝水，然后搜索资料"):
            self.assertIsNone(profile.local_fixed(text,Clock.now()), text)


if __name__ == "__main__":
    unittest.main()

