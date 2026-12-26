"""Per-account credential slots. A secret can only be reused at its own endpoint."""
import re
import hashlib
from . import ai, providers

FIELDS=("model","image_model","edit_model","speech_model","speed","reasoning","base_url")


def _available(store,db):
    profiles=store.get(db,"profiles")
    active=store.get(db,"api")
    if active:
        profiles[active.get("provider","openai")]=active
    return profiles


def summary(store,db):
    config=store.get(db,"api")
    def public(value):
        return {k:value.get(k,value.get("image_model","") if k=="edit_model" else "") for k in FIELDS}
    return dict(configured=bool(config),provider=config.get("provider","openai"),
                providers=providers.catalog(),budget=store.get(db,"budget").get("limit",0),
                profiles={kind:dict(public(row),configured=True) for kind,row in _available(store,db).items()},
                **public(config))


def configure(store,action,body,epoch):
    with store.db() as db:
        store.check(db,epoch)
        kind=body.get("provider") or store.get(db,"api").get("provider","openai")
        spec=next((spec for spec in providers.catalog() if spec["id"]==kind),None)
        if not spec:
            raise ValueError("请选择支持的接口。")
        old=_available(store,db).get(kind,{})
        limit=store.get(db,"budget").get("limit",0)
    base=(body.get("base_url") or "").strip()
    if spec["custom"]:
        base=providers.validate_base_url(base,kind)
    elif base and base.rstrip("/")!=spec["base_url"].rstrip("/"):
        raise ValueError("预设服务地址不可更改，请另选自定义接口并重新输入密钥。")
    else:
        base=spec["base_url"]
    key=(body.get("key") or "").strip()
    if kind=="ollama":
        if key:
            raise ValueError("本机 Ollama 不接收 API 密钥。")
    else:
        if not key:
            if old and old.get("base_url",spec["base_url"]).rstrip("/")!=base.rstrip("/"):
                raise ValueError("API 地址已改变，请重新输入该地址的密钥。")
            key=old.get("key","")
        if not re.fullmatch(r"[!-~]{1,1024}",key):
            raise ValueError("请填写当前供应商的 API 密钥。")
    if key and len(key)>=6 and key in base:
        raise ValueError("API 地址中不能包含密钥。")
    stamp=hashlib.sha256("\n".join((kind,base,key)).encode()).hexdigest()
    same=old if old.get("base_url",spec["base_url"]).rstrip("/")==base.rstrip("/") else {}
    options={k:(body.get(k,same.get(k)) or "").strip() for k in ("reasoning","speed")}
    for k,value in options.items():
        if value and value not in spec[k]:
            raise ValueError("该接口不支持此推理强度或服务速度。")
    if action=="models":
        with providers.Provider(kind,base,key) as api:
            result=api.models()
            with store.db(True) as db:
                store.check(db,epoch)
                store.put(db,"features/"+kind,dict(stamp=stamp,disabled=api.exclusions))
        # Never reflect credentials returned as a model name by an endpoint.
        return {"models":[m for m in result if isinstance(m,str) and key!=m and
                          not (len(key)>5 and key in m) and valid_model(m)][:1500]}
    models={k:(body.get(k,same.get(k)) or "").strip() for k in ("model","image_model","speech_model","edit_model")}
    if "edit_model" not in body and "edit_model" not in same:
        models["edit_model"]=models["image_model"]
    if not models["model"] or any(m and not valid_model(m) for m in models.values()):
        raise ValueError("请检查模型名称。")
    if key and any(m==key or (len(key)>10 and key in m) for m in models.values()):
        raise ValueError("请勿把密钥填入模型名称。")
    if action=="test":
        extra={} if kind=="openai" and not any(options.values()) else dict(provider=kind,base_url=base,**options)
        return {"message":ai.test(key,models["model"],**extra)}
    for field,cap in (("image_model","image"),("edit_model","edit"),("speech_model","speech")):
        if models[field] and not providers.supports(kind,cap,models[field]):
            raise ValueError("此接口不支持所选的图片或转写功能，请检查可选模型。")
    limit=body.get("budget",limit)
    if type(limit) is not int or not 0<=limit<=10**12:
        raise ValueError("每月用量上限应为非负整数。")
    facts=store.config("features/"+kind)
    disabled=facts.get("disabled",{}).get(models["model"],[]) if facts.get("stamp")==stamp else []
    current=dict(models,**options,key=key,provider=kind,base_url=base,disabled=disabled)
    with store.db(True) as db:
        store.check(db,epoch)
        profiles=_available(store,db)
        profiles[kind]=current
        store.put(db,"profiles",profiles)
        store.put(db,"api",current)
        store.put(db,"budget",{"limit":limit})
    return {"message":"已保存，下条消息使用新设置。"}


def valid_model(name):
    return re.fullmatch(r"[-a-zA-Z0-9_:.+/]{1,160}",name) and ".." not in name and not name.startswith("/")

