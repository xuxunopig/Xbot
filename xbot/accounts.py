"""Independent local account slots. The first slot retains the original database."""
from pathlib import Path
import threading
import re

from .store import BindingChanged, Store
from .engine import Engine


class SlotStore(Store):
    def bind(self, binding):
        if not binding or binding.get("epoch"):
            return super().bind(binding)
        with self.registry.guard:
            for engine in self.registry.engines.values():
                if engine.store is not self and engine.store.config("binding").get("owner")==binding.get("owner"):
                    raise BindingChanged()
            return super().bind(binding)


def label(name):
    if not isinstance(name,str) or not 1<=len(name.strip())<=24 or not name.isprintable():
        raise ValueError("请输入 1 至 24 字的账号名称。")
    return name.strip()


class Accounts:
    def __init__(self, data, factory=Engine):
        self.guard=threading.RLock()
        self.data=Path(data)
        self.factory=factory
        self.engines={}
        self.running=False
        self.primary=self._engine("1")
        self.engines["1"]=self.primary
        self.names=self.primary.store.config("slots") or {"1":"微信 1"}
        for slot in self.names:
            if slot!="1":
                self.engines[slot]=self._engine(slot)

    def _engine(self,slot):
        if not re.fullmatch("[1-4]",slot):
            raise ValueError("账号不存在。")
        path=self.data/("xbot.sqlite3" if slot=="1" else f"account-{slot}.sqlite3")
        if path.is_symlink() or path.resolve().parent!=self.data.resolve():
            raise ValueError("账号路径无效。")
        store=SlotStore(path)
        store.registry=self
        return self.factory(store)

    def start(self):
        with self.guard:
            self.running=True
            for engine in self.engines.values():
                engine.start()

    def close(self):
        with self.guard:
            self.running=False
            engines=list(self.engines.values())
        for engine in engines:
            engine.close()

    def get(self,slot):
        with self.guard:
            if slot not in self.engines:
                raise BindingChanged()
            return self.engines[slot]

    def choices(self):
        with self.guard:
            entries=[(i,self.names[i],e) for i,e in self.engines.items()]
        return [dict(id=i,name=name,connected=e.channel.state().get("status")=="connected")
                for i,name,e in entries]

    def change(self,slot,epoch,name,*,add):
        with self.guard:
            if add and len(self.names)>=4:
                raise ValueError("最多同时管理 4 个微信账号。")
            name=label(name or f"微信 {len(self.names)+1}") if add else label(name)
            target=str(len(self.names)+1) if add else slot
            if any(n==name and k!=target for k,n in self.names.items()):
                raise ValueError("账号名称已使用，请换一个。")
            engine=self.get(slot)
            with engine.store.db() as db:
                engine.store.check(db,epoch)
            extra=self._engine(target) if add else None
            names={**self.names,target:name}
            with self.primary.store.db(True) as db:
                self.primary.store.put(db,"slots",names)
            self.names=names
            if add:
                self.engines[target]=extra
                if self.running:
                    extra.start()
            return dict(id=target,message="已添加，请配置模型并扫码。" if add else "已更新账号名称。")


def snapshot(store,scope,epoch,restore):
    """Local DPAPI snapshot, scoped to one owner, no QR login token or chat export."""
    tables=("roles","memories","tasks")
    keys=("api","profiles","budget")
    with store.db(True) as db:
        store.check(db,epoch)
        if not scope and store.get(db,"accounts"):
            raise ValueError("请先绑定原账号。")
        key="backup/"+scope
        if not restore:
            data={name:[dict(row) for row in db.execute(f"SELECT * FROM {name} WHERE scope=?",(scope,))]
                  for name in tables}
            store.put(db,key,dict(scope=scope,tables=data,settings={k:store.get(db,k) for k in keys}))
            return "已在本机加密备份模型配置、角色、记忆和提醒。"
        snap=store.get(db,key)
        if not snap or snap.get("scope")!=scope:
            raise ValueError("此账号还没有本机备份。")
        if db.execute("SELECT 1 FROM messages WHERE scope=? AND state IN ('queued','working','sending')",(scope,)).fetchone():
            raise ValueError("请在消息处理结束后恢复。")
        for name in reversed(tables):
            db.execute(f"DELETE FROM {name} WHERE scope=?",(scope,))
        for name in tables:
            fields=[row[1] for row in db.execute(f"PRAGMA table_info({name})")]
            columns=",".join('"'+field+'"' for field in fields)
            for row in snap["tables"][name]:
                if row["scope"]!=scope:
                    raise BindingChanged()
                if name=="tasks":
                    row["active"]=0
                    row["revision"]+=1
                db.execute(f'INSERT INTO {name} ({columns}) VALUES ({",".join("?" for _ in fields)})',
                           tuple(row[field] for field in fields))
        for k in keys:
            store.put(db,k,snap["settings"][k])
        return "已恢复设置。为防止重复发送，恢复的提醒已暂停，请按需启用。"

