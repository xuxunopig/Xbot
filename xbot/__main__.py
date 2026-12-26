"""Entry point for shortcut, unattended startup and uninstall."""
import ctypes
from http.client import HTTPConnection, HTTPException
import json
import msvcrt
import os
from pathlib import Path
import re
import sys
import tempfile
import time

BASE=Path(__file__).resolve().parents[1]
DATA=BASE/"Data"


def launcher_request(state,action):
    origin=state["origin"]
    if action not in ("open","quit") or not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}",origin):
        raise ValueError("无效的本机服务地址。")
    # A direct connection never sends launcher credentials to a proxy or redirect.
    client=HTTPConnection("127.0.0.1",int(origin.rsplit(":",1)[1]),timeout=5)
    try:
        client.request("POST","/api/"+action,b"{}",headers={
            "Cookie":state["cookie"],"X-Xbot":"1","Content-Type":"application/json",
            "X-Xbot-Launch":state["launcher"]})
        response=client.getresponse()
        if response.status!=200:
            raise ValueError("请重新打开 Xbot。")
        result=json.load(response)
    finally:
        client.close()
    if action=="open" and not re.fullmatch(re.escape(origin)+r"/open/[\w-]{43}",result["url"]):
        raise ValueError("无效的管理中心入口。")
    return result


def main():
    # Avoid loading optional native plugins from a caller's development tools.
    system = Path(os.environ["SystemRoot"])
    os.environ["PATH"]=os.pathsep.join(map(str,(BASE/"runtime",system/"System32",system)))
    from .store import protect
    quiet="--quiet" in sys.argv
    stop="--stop" in sys.argv
    if stop and not DATA.exists():
        return
    DATA.mkdir(exist_ok=True)
    if DATA.is_symlink() or DATA.is_junction():
        raise RuntimeError()
    temp=DATA/"Temp"
    temp.mkdir(exist_ok=True)
    if temp.is_symlink() or temp.is_junction():
        raise RuntimeError()
    os.environ["TEMP"]=os.environ["TMP"]=tempfile.tempdir=str(temp)
    info=DATA/"session"
    with (DATA/"instance.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            if quiet:
                return
            # After a crash the lock may already belong to a starting instance,
            # while the encrypted session file still belongs to the old one.
            last=None
            for _ in range(40):
                try:
                    raw=info.read_bytes()
                    if raw!=last:
                        last=raw
                        state=json.loads(protect(raw,True))
                        result=launcher_request(state,"quit" if stop else "open")
                        break
                except (OSError,HTTPException,ValueError,KeyError):
                    pass
                time.sleep(0.15)
            else:
                raise RuntimeError()
            if stop:
                for _ in range(50):
                    if not info.exists():
                        return
                    time.sleep(0.1)
                raise RuntimeError()
            os.startfile(result["url"])
            return
        info.unlink(missing_ok=True)
        if stop:
            return
        from .accounts import Accounts
        from .panel import Panel
        accounts=Accounts(DATA)
        with Panel(accounts.primary,accounts) as app:
            try:
                accounts.start()
                pending=DATA/"session.new"
                pending.write_bytes(protect(json.dumps(dict(origin=app.origin,launcher=app.launcher,
                    cookie=f"xbot{app.server_port}={app.session}")).encode()))
                pending.replace(info)
                if not quiet:
                    os.startfile(app.url)
                app.serve_forever(poll_interval=0.2)
            finally:
                accounts.close()
                info.unlink(missing_ok=True)


if __name__=="__main__":
    try:
        main()
    except Exception:
        if "--stop" not in sys.argv and "--quiet" not in sys.argv:
            ctypes.windll.user32.MessageBoxW(None,"启动未完成，请检查安装目录写入权限、磁盘空间和系统默认浏览器。","Xbot",16)
        sys.exit(1)

