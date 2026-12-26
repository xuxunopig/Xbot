"""Offline video intake and staging contract tests."""
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase
from unittest.mock import patch

from xbot import video


def box(kind, raw):
    return (len(raw) + 8).to_bytes(4, "big") + kind + raw


def fixture(url=b"\0\0\0\x01"):
    dref = box(b"dref", b"\0" * 7 + b"\1" + box(b"url ", url))
    return box(b"ftyp", b"isom") + box(b"moov", box(b"dinf", dref)) + box(b"mdat", b"frames")


class VideoTest(TestCase):
    def test_container(self):
        video._check_container(fixture())
        for data in (b"not a video", fixture()[:-1], fixture(b"\0" * 4 + b"https://example.org"),
                     fixture() + box(b"rmra", b"reference")):
            with self.assertRaises(ValueError):
                video._check_container(data)

    def test_no_external_input(self):
        with patch("xbot.video.subprocess.run") as run:
            for name, content in (("clip.mp4", b"not media"), ("clip.m3u8", fixture()),
                                  ("clip.mp4", b"\0" * (video.MAX_INPUT + 1))):
                with self.assertRaises(ValueError):
                    video.extract(name, content)
            run.assert_not_called()

    def test_temporary_files(self):
        stages = []

        def native(args, **kwargs):
            folder = Path(kwargs["cwd"])
            stages.append(folder)
            self.assertEqual(args, [str(video.HELPER)])
            self.assertEqual((folder / "source.mp4").read_bytes(), fixture())
            self.assertLessEqual(kwargs["timeout"], 60)
            self.assertEqual(kwargs["env"]["TEMP"], str(folder))
            (folder / "frame0.jpg").write_bytes(b"\xff\xd8\xff" + b"x" * 130)
            return subprocess.CompletedProcess(args, 0, b"1800 1 -1")

        with patch.object(video, "HELPER", Path(__file__)), patch("xbot.video.subprocess.run", side_effect=native):
            for _ in range(2):
                note, files = video.extract("../outside.mp4", fixture())
                self.assertIn("未能提取音轨", note)
                self.assertEqual(files[0][0], "frame-000900ms.jpg")
        self.assertNotEqual(*stages)
        self.assertFalse(any(p.exists() for p in stages))

    def test_timeout(self):
        with patch.object(video, "HELPER", Path(__file__)), patch("xbot.video.subprocess.run",
                                                                  side_effect=subprocess.TimeoutExpired("media", 55)):
            with self.assertRaisesRegex(ValueError, "读取超时"):
                video.extract("clip.mp4", fixture())

    def test_no_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaises(ValueError):
                video._result(folder, b"9999 0 1")
            (folder / "frame0.jpg").write_bytes(b"\xff\xd8\xff" + b"x" * 130)
            note, files = video._result(folder, b"1234 1 0")
            self.assertIn("未检测到音轨", note)
            self.assertEqual(len(files), 1)
            (folder / "sound.m4a").write_bytes(b"\0" * 4 + b"ftypisommp4a" + b"X" * 300)
            note, files = video._result(folder, b"1234 1 1")
            self.assertIn("转写", note)
            self.assertEqual(files[-1][0], "sound.m4a")

