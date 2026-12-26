"""Read only a staged, self-contained MP4 in a short-lived Windows media process."""
import os
from pathlib import Path
import subprocess
import tempfile

HELPER = Path(__file__).resolve().parents[1] / "Frames.exe"
MAX_INPUT = 15 * 1024 * 1024
INVALID = "请发送可播放的本地 MP4 视频，建议使用 H.264 和 AAC 编码。"


def _check_container(data):
    """Reject playlists and external track references before handing the file to Windows."""
    if not 16 <= len(data) <= MAX_INPUT or data[4:8] != b"ftyp":
        raise ValueError(INVALID)
    boxes = 0
    refs = 0
    media = False

    def inspect(offset, end, depth):
        nonlocal boxes, refs, media
        while offset < end:
            boxes += 1
            if boxes > 4096 or depth > 8 or offset + 8 > end:
                raise ValueError(INVALID)
            size = int.from_bytes(data[offset:offset + 4], "big")
            kind = data[offset + 4:offset + 8]
            body = offset + 8
            if size == 1:
                size = int.from_bytes(data[body:body + 8], "big")
                body += 8
            elif size == 0:
                size = end - offset
            stop = offset + size
            if stop < body or stop > end:
                raise ValueError(INVALID)
            if kind in (b"moov", b"trak", b"mdia", b"minf", b"dinf"):
                inspect(body, stop, depth + 1)
            elif kind in (b"rmra", b"rmda", b"rdrf", b"urn ", b"url "):
                raise ValueError(INVALID)
            elif kind == b"dref":
                # Only a single self-contained 'url ' entry (flags=1, no URL) is accepted.
                if data[body:stop] != bytes.fromhex("00000000 00000001 0000000c 75726c20 00000001"):
                    raise ValueError(INVALID)
                refs += 1
            elif kind == b"mdat" and depth == 0 and stop > body:
                media = True
            offset = stop

    inspect(0, len(data), 0)
    if not refs or not media:
        raise ValueError(INVALID)


def _result(folder, summary):
    try:
        duration, count, sound = map(int, summary.split())
    except (ValueError, TypeError):
        raise ValueError(INVALID) from None
    if not (0 < duration <= 600000 and 1 <= count <= 10 and sound in (-1, 0, 1)):
        raise ValueError(INVALID)
    files = []
    total = 0
    for index in range(count):
        frame = folder / f"frame{index}.jpg"
        if not 128 <= frame.stat().st_size <= 2 * 1024 * 1024:
            raise ValueError(INVALID)
        data = frame.read_bytes()
        if not data.startswith(b"\xff\xd8\xff"):
            raise ValueError(INVALID)
        total += len(data)
        milliseconds = int(duration * (index + 0.5) / count)
        files.append((f"frame-{milliseconds:06d}ms.jpg", data))

    if sound == 1:
        audio = folder / "sound.m4a"
        size = audio.stat().st_size
        if 256 < size <= 10 * 1024 * 1024 and total + size <= MAX_INPUT:
            data = audio.read_bytes()
            if data[4:8] == b"ftyp" and b"mp4a" in data:
                files.append(("sound.m4a", data))
    if len(files) > count:
        note = "有单独音轨，仅在收到转写文字时才可据此分析声音内容。"
    elif sound == 0:
        note = "未检测到音轨，仅根据画面回答。"
    else:
        note = "未能提取音轨，须说明仅分析了画面，不能推测对话或声音。"
    return (f"视频时长约 {duration / 1000:.1f} 秒，按顺序均匀抽取了 {count} 幅画面。"
            f"抽样可能遗漏短暂动作。{note}", files)


def extract(name, data):
    """Filename is only a format hint. Never open a path supplied by the sender."""
    if Path(name).suffix.lower() not in {".mp4", ".m4v", ".mov"}:
        raise ValueError(INVALID)
    if len(data) > MAX_INPUT:
        raise ValueError("单个视频不能超过 15 MiB。")
    _check_container(data)
    if not HELPER.is_file():
        raise ValueError("缺少视频处理组件，请重新安装 Xbot。")
    try:
        with tempfile.TemporaryDirectory(prefix="xbot-video-") as work:
            folder = Path(work)
            (folder / "source.mp4").write_bytes(data)
            env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "SystemDrive") if k in os.environ}
            env.update(TEMP=work, TMP=work)
            result = subprocess.run(
                [str(HELPER)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=work, timeout=55, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode == 2:
                raise ValueError("视频时长或分辨率超出限制，请发送 10 分钟以内的普通清晰度片段。")
            if result.returncode:
                raise ValueError(INVALID)
            return _result(folder, result.stdout)
    except subprocess.TimeoutExpired:
        raise ValueError("视频读取超时，请截取较短的片段重试。") from None
    except OSError:
        raise ValueError("视频组件运行失败，请检查 Windows 媒体功能和本地存储空间。") from None
