"""Synthetic account transitions in fresh Windows databases. No network I/O."""
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from xbot.engine import Engine
from xbot.ilink import API
from xbot.store import BindingChanged, Store


def confirmed(owner, scope):
    return dict(base=API, owner=owner, bot="test-bot", scope=scope * 32,
                token="synthetic-token", cursor="")


@unittest.skipUnless(sys.platform == "win32", "Requires Windows user storage")
class RebindTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "test.db")
        self.engine = Engine(self.store)
        self.addCleanup(self.engine.close)

    def edit(self, action, **data):
        scope, epoch = self.store.identity()
        self.store.edit(scope, action, data, epoch=epoch)

    def incoming(self, session, mid):
        context = session["scope"] + ":" + session["epoch"] + ":reply"
        self.engine.receive(session["scope"] + ":" + mid, "/帮助", [("sample.txt", b"sample")], context)

    def test_owner_restoration_and_expiry_across_restart(self):
        self.edit("role", name="搭子", description="幽默")
        self.edit("memory", text="喜欢短句")
        self.edit("task", text="休息", when=(datetime.now() + timedelta(days=1)).isoformat(timespec="minutes"))
        first = self.store.bind(confirmed("first", "a"))
        self.assertEqual(self.store.bind(dict(first, cursor="next"))["epoch"], first["epoch"])
        self.incoming(first, "1")
        self.incoming(first, "2")
        active = self.engine.claim()
        self.store.usage(first["scope"], "test-model", 7, 3)
        file_id = self.store.messages(first["scope"])["items"][0]["files"][0]["id"]
        self.store.bind({})
        with self.assertRaises(ValueError):
            self.edit("memory", text="不能转给之后的账号")
        with self.assertRaises(BindingChanged):
            self.store.bind(dict(first, cursor="stale"))
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM settings WHERE k='reply' OR k GLOB 'ctx/*'").fetchone()[0], 0)
            self.assertNotIn(b"first", db.execute("SELECT v FROM settings WHERE k='accounts'").fetchone()[0])
        second = self.store.bind(confirmed("FIRST", "b"))
        self.assertNotEqual(first["scope"], second["scope"])
        self.assertEqual(self.store.values(second["scope"])["memory"], [])
        self.assertEqual(self.store.values(second["scope"])["tasks"], [])
        with self.assertRaises(ValueError):
            self.store.file(second["scope"], file_id)
        self.store.bind({})
        reopened = Store(self.store.path)
        restored = reopened.bind(dict(confirmed("first", "c"), bot="rotated-bot"))
        self.assertEqual(first["scope"], restored["scope"])
        self.assertNotEqual(first["epoch"], restored["epoch"])
        self.assertEqual(reopened.file(restored["scope"], file_id), ("sample.txt", b"sample"))
        records = reopened.values(restored["scope"])
        self.assertEqual(records["memory"][0]["text"], "喜欢短句")
        self.assertEqual(records["roles"][1]["name"], "搭子")
        self.assertFalse(records["tasks"][0]["active"])
        with reopened.db() as db:
            self.assertEqual(db.execute("SELECT calls FROM usage WHERE scope=?", (restored["scope"],)).fetchone()[0], 1)
        with patch.object(self.engine, "generate") as generate:
            self.engine.process(active)
            generate.assert_not_called()
        self.assertEqual([r["state"] for r in reopened.messages(restored["scope"])["items"]],
                         ["interrupted", "interrupted"])
        self.assertIsNone(self.engine.claim())

    def test_late_model_edit_after_same_owner_rebind(self):
        first = self.store.bind(confirmed("first", "a"))
        with self.store.db(True) as db:
            self.store.put(db, "api", {"model": "test"})
        self.engine.receive(first["scope"] + ":1", "记住偏好", [],
                            first["scope"] + ":" + first["epoch"] + ":reply")
        item = self.engine.claim()

        def reauthorize(**kwargs):
            self.store.bind({})
            self.store.bind(confirmed("first", "c"))
            return {"action": "memory", "text": "旧授权产生的变更"}, []

        with patch("xbot.engine.ai.reply", side_effect=reauthorize), patch.object(self.engine.channel, "send") as send:
            self.engine.process(item)
            send.assert_not_called()
        self.assertFalse(self.store.values(first["scope"])["memory"])
        self.assertEqual(self.store.messages(first["scope"])["items"][0]["state"], "interrupted")

    def test_old_duplicate_after_seen_cleanup_and_stale_cursor(self):
        first = self.store.bind(confirmed("first", "a"))
        self.incoming(first, "1")
        with self.store.db(True) as db:
            db.execute("DELETE FROM seen")
        self.incoming(first, "1")
        self.assertEqual(len(self.store.messages(first["scope"])["items"]), 1)
        self.store.bind({})
        current = self.store.bind(confirmed("first", "d"))
        with self.assertRaises(BindingChanged):
            self.store.bind(dict(first, cursor="old"))
        self.assertEqual(self.store.config("binding"), current)
