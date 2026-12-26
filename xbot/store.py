"""Windows user secrets and local conversations."""
import ctypes as ct
from contextlib import contextmanager
import json
import re
import secrets
import sqlite3
import time
from . import profile


class BindingChanged(ValueError):
    def __init__(self):
        super().__init__("微信绑定已变化，请刷新后重试。")


class Blob(ct.Structure):
    _fields_ = [("length",ct.c_uint32),("ptr",ct.c_void_p)]


def protect(raw, decrypt=False):
    buffer=ct.create_string_buffer(raw)
    src=Blob(len(raw),ct.addressof(buffer))
    dst=Blob()
    api=ct.windll.crypt32
    op=api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not op(ct.byref(src),None,None,None,None,1,ct.byref(dst)):
        raise ValueError("无法访问加密数据，请使用安装时的 Windows 账号。")
    try:
        return ct.string_at(dst.ptr,dst.length)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(dst.ptr))


SCHEMA="""
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT,scope TEXT,persona INTEGER,role TEXT,text TEXT,created REAL,mid TEXT UNIQUE,state TEXT);
CREATE INDEX IF NOT EXISTS timeline ON messages(scope,id);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT,scope TEXT,msg INTEGER REFERENCES messages(id) ON DELETE CASCADE,name TEXT,content BLOB);
CREATE INDEX IF NOT EXISTS attachments ON files(msg);
CREATE TABLE IF NOT EXISTS usage(scope TEXT,model TEXT,calls INTEGER,input INTEGER,output INTEGER,PRIMARY KEY(scope,model));
CREATE TABLE IF NOT EXISTS seen(mid TEXT PRIMARY KEY,arrival REAL);
"""


class Store:
    def __init__(self, path):
        self.path=path
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            profile.schema(db)
            db.execute("UPDATE messages SET state='interrupted' WHERE state='working'")
            db.execute("UPDATE messages SET state='unknown' WHERE state='sending'")
            if not self.get(db,"epoch"):
                # Adopt a pre-existing binding only if its authenticated owner is known.
                binding=self.get(db,"binding")
                epoch=secrets.token_hex(16)
                if binding:
                    self.put(db,"accounts",{binding["owner"]:binding["scope"]})
                    self.put(db,"binding",dict(binding,epoch=epoch))
                    self._retire(db,binding["scope"])
                self.put(db,"epoch",epoch)

    @contextmanager
    def db(self, write=False):
        con=sqlite3.connect(self.path,timeout=8)
        con.row_factory=sqlite3.Row
        try:
            con.execute("PRAGMA foreign_keys=ON")
            con.execute("PRAGMA secure_delete=ON")
            if write:
                con.execute("BEGIN IMMEDIATE")
            with con:
                yield con
        finally:
            con.close()

    @staticmethod
    def get(db,k):
        row=db.execute("SELECT v FROM settings WHERE k=?",(k,)).fetchone()
        return json.loads(protect(row[0],True)) if row else {}

    @staticmethod
    def put(db,k,obj):
        encoded=protect(json.dumps(obj,ensure_ascii=False).encode())
        db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",(k,encoded))

    def config(self,key):
        with self.db() as db:
            return self.get(db,key)

    def scope(self):
        return self.config("binding").get("scope","")

    def identity(self):
        with self.db() as db:
            db.execute("BEGIN")
            return self.get(db,"binding").get("scope",""), self.get(db,"epoch")

    def check(self,db,epoch):
        if self.get(db,"epoch")!=epoch:
            raise BindingChanged()

    @staticmethod
    def _retire(db,scope):
        db.execute("DELETE FROM settings WHERE k='reply' OR k GLOB 'ctx/*'")
        db.execute("UPDATE messages SET state='interrupted' WHERE scope=? AND state IN ('queued','working')",(scope,))
        db.execute("UPDATE messages SET state='unknown' WHERE scope=? AND state='sending'",(scope,))
        db.execute("UPDATE tasks SET active=0,revision=revision+1 WHERE scope=?",(scope,))

    def bind(self,binding):
        """A stable private namespace per confirmed owner, a fresh epoch per authorization."""
        with self.db(True) as db:
            old=self.get(db,"binding")
            if binding.get("epoch"):
                # Polling may advance a cursor, never resurrect a retired login.
                if any(binding.get(k)!=old.get(k) for k in ("epoch","scope","owner","bot","token","base")):
                    raise BindingChanged()
                self.put(db,"binding",binding)
                return binding
            if old:
                self._retire(db,old["scope"])
            epoch=secrets.token_hex(16)
            if binding:
                owner=binding["owner"]
                accounts=self.get(db,"accounts")
                scope=accounts.get(owner)
                if not scope:
                    scope=binding["scope"]
                    if not owner or not re.fullmatch("[0-9a-f]{32}",scope) or scope in accounts.values():
                        raise BindingChanged()
                    if not accounts:
                        for table in ("memories","roles","tasks"):
                            db.execute(f"UPDATE {table} SET scope=? WHERE scope='' ",(scope,))
                    accounts[owner]=scope
                    self.put(db,"accounts",accounts)
                binding=dict(binding,scope=scope,epoch=epoch)
            self.put(db,"epoch",epoch)
            self.put(db,"binding",binding)
            return binding

    def values(self,scope):
        with self.db() as db:
            return profile.lists(db,scope)

    def edit(self,scope,action,body,*,epoch):
        with self.db(True) as db:
            self.check(db,epoch)
            if self.get(db,"binding").get("scope","")!=scope:
                raise BindingChanged()
            if not scope and self.get(db,"accounts"):
                raise ValueError("请先扫码绑定微信，再管理该账号的资料。")
            if action=="delete":
                db.execute("DELETE FROM settings WHERE k IN (SELECT 'ctx/'||mid FROM messages WHERE id=? AND scope=?)",
                           (body["id"],scope))
                if not db.execute("DELETE FROM messages WHERE id=? AND scope=?",(body["id"],scope)).rowcount:
                    raise ValueError("这条记录不存在。")
                return "已删除。"
            return profile.edit(db,scope,action,body)

    def usage(self,scope,model,inp,out):
        with self.db(True) as db:
            db.execute("""INSERT INTO usage VALUES (?,?,1,?,?) ON CONFLICT(scope,model) DO UPDATE SET
                          calls=calls+1,input=input+excluded.input,output=output+excluded.output""",
                       (scope,model,inp,out))

    def add(self,db,scope,persona,role,text,files,mid=None,state="done"):
        rid=db.execute("INSERT INTO messages(scope,persona,role,text,created,mid,state) VALUES(?,?,?,?,?,?,?)",
                       (scope,persona,role,text,time.time(),mid,state)).lastrowid
        for name,data in files:
            name=re.sub(r'[\x00-\x1f<>:"/\\|?*]',"_",name)[:180] or "附件"
            db.execute("INSERT INTO files(scope,msg,name,content) VALUES(?,?,?,?)",(scope,rid,name,protect(data)))
        return rid

    def file(self,scope,i):
        with self.db() as db:
            row=db.execute("SELECT name,content FROM files WHERE id=? AND scope=?",(i,scope)).fetchone()
            if row:
                return row[0],protect(row[1],True)
            raise ValueError("附件已删除或不可访问。")

    def messages(self,scope,before=0,q=""):
        with self.db() as db:
            rows=db.execute("""SELECT id,role,text,created,state FROM messages m WHERE scope=? AND id<?
              AND (instr(lower(text),lower(?)) OR EXISTS(SELECT 1 FROM files f WHERE f.msg=m.id AND instr(lower(f.name),lower(?))))
              ORDER BY id DESC LIMIT 41""",(scope,before or 2**63-1,q,q)).fetchall()
            out=[]
            for row in reversed(rows[:40]):
                files=[dict(f) for f in db.execute("SELECT id,name FROM files WHERE msg=? AND scope=?",(row["id"],scope))]
                out.append(dict(row,files=files))
            return dict(items=out,more=len(rows)>40)

