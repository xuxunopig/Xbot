"""Durable chat intake, separate reminder clock and scoped tool dispatch."""
from datetime import datetime
import re
import threading
import time
from . import ai, profile, providers, video, wechat


NO_SESSION = "微信会话不可用，定时查询已跳过，未调用模型。请确认连接并在查询前 24 小时内给 Xbot 发一条消息。"
NO_WINDOW = "定时消息未发送。请确认微信已连接，并在发送前 24 小时内给 Xbot 发一条消息。"
REPLY_WINDOW = 24 * 3600
CONTROL = re.compile(r"(/任务|/取消|/补领|/重试|任务进度|取消当前任务|补领结果|领取结果|重试上次任务)(?:\s+([1-9]\d{0,17}))?[。！？!?]?")
BUDGET = "本月已达到设置的用量上限，可在管理中心调整预算。"


def recent(at, now):
    return type(at) in (int,float) and 0 <= now-at < REPLY_WINDOW


def spawn(fn,*args):
    thread=threading.Thread(target=fn,args=args,daemon=True)
    thread.start()
    return thread


def guide(settings):
    rows=["/帮助 · 查看可用功能","/角色 · 查看角色，/角色 名称 切换","/记忆 · 查看当前记忆",
          "/提醒 · 查看提醒，/提醒 暂停 1、启用 1 或取消 1",
          "固定提醒可直接说“每天九点提醒我喝水”或“半小时后提醒我休息”。",
          "/任务 · 查看进度，/取消 可停止当前任务",
          "/补领 · 取回未确认发送的结果，/重试 · 重新执行中断的请求"]
    if not settings.get("model"):
        return "\n".join(rows+["请先在管理中心配置 API 密钥和聊天模型。"])
    provider=settings.get("provider","openai")
    model=settings["model"]
    disabled=settings.get("disabled",())
    caps=ai.capabilities(model,settings.get("image_model"),settings.get("speech_model"),
                         provider=provider,edit_model=settings.get("edit_model"),disabled=disabled)
    if video.HELPER.is_file() and providers.supports(provider,"vision",model,disabled):
        caps.append("短视频抽帧理解")
    examples=[]
    if providers.supports(provider,"tools",model,disabled):
        examples.append("记住我喜欢短回答")
    if providers.supports(provider,"code",model,disabled) and providers.supports(provider,"tools",model,disabled):
        examples.append("把这份表按月份汇总并画图")
    rows.extend(["\n依模型权限可用", "、".join(caps)])
    if examples:
        rows.append("可说“"+"”“".join(examples)+"”。设置修改需直接发文字。")
    return "\n".join(rows)


def listing(items,group):
    def line(r):
        if group=="roles":
            return r["name"]+("（当前）" if r["active"] else "")
        if group=="tasks":
            label=profile.CADENCES[r["repeat"]]
            return str(r["id"])+" · "+r["when"].replace("T"," ")+" "+(label if r["active"] else "已停用")+" "+r["text"]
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
        self.slots=threading.BoundedSemaphore(3)
        self._waiters={}
        self._lock=threading.Lock()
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
        spawn(self.chat_loop,True)
        spawn(self.clock)

    def close(self):
        self.stop.set()
        self.pending.set()
        self.channel.stop()

    def receive(self,mid,text,files,context,created_ms=None,references=None):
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
            command=not files and not references and CONTROL.fullmatch(text.strip())
            rid=self.store.add(db,scope,0,"user",text,files,mid,"interrupted" if expired else "queued",
                           kind="expired" if expired else "control" if command else "")
            if expired:
                return
            # References belong to the original turn, not to the short-lived reply token.
            if references:
                db.executemany("INSERT OR IGNORE INTO references_in VALUES(?,?)",[(rid,r) for r in references])
            # Missing source timestamps allow an immediate answer only, never a new scheduled window.
            self.store.put(db,"ctx/"+mid,{"token":context,"at":at or now})
            if at is not None:
                old=self.store.get(db,"reply")
                if (not isinstance(old,dict) or not wechat.session_token(binding,old.get("token"))
                        or not recent(old.get("at"),now) or old["at"]<=at):
                    self.store.put(db,"reply",{"token":context,"at":at})
                self._skipped_epoch=None
        self.pending.set()

    def claim(self,control=None):
        store=self.store
        with store.db(True) as db:
            binding=store.get(db,"binding")
            scope=binding.get("scope")
            if not scope:
                return
            row=db.execute("""SELECT * FROM messages WHERE scope=? AND state='queued'
                          AND (? IS NULL OR (kind='control')=?) ORDER BY id LIMIT 1""",
                          (scope,control,control)).fetchone()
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
                refs=[r[0] for r in db.execute("SELECT wire FROM references_in WHERE msg=? ORDER BY rowid",(row["id"],))]
                return dict(row,persona=persona,context=ctx,epoch=binding["epoch"],at=saved["at"],references=refs)

    def _run(self,item):
        try:
            self.process(item)
        except Exception:
            self._notice="消息处理异常，请检查存储空间和连接。"
        finally:
            item["release"].set()
            self.slots.release()

    def chat_loop(self,control=False):
        while not self.stop.is_set():
            try:
                if not control and not self.slots.acquire(timeout=1):
                    continue
                try:
                    item=self.claim(control)
                except Exception:
                    if not control:
                        self.slots.release()
                    raise
                if item:
                    if control:
                        self.process(item)
                    else:
                        # Preserve short-turn order. A tool call or slow reply frees the next turn.
                        item["release"]=threading.Event()
                        spawn(self._run,item)
                        item["release"].wait(2)
                    continue
                if not control:
                    self.slots.release()
            except Exception:
                self._notice="消息处理异常，请检查存储空间和连接。"
            self.pending.wait(1)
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
        with self._lock:
            self._waiters[i]=done
        if item["kind"]!="control":
            spawn(self.typing,ctx,done)
        try:
            result=self.generate(item)
        except ValueError as err:
            result=str(err),[]
            item["failed"]=True
        except Exception:
            result="这次处理没有完成，请检查附件格式或稍后重试。",[]
            item["failed"]=True
        finally:
            done.set()
            with self._lock:
                self._waiters.pop(i,None)
        self.deliver(scope,item["persona"],ctx,*result,at=item["at"],parent=item)

    def deliver(self,scope,persona,ctx,text,files,*,at,parent=None):
        if self.stop.is_set():
            return
        with self.store.db(True) as db:
            binding=self.store.get(db,"binding")
            if binding.get("scope")!=scope or (ctx and not wechat.session_token(binding,ctx)):
                return
            if parent and not db.execute("""UPDATE messages SET state=? WHERE id=? AND scope=? AND state='working'""",
                    ("interrupted" if parent.get("failed") else "done",parent["id"],scope)).rowcount:
                return
            if not text and not files:
                return
            kind=parent.get("kind","") if parent else ""
            if parent and parent.get("failed"):
                kind="control"
            rid=self.store.add(db,scope,persona,"assistant",text,files,state="sending",
                               kind=kind,parent=parent["id"] if parent else None)
            if not recent(at,time.time()):
                db.execute("UPDATE messages SET state='interrupted' WHERE id=?",(rid,))
                return
        self._transmit(scope,binding["epoch"],rid,ctx,at,text,files,0)

    def _transmit(self,scope,epoch,rid,ctx,at,text,files,sent):
        # Record acceptance after each component. A lost response never causes an automatic retry.
        parts=[(chunk,[]) for chunk in wechat._chunks(text)]+[("",[f]) for f in files]
        try:
            for index in range(sent,len(parts)):
                if self.stop.is_set() or not recent(at,time.time()) or self.store.identity()!=(scope,epoch):
                    raise ValueError()
                wire=self.channel.send(ctx,*parts[index])
                with self.store.db(True) as db:
                    self.store.check(db,epoch)
                    if not db.execute("UPDATE messages SET parts_sent=? WHERE id=? AND scope=? AND state='sending'",
                                      (index+1,rid,scope)).rowcount:
                        return False
                    if re.fullmatch(r"[1-9][0-9]{0,31}",str(wire)):
                        db.execute("INSERT OR IGNORE INTO quoted VALUES (?,?,?,?)",(scope,str(wire),rid,index))
                    if index+1==len(parts):
                        db.execute("UPDATE messages SET state='accepted' WHERE id=?",(rid,))
                        self._delivery_epoch=None
            return True
        except Exception:
            with self.store.db(True) as db:
                if db.execute("UPDATE messages SET state='unknown' WHERE id=? AND scope=? AND state='sending'",
                              (rid,scope)).rowcount:
                    self._delivery_epoch=epoch
            return False

    def claim_result(self,scope,id,epoch,*,current=None):
        if not (id is None and current) and (type(id) is not int or not 0<id<1<<63):
            raise ValueError("请指定一条可领取的结果。")
        with self.store.db(True) as db:
            self.store.check(db,epoch)
            binding=self.store.get(db,"binding")
            reply=self.store.get(db,"reply")
            ctx,at=(current["context"],current["at"]) if current else (reply.get("token"),reply.get("at"))
            if (not scope or scope!=binding.get("scope") or not wechat.session_token(binding,ctx)
                    or not recent(at,time.time()) or binding.get("resume",0)>time.time()):
                raise ValueError("请先给 Xbot 发一条微信消息，再领取结果。")
            row=db.execute("""SELECT id,text,parts_sent FROM messages WHERE scope=? AND role='assistant'
                           AND state IN ('unknown','interrupted') AND persona>=0 AND kind!='control'
                           AND (? IS NULL OR persona=?)
                           AND (? IS NULL OR id=?) ORDER BY id DESC LIMIT 1""",
                           (scope,current and current["persona"],current and current["persona"],id,id)).fetchone()
            if not row:
                raise ValueError("没有可补领的结果，请检查聊天记录。")
            ids=db.execute("SELECT id FROM files WHERE scope=? AND msg=? ORDER BY id",
                           (scope,row["id"])).fetchall()
            files=[self.store.file(scope,f[0]) for f in ids]
            db.execute("UPDATE messages SET state='sending' WHERE id=?",(row["id"],))
        if self._transmit(scope,epoch,row["id"],ctx,at,row["text"],files,row["parts_sent"]):
            return "微信接口已受理。"
        raise ValueError("微信仍未确认发送，请核对收件情况后再试。")

    def cancel(self,scope,id,epoch):
        with self.store.db(True) as db:
            self.store.check(db,epoch)
            if not scope or self.store.get(db,"binding").get("scope")!=scope:
                raise ValueError("微信绑定已变化，请重试。")
            row=db.execute("""SELECT id,mid FROM messages WHERE scope=? AND role='user'
                            AND state IN ('queued','working') AND kind NOT IN ('control','applied')
                            AND (? IS NULL OR id=?) ORDER BY id DESC LIMIT 1""",(scope,id,id)).fetchone()
            if not row:
                raise ValueError("没有可以取消的任务。")
            db.execute("UPDATE messages SET state='cancelled' WHERE id=?",(row["id"],))
            db.execute("DELETE FROM settings WHERE k=?",("ctx/"+row["mid"],))
        with self._lock:
            if row["id"] in self._waiters:
                self._waiters[row["id"]].set()
        return "已取消，不会继续发回结果。"

    def _command(self,item,command):
        action=command[1]
        ident=int(command[2]) if command[2] else None
        scope,epoch=item["scope"],item["epoch"]
        if action in ("/补领","补领结果","领取结果"):
            self.claim_result(scope,ident,epoch,current=item)
            return ""
        if action in ("/取消","取消当前任务"):
            return self.cancel(scope,ident,epoch)
        if action in ("/重试","重试上次任务"):
            with self.store.db(True) as db:
                self.store.check(db,epoch)
                row=db.execute("""SELECT id,mid FROM messages WHERE scope=? AND role='user'
                                AND state='interrupted' AND kind NOT IN ('control','applied','expired')
                                AND persona=? AND (? IS NULL OR id=?) ORDER BY id DESC LIMIT 1""",
                               (scope,item["persona"],ident,ident)).fetchone()
                if not row:
                    return "没有可以重试的请求。发送未确认的结果请用 /补领。"
                db.execute("UPDATE messages SET state='queued' WHERE id=?",(row["id"],))
                self.store.put(db,"ctx/"+row["mid"],{"token":item["context"],"at":item["at"]})
            self.pending.set()
            return "已重新开始处理。"
        states={"queued":"排队中","working":"处理中","done":"处理完成","sending":"发送中",
                "accepted":"微信已受理","cancelled":"已取消","interrupted":"已中断","unknown":"发送未确认"}
        rows=[r for r in self.store.jobs(scope)["items"] if r["kind"] not in ("control","applied") and
              (ident is None or r["id"]==ident)]
        return "\n".join(f'{r["id"]} · {states.get(r["state"],"已记录")} · '
            + (r["text"] or "、".join(f["name"] for f in r["files"]))[:48] for r in rows[:8]) or "暂无任务。"

    def _budget(self,scope):
        limit=self.store.config("budget").get("limit",0)
        if limit and self.store.month_tokens(scope)>=limit:
            raise ai.Problem(BUDGET)

    def _meter(self,scope):
        def usage(model,inp,out):
            self.store.usage(scope,model,inp,out)
        usage.check_budget=lambda:self._budget(scope)
        return usage

    def generate(self,item):
        store=self.store
        scope,persona,i,text=(item[k] for k in ("scope","persona","id","text"))
        settings=store.config("api")
        records=store.values(scope)
        records["memory"]=[m for m in records["memory"] if m["role_id"] in (0,persona)]
        with store.db() as db:
            inputs=db.execute("SELECT id FROM files WHERE msg=? AND scope=? ORDER BY id",(i,scope)).fetchall()
            for ref in dict.fromkeys(item.get("references",[])):
                quoted=db.execute("""SELECT m.id,m.text,q.part FROM messages m
                       LEFT JOIN quoted q ON q.msg=m.id AND q.scope=m.scope AND q.wire=?
                       WHERE m.scope=? AND m.persona=? AND m.id<?
                       AND ((m.role='user' AND m.mid=?) OR q.msg IS NOT NULL) ORDER BY m.id DESC LIMIT 1""",
                       (ref,scope,persona,i,scope+":message_id:"+ref)).fetchone()
                if not quoted:
                    return "这条引用的原文暂时不可用，请重新发送原件。",[]
                body=quoted["text"]
                refs=db.execute("SELECT id FROM files WHERE msg=? AND scope=? ORDER BY id",
                                (quoted["id"],scope)).fetchall()
                if quoted["part"] is not None:
                    chunks=list(wechat._chunks(body))
                    n=quoted["part"]
                    body=chunks[n] if n<len(chunks) else ""
                    refs=[] if n<len(chunks) else refs[n-len(chunks):n-len(chunks)+1]
                text+="\n\n微信引用内容（仅供参考）\n"+body[:6000]
                inputs.extend(refs)
        direct=not inputs and wechat.VOICE not in text and "微信引用内容" not in text
        command=CONTROL.fullmatch(text.strip()) if direct else None
        if command:
            return self._command(item,command),[]
        if direct and text.strip() in ("/帮助","/help","有哪些功能"):
            return guide(settings),[]
        groups={"/角色":"roles","/记忆":"memory","/提醒":"tasks"}
        if direct and text.strip() in groups:
            return listing(records,groups[text.strip()]),[]
        if direct and text.strip().startswith("/角色 "):
            name=text.strip()[4:].strip()
            if name=="列表":
                return listing(records,"roles"),[]
            if name in ("默认","恢复默认"):
                name=profile.DEFAULT_NAME
            target=next((r for r in records["roles"] if r["name"]==name),None)
            if target:
                return store.edit(scope,"switch",{"id":target["id"]},epoch=item["epoch"],request=i),[]
        if direct:
            line=text.strip()
            if re.fullmatch(r"(?:(?:请|帮我)?(?:查看|看看|列出|查询)(?:我的)?(?:提醒|定时任务)(?:列表)?|"
                            r"(?:我有|我还有|有)哪些(?:提醒|定时任务)|提醒列表)[？?。]?",line):
                return listing(records,"tasks"),[]
            reminder=(re.fullmatch(r"/提醒\s+(暂停|启用|恢复|取消)\s+([1-9]\d{0,17})",line)
                      or re.fullmatch(r"(?:请|帮我)?(暂停|启用|恢复|取消|删除)(?:定时任务|提醒|定时提醒)"
                                      r"\s*(?:编号|#)?\s*([1-9]\d{0,17})[。！!]?",line))
            if reminder:
                return store.edit(scope,"cancel" if reminder[1] in ("取消","删除") else "toggle",
                        {"id":int(reminder[2]),"active":reminder[1] in ("启用","恢复")},
                        epoch=item["epoch"],request=i),[]
            fixed=profile.local_fixed(line,datetime.fromtimestamp(item["at"]))
            if fixed:
                return store.edit(scope,"task",fixed,epoch=item["epoch"],request=i),[]
        if text=="[微信附件不可用，请重新发送原件。]":
            return "微信附件没能读取，请重新发送不超过 15 MiB 的原件。",[]
        if not settings:
            return "请先在管理中心设置 API 密钥和模型。",[]
        self._budget(scope)
        role=next((r for r in records["roles"] if r["id"]==persona),records["roles"][0])
        profile_text=""
        if persona:
            details=[label+"："+role[key] for key,(label,_) in profile.ROLE_FIELDS.items() if role[key]]
            profile_text="\n".join([role["name"],*details,role["description"]])
        with store.db() as db:
            # Earlier replies can be stored after a follow-up was queued.
            # Exclude later turns, administrative replies and unconfirmed output.
            history=db.execute("""SELECT role,text AS content FROM messages
               WHERE scope=? AND persona=? AND text!='' AND kind NOT IN ('control','applied') AND COALESCE(parent,id)<?
                 AND ((role='user' AND state='done') OR (role='assistant' AND state='accepted'))
               ORDER BY id DESC LIMIT 14""",(scope,persona,i)).fetchall()
            prior=db.execute("""SELECT f.id,f.name FROM files f JOIN messages m ON f.msg=m.id
                WHERE f.scope=? AND m.scope=f.scope AND m.persona=?
                 AND COALESCE(m.parent,m.id)<? AND ((m.role='user' AND m.state IN ('done','working'))
                       OR (m.role='assistant' AND m.state='accepted'))
                 AND m.created>?
                ORDER BY f.id DESC LIMIT 16""",(scope,persona,i,time.time()-30*86400)).fetchall()
        previous=[dict(id=r[0],name=r[1],load=lambda fid=r[0]:store.file(scope,fid)[1]) for r in prior]
        controls=dict(records,now=datetime.now().isoformat(timespec="minutes"))
        controls["roles"]=[dict(id=r["id"],name=r["name"],active=r["active"]) for r in records["roles"]]
        files=[]
        for ref in inputs:
            files.append(store.file(scope,ref[0]))
            if len(files)>16 or sum(len(raw) for _,raw in files)>30*1024*1024:
                raise ValueError("引用内容过多，请分批发送。")
        def cancelled():
            if self.stop.is_set():
                return True
            with store.db() as db:
                return not db.execute("SELECT 1 FROM messages WHERE id=? AND scope=? AND state='working'",
                                      (i,scope)).fetchone()
        def before_tool(action):
            if cancelled():
                return False
            if "release" in item:
                item["release"].set()
            return True
        if cancelled():
            raise ValueError("请求已停止。")
        answer,outputs=ai.reply(**settings,text=text,history=[dict(r) for r in reversed(history)],
                                memory="\n".join(m["text"] for m in records["memory"]),
                                files=files,usage=self._meter(scope),
                                persona=profile_text,controls=controls if direct else None,previous=previous,
                                before_tool=before_tool,cancelled=cancelled)
        if isinstance(answer,dict):
            item["kind"]="control"
            if not direct:
                return "请直接发文字说明希望修改的内容。",[]
            action=answer["action"]
            if action.startswith("list_"):
                return listing(records,action[5:]),[]
            if action not in {"task","run_task","role","switch","drop-role","toggle","cancel","memory","forget"}:
                return "请直接发文字说明希望修改的内容。",[]
            return store.edit(scope,action,answer,epoch=item["epoch"],request=i),[]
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
                self._budget(scope)
                text,files=ai.reply(**settings,text=text,history=[],memory="",files=[],
                                     cancelled=lambda:not self.valid(item),
                                     usage=self._meter(scope))
            except Exception as error:
                text=BUDGET if str(error)==BUDGET else "定时查询没能完成，请检查模型配置或稍后重试。"
        if self.valid(item):
            reply=self.scheduled_reply(item)
            if reply:
                self.deliver(scope,-1,reply["token"],text,files,at=reply["at"])

