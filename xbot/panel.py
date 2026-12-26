"""Local management API. Only a launcher-issued session can open the panel."""
import json
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import parse_qs,quote,urlsplit

from . import VERSION, ai
from .engine import guide, spawn
from .store import BindingChanged

WEB=Path(__file__).resolve().parents[1]/"web"
STATIC={"/":("index.html","text/html; charset=utf-8"),"/style.css":("style.css","text/css"),
        "/app.js":("app.js","application/javascript"),"/icon.svg":("icon.svg","image/svg+xml")}


class Panel(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=False

    def __init__(self,engine):
        self.engine=engine
        self.session=secrets.token_urlsafe(32)
        self.launcher=secrets.token_urlsafe(32)
        self._entries={}
        self._entry_lock=threading.Lock()
        super().__init__(("127.0.0.1",0),Handler)
        self.host="127.0.0.1:"+str(self.server_port)
        self.origin="http://"+self.host

    @property
    def url(self):
        """Issue a single-use shortcut. Only the local launcher may request more."""
        with self._entry_lock:
            now=time.monotonic()
            self._entries={k:v for k,v in self._entries.items() if v>now}
            if len(self._entries)>=16:
                self._entries.pop(next(iter(self._entries)))
            path="/open/"+secrets.token_urlsafe(32)
            self._entries[path]=now+60
            return self.origin+path

    def consume(self,path):
        with self._entry_lock:
            return self._entries.pop(path,0)>time.monotonic()

    def handle_error(self, request, client_address):
        pass

    def state(self):
        engine=self.engine
        scope,epoch=engine.store.identity()
        settings=engine.store.config("api")
        with engine.store.db() as db:
            total=db.execute("SELECT count(*) FROM messages WHERE scope=?",(scope,)).fetchone()[0]
            active=db.execute("SELECT count(*) FROM messages WHERE scope=? AND state IN ('working','queued','sending')",(scope,)).fetchone()[0]
            usage=db.execute("SELECT sum(calls),sum(input),sum(output) FROM usage WHERE scope=?",(scope,)).fetchone()
        connection=engine.channel.state()
        with engine.store.db() as db:
            engine.store.check(db,epoch)
        return dict(version=VERSION,epoch=epoch,configured=bool(settings),wechat=connection,
                    count=total,active=active,usage=dict(zip(("calls","input","output"),[v or 0 for v in usage])),
                    notice=engine.notice,help=guide(settings),**{k:settings.get(k,"") for k in ("model","image_model","speech_model")})

    def post(self,scope,action,body,epoch):
        engine=self.engine
        store=engine.store
        def check():
            with store.db() as db:
                store.check(db,epoch)
        if action in ("test","settings","models"):
            key=(body.get("key") or "").strip() or store.config("api").get("key","")
            if not re.fullmatch(r"[!-~]{1,1024}",key):
                raise ValueError("请填写有效的 API 密钥。")
            if action=="models":
                return {"models":ai.models(key)}
            models={k:body.get(k,"").strip() for k in ("model","image_model","speech_model")}
            if not models["model"] or any(m and not re.fullmatch(r"[-a-zA-Z0-9_:.+/]{1,160}",m) for m in models.values()):
                raise ValueError("请检查模型名称。")
            if action=="test":
                return {"message":ai.test(key,models["model"])}
            with store.db(True) as db:
                store.check(db,epoch)
                store.put(db,"api",dict(models,key=key))
            return {"message":"已保存，下条消息使用新设置。"}
        if action=="quit":
            spawn(self.shutdown)
            return {"message":"正在退出。"}
        if action=="login":
            engine.channel.login(check=check)
            return {"message":"正在申请二维码…"}
        if action=="logout":
            engine.channel.logout(check=check)
            return {"message":"已断开。"}
        if action=="pin":
            engine.channel.pin(body.get("code"),check=check)
            return {"message":"正在验证。"}
        if action in {"delete","memory","forget","role","switch","drop-role","import","task","toggle","cancel"}:
            return {"message":store.edit(scope,action,body,epoch=epoch)}
        raise ValueError("操作不存在。")


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def respond(self,body,status=200,mime="application/json; charset=utf-8",headers=None):
        if not isinstance(body,bytes):
            body=json.dumps(body,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        for k,v in (headers or {}).items():
            self.send_header(k,v)
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self):
        app=self.server
        req=urlsplit(self.path)
        if self.headers.get("Host")!=app.host or self.headers.get("Origin",app.origin)!=app.origin:
            return self.respond({"error":"仅限本机访问。"},403)
        if req.path.startswith("/open/") and self.command=="GET":
            if not app.consume(req.path):
                return self.respond("链接已失效，请从桌面重新打开 Xbot 管理中心。".encode(),403,"text/plain; charset=utf-8")
            return self.respond(b"",303,headers={"Location":"/","Set-Cookie":
                f"xbot{app.server_port}={app.session}; Path=/; HttpOnly; SameSite=Strict"})
        cookie=SimpleCookie(self.headers.get("Cookie","")).get("xbot"+str(app.server_port))
        if not cookie or not secrets.compare_digest(cookie.value,app.session):
            message="会话已失效，请从桌面重新打开 Xbot 管理中心。"
            if req.path.startswith("/api/"):
                return self.respond({"error":message},403)
            return self.respond(message.encode(),403,"text/plain; charset=utf-8")
        if self.command=="GET" and req.path in STATIC:
            name,mime=STATIC[req.path]
            return self.respond((WEB/name).read_bytes(),200,mime)
        params=parse_qs(req.query,max_num_fields=4)
        store=app.engine.store
        if self.command=="GET" and req.path=="/api/file":
            scope,epoch=store.identity()
            name,raw=store.file(scope,int(params["id"][0]))
            with store.db() as db:
                store.check(db,epoch)
            return self.respond(raw,200,"application/octet-stream",{"Content-Disposition":
                "attachment; filename*=UTF-8''"+quote(name,safe="")})
        if self.headers.get("X-Xbot")!="1" or not req.path.startswith("/api/"):
            return self.respond({"error":"请从管理中心执行操作。"},403)
        action=req.path[5:]
        if self.command=="GET" and action=="state":
            return self.respond(app.state())
        if action=="open":
            if (self.command!="POST" or "Origin" in self.headers or
                    not secrets.compare_digest(self.headers.get("X-Xbot-Launch",""),app.launcher)):
                return self.respond({"error":"请从桌面打开 Xbot 管理中心。"},403)
            return self.respond({"url":app.url})
        scope,epoch=store.identity()
        if action!="quit" and self.headers.get("X-Xbot-Epoch")!=epoch:
            raise BindingChanged()
        if self.command=="POST":
            n=int(self.headers.get("Content-Length","0"))
            if self.headers.get_content_type()!="application/json" or not 0<n<=6*1024*1024:
                return self.respond({"error":"请求过大或格式不正确。"},400)
            data=json.loads(self.rfile.read(n))
            if not isinstance(data,dict):
                raise TypeError()
            return self.respond(app.post(scope,action,data,epoch))
        if action=="messages":
            data=store.messages(scope,int(params.get("before",[0])[0]),params.get("q",[""])[0][:160])
        elif action in ("memory","roles","tasks"):
            data={"items":store.values(scope)[action]}
        else:
            return self.respond({"error":"页面不存在。"},404)
        with store.db() as db:
            store.check(db,epoch)
        return self.respond(data)

    def do_GET(self):
        try:
            self.dispatch()
        except (ConnectionError,TimeoutError):
            return
        except (KeyError,TypeError,AttributeError,json.JSONDecodeError,UnicodeError,OverflowError):
            self.respond({"error":"请检查输入格式。"},400)
        except BindingChanged as err:
            self.respond({"error":str(err)},409)
        except ValueError as err:
            self.respond({"error":str(err)[:220]},400)
        except Exception:
            self.respond({"error":"请求未完成，请检查连接及本地存储。"},500)

    do_POST=do_GET

