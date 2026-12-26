"""NSIS-only helper, executed by the installer runtime outside the target tree."""
import ctypes
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time

# Digest of the official v1.0.0 relative file manifest including its uninstaller.
PREVIOUS = "c6627a95aa913c4ebc70a93af89c1932fb083245236702ab8da70fbb79d275a1"
MARKER = b"XbotCommunity-1"


def require(ok, code=10):
    if not ok:
        raise SystemExit(code)


def safe(path):
    st = path.lstat()
    require(not st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    if stat.S_ISREG(st.st_mode):
        require(st.st_nlink == 1)
    else:
        require(stat.S_ISDIR(st.st_mode))
    return stat.S_ISDIR(st.st_mode)


def validate_root(root):
    require(root.is_absolute() and len(root.drive) == 2 and root != Path(root.anchor))
    require(ctypes.windll.kernel32.GetDriveTypeW(root.anchor) == 3)
    for part in [*reversed(root.parents), root]:
        require(part == Path(root.anchor) or (part.name.rstrip(" .") == part.name and ":" not in part.name))
        try:
            require(safe(part))
        except FileNotFoundError:
            continue


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(files):
    normalized = {k.lower(): v for k, v in files.items()}
    require(len(normalized) == len(files))
    data = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def inventory(root, allowed=None, *, uninstall=False):
    """Never traverse links. Data contents are not part of the program digest."""
    data = root / "Data"
    if data.exists():
        marker = data / ".xbot"
        require(safe(data) and not safe(marker) and marker.stat().st_size == len(MARKER))
        require(marker.read_bytes() == MARKER)
    whitelist = {Path(name) for name in allowed or ()}
    parents = {p for name in whitelist for p in name.parents}
    files = {}
    folders = set()
    pending = [root]
    while pending:
        directory = pending.pop()
        for path in directory.iterdir():
            relative = path.relative_to(root)
            if relative.parts[0].lower() == "data":
                require(relative.parts[0] == "Data")
                try:
                    if safe(path):
                        pending.append(path)
                except FileNotFoundError:
                    pass  # A running instance may close a temporary file.
                continue
            if allowed is not None and relative not in whitelist and relative not in parents:
                require(uninstall)  # Unrelated files are never read, executed, or removed.
                continue
            if safe(path):
                require(allowed is None or relative in parents)
                folders.add(relative)
                pending.append(path)
            elif not uninstall:
                require(allowed is None or relative in whitelist)
                files[str(relative)] = digest(path)
    expected = {p for name in files for p in Path(name).parents if p != Path(".")}
    require(uninstall or folders == expected)
    return files


def stop(data):
    # This module comes exclusively from the new package, never from INSTDIR.
    from xbot import __main__ as launcher
    require(launcher.BASE == Path(__file__).resolve().parent / "payload")
    launcher.DATA = data
    sys.argv = ["xbot", "--stop"]
    try:
        launcher.main()
        time.sleep(0.6)
    except Exception:
        raise SystemExit(11) from None


def remove_known(directory, files):
    """Only remove the named files we placed or positively identified."""
    dirs = set()
    for name in files:
        item = directory / name
        dirs.update(p for p in item.parents if directory in p.parents)
        item.unlink(missing_ok=True)
    for folder in sorted(dirs, key=lambda p: -len(p.parts)):
        if folder.exists():
            folder.rmdir()
    directory.rmdir()


def replace(root, source, new, old):
    staged = Path(tempfile.mkdtemp(prefix=".new-", dir=root))
    backup = Path(tempfile.mkdtemp(prefix=".old-", dir=root))
    moved, installed = [], []
    try:
        for name, expected in new.items():
            item = staged / name
            item.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, item)
            require(digest(item) == expected, 12)
        for name in sorted({Path(item).parts[0] for item in old}):
            (root / name).rename(backup / name)
            moved.append(name)
        for name in sorted({Path(item).parts[0] for item in new}):
            (staged / name).rename(root / name)
            installed.append(name)
    except BaseException:
        for name in reversed(installed):
            (root / name).rename(staged / name)
        for name in reversed(moved):
            (backup / name).rename(root / name)
        backup.rmdir()
        remove_known(staged, new)
        raise
    staged.rmdir()
    remove_known(backup, old)


def main(root, mode):
    validate_root(root)
    root.mkdir(parents=True, exist_ok=True)
    validate_root(root)
    data = root / "Data"
    base = Path(__file__).resolve().parent
    new = json.loads((base / "manifest.json").read_text("utf8"))
    if mode == "uninstall":
        inventory(root, [*new, "Uninstall.exe"], uninstall=True)
        require(data.is_dir())
        stop(data)
        return

    source = base / "payload"
    new["Uninstall.exe"] = digest(source / "Uninstall.exe")
    old = inventory(root, () if mode == "new" else new)
    require(inventory(source) == new, 12)
    if mode == "new":
        require(not old)
    else:
        trusted = PREVIOUS if mode == "1.0.0" else fingerprint(new)
        require(mode in ("1.0.0", "1.0.1") and data.is_dir() and fingerprint(old) == trusted)
        stop(data)

    if not data.exists():
        data.mkdir()
        with (data / ".xbot").open("xb") as file:
            file.write(MARKER)
    with (data / "instance.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit(11) from None
        replace(root, source, new, old)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), sys.argv[2])
    except Exception:
        sys.exit(12)
