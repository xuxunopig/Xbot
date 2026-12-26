"""Entry point for shortcut, unattended startup and uninstall."""
import ctypes
import json
import msvcrt
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.request import build_opener,ProxyHandler,Request

BASE=Path(__file__).resolve().parents[1]
DATA=BASE/"Data"


def main():
    from .store import Store,protect
    import re
    quiet="--quiet" in sys.argv
    stop="--stop" in sys.argv
    if stop and not DATA.exists():
        return
    DATA.mkdir(exist_ok=True)
    if DATA.is_symlink() or DATA.is_junction():
        raise RuntimeError()
    temp=DATA/"Temp"
    temp.mkdir(exist_ok=True)
    os.environ["TEMP"]=os.environ["TMP"]=tempfile.tempdir=str(temp)
    info=DATA/"session"
    with (DATA/"instance.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            if quiet:
                return
            for _ in range(40):
                if info.exists():
                    break
                time.sleep(0.15)
            state=json.loads(protect(info.read_bytes(),True))
            url=state["url"]
            if not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}/open/[\w-]+",url):
                raise RuntimeError()
            if stop:
                req=Request(url.split("/open/")[0]+"/api/quit",data=b"{}",
                            headers={"Cookie":state["cookie"],"X-Xbot":"1","Content-Type":"application/json"})
                with build_opener(ProxyHandler({})).open(req,timeout=5) as response:
                    response.read()
                for _ in range(50):
                    if not info.exists():
                        return
                    time.sleep(0.1)
                raise RuntimeError()
            os.startfile(url)
            return
        if stop:
            return
        from .engine import Engine
        from .panel import Panel
        engine=Engine(Store(DATA/"xbot.sqlite3"))
        with Panel(engine) as app:
            try:
                engine.start()
                pending=DATA/"session.new"
                pending.write_bytes(protect(json.dumps(dict(url=app.url,
                    cookie=f"xbot{app.server_port}={app.session}")).encode()))
                pending.replace(info)
                if not quiet:
                    os.startfile(app.url)
                app.serve_forever(poll_interval=0.2)
            finally:
                engine.close()
                info.unlink(missing_ok=True)


if __name__=="__main__":
    try:
        main()
    except Exception:
        if "--stop" not in sys.argv and "--quiet" not in sys.argv:
            ctypes.windll.user32.MessageBoxW(None,"启动未完成，请检查安装目录写入权限、磁盘空间和系统默认浏览器。","Xbot",16)
        sys.exit(1)

