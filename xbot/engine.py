"""Durable chat intake, separate reminder clock and scoped tool dispatch."""
from datetime import datetime
import threading
import time
from . import ai, profile, video, wechat


NO_SESSION = "微信会话不可用，定时查询已跳过，未调用模型。请确认连接并在查询前 24 小时内给 Xbot 发一条消息。"
NO_WINDOW = "定时消息未发送。请确认微信已连接，并在发送前 24 小时内给 Xbot 发一条消息。"
REPLY_WINDOW = 24 * 3600


def recent(at, now):
    return type(at) in (int,float) and 0 <= now-at < REPLY_WINDOW


def spawn(fn,*args):
    thread=threading.Thread(target=fn,args=args,daemon=True)
    thread.start()
    return thread


def guide(settings):
    rows=["/帮助 · 查看可用功能","/角色 · 查看角色，可说“切换成…”","/记忆 · 查看记忆，可说“记住我喜欢简短回答”",
          "/提醒 · 查看任务，可说“每天早上九点提醒我喝水”"]
    if not settings.get("model"):
        return "\n".join(rows+["请先在管理中心配置 API 密钥和聊天模型。"])
    caps=ai.capabilities(settings["model"],settings.get("image_model"),settings.get("speech_model"))
    if video.HELPER.is_file():
        caps.append("短视频抽帧理解")
    return "\n".join(rows+["\n依模型权限可用", "、".join(caps),"例如“把这份表按月份汇总并画图”。设置修改需直接发文字。"])


def listing(items,group):
    def line(r):
        if group=="roles":
            return r["name"]+("（当前）" if r["active"] else "")
        if group=="tasks":
            label={"once":"单次","daily":"每天","weekdays":"周一至周五","weekly":"每周","monthly":"每月"}[r["repeat"]]
            return r["when"].replace("T"," ")+" "+(label if r["active"] else "已停用")+" "+r["text"]
        return r["text"]
    return "\n".join(line(row) for row in items[group])[:3800] or "目前没有记录。"


class Engine:
    def __init__(self,store,channel=wechat.Channel):
        self.store=store
        self._notice=""
        self._delivery_epoch=None
        self._skipped_epoch=None
        self._skip_message=""
        self.stop=threading.Event()
        self.pending=threading.Event()
        self.channel=channel(lambda:store.config("binding"),store.bind,self.receive)

    @property
    def notice(self):
        messages=[self._notice]
        if self._delivery_epoch or self._skipped_epoch:
            epoch=self.store.config("epoch")
            if self._delivery_epoch==epoch:
                messages.append("微信未确认发送。请查看记录，必要时主动发消息恢复会话。")
            if self._skipped_epoch==epoch:
                messages.append(self._skip_message)
        return " ".join(messages).strip()

    def start(self):
        self.channel.start()
        spawn(self.chat_loop)
        spawn(self.clock)

    def close(self):
        self.stop.set()
        self.pending.set()
        self.channel.stop()

    def receive(self,mid,text,files,context,created_ms=None):
        with self.store.db(True) as db:
            binding=self.store.get(db,"binding")
            if not wechat.session_token(binding,context):
                return
            scope=binding["scope"]
            if not mid.startswith(scope+":") or db.execute("SELECT 1 FROM messages WHERE mid=?",(mid,)).fetchone():
                return
            if not db.execute("INSERT OR IGNORE INTO seen VALUES (?,?)",(mid,time.time())).rowcount:
                return
            db.execute("DELETE FROM seen WHERE arrival<?",(time.time()-30*86400,))
            now=time.time()
            if isinstance(created_ms,str) and created_ms.isascii() and created_ms.isdigit() and len(created_ms)<=15:
                created_ms=int(created_ms)
            # A queued delivery must not reset the 24-hour window to the poll time.
            at=(min(now,created_ms/1000) if type(created_ms) in (int,float)
                and 0<created_ms<=(now+300)*1000 else None)
            expired=at is not None and not recent(at,now)
            self.store.add(db,scope,0,"user",text,files,mid,"interrupted" if expired else "queued")
            if expired:
                return
            # Missing source timestamps allow an immediate answer only, never a new scheduled window.
            self.store.put(db,"ctx/"+mid,{"token":context,"at":at or now})
            if at is not None:
                old=self.store.get(db,"reply")
                if (not isinstance(old,dict) or not wechat.session_token(binding,old.get("token"))
                        or not recent(old.get("at"),now) or old["at"]<=at):
                    self.store.put(db,"reply",{"token":context,"at":at})
                self._skipped_epoch=None
        self.pending.set()

    def claim(self):
        store=self.store
        with store.db(True) as db:
            binding=store.get(db,"binding")
            scope=binding.get("scope")
            if not scope:
                return
            row=db.execute("SELECT * FROM messages WHERE scope=? AND state='queued' ORDER BY id LIMIT 1",(scope,)).fetchone()
            if row:
                role=db.execute("SELECT id FROM roles WHERE active=1 AND scope=?",(scope,)).fetchone()
                persona=role[0] if role else 0
                db.execute("UPDATE messages SET state='working',persona=? WHERE id=?",(persona,row["id"]))
                key="ctx/"+row["mid"]
                saved=store.get(db,key)
                ctx=saved.get("token")
                db.execute("DELETE FROM settings WHERE k=?",(key,))
                if not wechat.session_token(binding,ctx) or not recent(saved.get("at"),time.time()):
                    db.execute("UPDATE messages SET state='interrupted' WHERE id=?",(row["id"],))
                    return
                return dict(row,persona=persona,context=ctx,epoch=binding["epoch"],at=saved["at"])

    def chat_loop(self):
        while not self.stop.is_set():
            try:
                item=self.claim()
                if item:
                    self.process(item)
                    continue
            except Exception:
                self._notice="消息处理异常，请检查存储空间和连接。"
            self.pending.wait(2)
            self.pending.clear()

    def typing(self,ctx,done):
        try:
            while not done.is_set() and not self.stop.is_set():
                self.channel.typing(ctx,True)
                if done.wait(7):
                    break
        finally:
            self.channel.typing(ctx,False)

    def process(self,item):
        done=threading.Event()
        ctx,scope,i=item["context"],item["scope"],item["id"]
        if self.store.identity()!=(scope,item["epoch"]):
            return
        spawn(self.typing,ctx,done)
        try:
            result=self.generate(item)
        except ValueError as err:
            result=str(err),[]
        except Exception:
            result="这次处理没有完成，请检查附件格式或稍后重试。",[]
        finally:
            done.set()
        with self.store.db(True) as db:
            if not db.execute("UPDATE messages SET state='done' WHERE id=? AND state='working'",(i,)).rowcount:
                return
        self.deliver(scope,item["persona"],ctx,*result,at=item["at"])

    def deliver(self,scope,persona,ctx,text,files,*,at):
        if self.stop.is_set():
            return
        with self.store.db(True) as db:
            binding=self.store.get(db,"binding")
            if binding.get("scope")!=scope or (ctx and not wechat.session_token(binding,ctx)):
                return
            if not recent(at,time.time()):
                self.store.add(db,scope,persona,"assistant",text,files,state="interrupted")
                return
            rid=self.store.add(db,scope,persona,"assistant",text,files,state="sending")
        try:
            if not ctx:
                raise ValueError()
            self.channel.send(ctx,text,files)
            state="accepted"
        except Exception:
            state="unknown"
        with self.store.db(True) as db:
            if db.execute("UPDATE messages SET state=? WHERE id=? AND state='sending'",(state,rid)).rowcount:
                self._delivery_epoch=binding["epoch"] if state=="unknown" else None

    def generate(self,item):
        store=self.store
        scope,persona,i,text=(item[k] for k in ("scope","persona","id","text"))
        settings=store.config("api")
        records=store.values(scope)
        with store.db() as db:
            inputs=db.execute("SELECT id FROM files WHERE msg=? AND scope=?",(i,scope)).fetchall()
        direct=not inputs and wechat.VOICE not in text
        if direct and text.strip()=="/帮助":
            return guide(settings),[]
        groups={"/角色":"roles","/记忆":"memory","/提醒":"tasks"}
        if direct and text.strip() in groups:
            return listing(records,groups[text.strip()]),[]
        if text=="[微信附件不可用，请重新发送原件。]":
            return "微信附件没能读取，请重新发送不超过 15 MiB 的原件。",[]
        if not settings:
            return "请先在管理中心设置 API 密钥和模型。",[]
        role=next((r for r in records["roles"] if r["id"]==persona),records["roles"][0])
        profile_text=role["name"]+"\n"+role["description"] if persona else ""
        with store.db() as db:
            # Chat is processed serially. Earlier replies can be stored after a follow-up
            # was queued. Exclude future user turns, not already accepted replies.
            history=db.execute("""SELECT role,text AS content FROM messages
               WHERE scope=? AND persona=? AND text!=''
                 AND ((id<? AND role='user' AND state='done') OR (role='assistant' AND state='accepted'))
               ORDER BY id DESC LIMIT 14""",(scope,persona,i)).fetchall()
            prior=db.execute("""SELECT f.id,f.name FROM files f JOIN messages m ON f.msg=m.id
                WHERE f.scope=? AND m.scope=f.scope AND m.persona=?
                 AND ((m.id<? AND m.role='user' AND m.state='done') OR (m.role='assistant' AND m.state='accepted'))
                 AND m.created>?
                ORDER BY f.id DESC LIMIT 8""",(scope,persona,i,time.time()-86400)).fetchall()
        previous=[dict(id=r[0],name=r[1],load=lambda fid=r[0]:store.file(scope,fid)[1]) for r in prior]
        controls=dict(records,now=datetime.now().isoformat(timespec="minutes"))
        controls["roles"]=[dict(id=r["id"],name=r["name"],active=r["active"]) for r in records["roles"]]
        files=[store.file(scope,ref[0]) for ref in inputs]
        answer,outputs=ai.reply(**settings,text=text,history=[dict(r) for r in reversed(history)],
                                memory="\n".join(m["text"] for m in records["memory"]),
                                files=files,usage=lambda *args:store.usage(scope,*args),
                                persona=profile_text,controls=controls if direct else None,previous=previous)
        if isinstance(answer,dict):
            if not direct:
                return "请直接发文字说明希望修改的内容。",[]
            action=answer["action"]
            if action.startswith("list_"):
                return listing(records,action[5:]),[]
            if action not in {"task","run_task","role","switch","drop-role","toggle","cancel","memory","forget"}:
                return "请直接发文字说明希望修改的内容。",[]
            return store.edit(scope,action,answer,epoch=item["epoch"]),[]
        return answer,outputs

    def clock(self):
        while not self.stop.wait(2):
            try:
                with self.store.db(True) as db:
                    scope=self.store.get(db,"binding").get("scope")
                    if not scope:
                        continue
                    item=profile.claim(db,scope,datetime.now())
                if item:
                    spawn(self.fire,item)
            except Exception:
                self._notice="定时任务未能读取，请检查本地存储。"

    def valid(self,item):
        if self.stop.is_set() or self.store.scope()!=item["scope"]:
            return False
        if datetime.now()-datetime.fromisoformat(item["when"])>profile.GRACE:
            return False
        with self.store.db() as db:
            return profile.current(db,item)

    def scheduled_reply(self,item,*,before_model=False):
        # Check both before billing and just before dispatch. A skipped occurrence
        # was already reserved by profile.claim and is never replayed.
        status=self.channel.state() if before_model else None
        with self.store.db(True) as db:
            binding=self.store.get(db,"binding")
            if binding.get("scope")!=item["scope"] or not profile.current(db,item) or self.stop.is_set():
                return
            reply=self.store.get(db,"reply")
            now=time.time()
            if (not isinstance(reply,dict) or not wechat.session_token(binding,reply.get("token"))
                    or not recent(reply.get("at"),now) or binding.get("resume",0)>now
                    or (before_model and (not status.get("bound") or status.get("status")!="connected"))):
                note=NO_SESSION if before_model else NO_WINDOW
                stamp=item["when"].replace("T"," ")
                self.store.add(db,item["scope"],-1,"assistant",stamp+" · "+note,[],state="interrupted")
                self._skip_message=note
                self._skipped_epoch=binding["epoch"]
                return
            return reply

    def fire(self,item):
        if not self.valid(item):
            return
        scope=item["scope"]
        text=item["text"]
        files=[]
        if item["mode"]=="run":
            if not self.scheduled_reply(item,before_model=True):
                return
            settings=self.store.config("api")
            try:
                if not settings:
                    raise ValueError()
                text,files=ai.reply(**settings,text=text,history=[],memory="",files=[],
                                     usage=lambda *args:self.store.usage(scope,*args))
            except Exception:
                text="定时查询没能完成，请检查模型配置或稍后重试。"
        if self.valid(item):
            reply=self.scheduled_reply(item)
            if reply:
                self.deliver(scope,-1,reply["token"],text,files,at=reply["at"])

