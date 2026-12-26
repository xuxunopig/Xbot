"""Cross-account and credential tests. No live credentials, network or user data."""
import json
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime,timedelta
from pathlib import Path

from xbot import ai, configuration, providers
from xbot.accounts import Accounts, snapshot
from xbot.panel import Panel
from xbot.store import BindingChanged


@unittest.skipUnless(sys.platform=="win32","Windows DPAPI")
class AccountsTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory=Path(folder.name)
        self.group=Accounts(self.directory)
        self.addCleanup(self.group.close)
        self.store=self.group.primary.store
        self.epoch=self.store.identity()[1]
        self.one=secrets.token_hex(20)
        self.two=secrets.token_hex(20)

    def configure(self,provider="openai",key="",action="settings",**kw):
        return configuration.configure(self.store,action,dict(provider=provider,key=key,model="example",**kw),
                                       self.store.identity()[1])

    def test_presets_cannot_reuse_or_reroute_credentials(self):
        self.configure(key=self.one,image_model="create",edit_model="modify",budget=290)
        with patch.object(ai,"test") as check:
            with self.assertRaises(ValueError):
                self.configure("deepseek",action="test")
            with self.assertRaises(ValueError):
                self.configure(action="test",base_url="https://elsewhere.example.org/v1")
            check.assert_not_called()
        self.configure("deepseek",self.two)
        self.configure("openai")
        self.assertEqual(self.store.config("api")["key"],self.one)
        self.configure("deepseek")
        self.assertEqual(self.store.config("api")["key"],self.two)
        with Panel(self.group.primary,self.group) as panel:
            state=panel.state()
            self.assertEqual(state["profiles"]["openai"]["edit_model"],"modify")
            self.assertEqual(state["budget"],290)
            for token in (self.one,self.two):
                self.assertNotIn(token,json.dumps(state))
                self.assertNotIn(token.encode(),self.store.path.read_bytes())

    def test_compatible_credentials_bound_to_complete_api_root(self):
        base="https://gateway.example.org/public/v1"
        self.configure("compatible",self.one,base_url=base)
        with patch.object(providers.Provider,"models") as fetch:
            for url in ("https://other.example.org/public/v1",base.replace("public","other")):
                with self.assertRaises(ValueError):
                    self.configure("compatible",action="models",base_url=url)
            with self.assertRaises(ValueError):
                self.configure("responses",action="models",base_url=base)
            fetch.assert_not_called()
        self.configure("compatible",base_url=base+"/")
        self.assertEqual(self.store.config("api")["key"],self.one)
        with self.assertRaises(ValueError):
            self.configure("ollama",key=self.one)

    def test_four_slots_restart_and_binding_isolation(self):
        with Panel(self.group.primary,self.group) as panel:
            for index in range(2,5):
                ident=panel.post("","account-add",{"name":f"示例 {index}"},self.epoch)["id"]
                self.assertEqual(ident,str(index))
                self.assertFalse(panel.state(ident)["configured"])
            with self.assertRaises(ValueError):
                self.group.change("1",self.epoch,"多余",add=True)
            self.assertEqual(len(self.group.choices()),4)
            with self.assertRaises(BindingChanged):
                panel.post("","settings",{"key":self.one,"model":"sample"},self.epoch,"2")
        for i in range(1,5):
            store=self.group.get(str(i)).store
            scope=secrets.token_hex(16)
            store.bind(dict(scope=scope,owner="sample"+str(i)))
            epoch=store.identity()[1]
            configuration.configure(store,"settings",dict(model="chat"+str(i),key=secrets.token_hex(16)),epoch)
            store.edit(scope,"memory",{"text":"memory"+str(i)},epoch=epoch)
            with store.db(True) as db:
                store.add(db,scope,0,"user","test",[(f"{i}.txt",str(i).encode())])
        with self.assertRaises(BindingChanged):
            self.store.bind(dict(scope=secrets.token_hex(16),owner="sample2"))
        group=Accounts(self.directory)
        self.addCleanup(group.close)
        for i in range(1,5):
            store=group.get(str(i)).store
            self.assertEqual(store.config("api")["model"],"chat"+str(i))
            self.assertEqual(store.values(store.scope())["memory"][0]["text"],"memory"+str(i))
            self.assertEqual(store.file(store.scope(),1)[1],str(i).encode())
            foreign=group.get(str(i%4+1)).store.scope()
            with self.assertRaises(ValueError):
                store.file(foreign,1)

    def test_backup_restores_only_current_profile_tasks_paused(self):
        self.configure(key=self.one,budget=500)
        self.store.edit("","role",dict(name="读者",description="精简"),epoch=self.epoch)
        self.store.edit("","memory",dict(text="示例偏好",role_id=1),epoch=self.epoch)
        self.store.edit("","task",dict(text="阅读",when=(datetime.now()+timedelta(days=7)).strftime("%Y-%m-%dT%H:%M"),
                        repeat="weekly"),epoch=self.epoch)
        snapshot(self.store,"",self.epoch,False)
        self.store.bind(dict(owner="reader",scope=secrets.token_hex(16)))
        scope,epoch=self.store.identity()
        self.configure("deepseek",self.two)
        self.store.edit(scope,"forget",dict(id=1),epoch=epoch)
        snapshot(self.store,scope,epoch,True)
        self.assertEqual(self.store.config("api")["key"],self.one)
        self.assertEqual(self.store.values(scope)["memory"][0]["role_id"],1)
        self.assertFalse(self.store.values(scope)["tasks"][0]["active"])
        self.store.bind({})
        self.store.bind(dict(owner="second",scope=secrets.token_hex(16)))
        self.assertFalse(self.store.config("api"))
        with self.assertRaises(BindingChanged):
            snapshot(self.store,scope,epoch,True)
        self.configure("deepseek",self.two)
        self.store.bind(dict(owner="reader",scope=secrets.token_hex(16)))
        self.assertEqual(self.store.config("api")["key"],self.one)

    def test_model_list_can_restrict_but_not_grant_tools(self):
        base="https://gateway.example.org/v1"
        rows={"data":[{"id":"example","input_modalities":["text"],"supported_parameters":["temperature"]}]}
        with patch.object(providers.Provider,"_request",return_value=rows):
            self.configure("compatible",self.one,action="models",base_url=base)
        self.configure("compatible",self.one,base_url=base)
        config=self.store.config("api")
        self.assertEqual(set(config["disabled"]),{"vision","tools"})
        reply={"choices":[{"message":{"content":"OK"},"finish_reason":"stop"}]}
        with patch.object(providers.Provider,"_request",return_value=reply) as generate:
            self.assertEqual(ai.reply(**config,text="hi",files=[],history=[],memory="",usage=None,controls={"memory":[]})[0],"OK")
            self.assertNotIn("tools",generate.call_args.args[1])
        self.configure("compatible",self.two,base_url=base)
        self.assertEqual(self.store.config("api")["disabled"],[])

