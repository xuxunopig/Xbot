"""Build in a new directory from a closed file list and hash-locked upstream archives."""
from pathlib import Path, PurePosixPath
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[1]
PYTHON="https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip"
PYHASH="9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
NSIS="https://downloads.sourceforge.net/project/nsis/NSIS%203/3.11/nsis-3.11.zip"
NSHASH="c7d27f780ddb6cffb4730138cd1591e841f4b7edb155856901cdf5f214394fa1"

MODULES="__init__ __main__ accounts ai configuration media providers engine ilink panel profile quality series_data series_plot store video wechat"
FILES=["xbot/"+name+".py" for name in MODULES.split()]
FILES += ["web/"+n for n in ("app.js","app.ico","index.html","icon.svg","style.css")]
FILES += ["notices/"+n+".txt" for n in (
    "certifi-MPL-2.0", "CPython", "idna-Unicode", "NSIS", "Pillow-credits", "qrcode-generator", "Tencent",
)]
FILES += ["LICENSE","THIRD_PARTY.md","requirements.txt"]


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def obtain(file,url,expected):
    if not file.is_file():
        with urllib.request.urlopen(url,timeout=90) as response:
            data=response.read()
        if hashlib.sha256(data).hexdigest()!=expected:
            raise RuntimeError("Unexpected archive: "+file.name)
        file.write_bytes(data)
    if sha(file)!=expected:
        raise RuntimeError("Archive digest mismatch: "+file.name)
    return file


def unpack(file,dest,wheel=False):
    with ZipFile(file) as z:
        for part in z.infolist():
            name=part.filename
            if part.is_dir():
                continue
            if ".." in PurePosixPath(name).parts or name.startswith("/") or any(c in name for c in '\\:$"\n\r'):
                raise ValueError(name)
            if wheel:
                if re.match(r"(?i)PIL/(?:ImageMath|_imagingmath|AvifImagePlugin|_avif)\.",name):
                    continue
                if name.endswith((".pth",".pyc",".exe")) or ".data/" in name:
                    raise ValueError(name)
            path=dest/name
            path.parent.mkdir(parents=True,exist_ok=True)
            with path.open("xb") as stream:
                stream.write(z.read(part))


def dependencies(cache,dest):
    for row in (ROOT/"requirements.txt").read_text("utf-8-sig").splitlines():
        if not row.strip():
            continue
        req,digest=row.strip().split(" --hash=sha256:")
        name,version=req.split("==")
        local=[p for p in cache.glob("*.whl") if p.name.lower().startswith(name.replace("-","_")+"-"+version+"-") and sha(p)==digest]
        if local:
            file=local[0]
        else:
            with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json",timeout=60) as response:
                release=json.load(response)
            entry=next(e for e in release["urls"] if e["digests"]["sha256"]==digest and not e["yanked"])
            if not re.fullmatch(r"[a-zA-Z0-9._+-]+\.whl",entry["filename"]):
                raise ValueError(name)
            file=obtain(cache/entry["filename"],entry["url"],digest)
        unpack(file,dest,True)


def build(out,cache):
    out.mkdir(parents=True,exist_ok=False)
    cache.mkdir(parents=True,exist_ok=True)
    area=out/"payload"
    for name in FILES:
        src=ROOT/name
        if not src.is_file() or src.resolve()!=src:
            raise ValueError(name)
        (area/name).parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(src,area/name)
    unpack(obtain(cache/"python.zip",PYTHON,PYHASH),area/"runtime")
    unpack(obtain(cache/"nsis.zip",NSIS,NSHASH),out/"compiler")
    dependencies(cache,area/"runtime/packages")
    (area/"runtime/python313._pth").write_text("python313.zip\n.\npackages\n..\n",encoding="ascii")
    subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-File",str(ROOT/"packaging/frames.ps1"),
                    str(area/"Frames.exe")],check=True)
    shutil.copyfile(ROOT/"packaging/setup.nsi",out/"setup.nsi")
    shutil.copyfile(ROOT/"packaging/maintenance.py",out/"maintenance.py")
    runtime=(area/"runtime/LICENSE.txt").read_text("utf8")
    first=runtime.index("Additional Conditions for this Windows binary build")
    end=runtime.index("file, or by other licenses as marked.", first)+len("file, or by other licenses as marked.")
    terms="\n\n".join((
        "Xbot 适用于本人扫码绑定的微信账号。使用模型和工具可能产生费用。请仅处理有权使用的内容。",
        "自有代码采用 MIT 许可。随附的 Microsoft 可分发代码仅限在 Microsoft 平台上使用。"
        "请保留版权、商标和专利声明，不得暗示 Microsoft 背书，或用于恶意、欺骗性或非法程序。"
        "再次分发时，须要求下游分发者及最终用户同意同等保护条款。"
        "点击同意即表示接受下列条件。其他组件许可见安装目录 THIRD_PARTY.md、notices 和 runtime。",
        runtime[first:end],(area/"LICENSE").read_text("utf8")))
    (out/"terms.txt").write_text(terms,encoding="utf-16")
    manifest={}
    dirs=set()
    put=[]
    remove=[]
    for file in sorted(area.rglob("*")):
        name=str(file.relative_to(area))
        if file.is_dir():
            dirs.add(name)
            continue
        if re.search(r"(?i)\.(?:sqlite3?|dpapi|key|pem\.bak|env|log|pdb)$",name):
            raise ValueError(name)
        folder=str(Path(name).parent)
        put.append('SetOutPath "$PLUGINSDIR\\payload\\'+folder+'"\nFile "payload\\'+name+'"')
        remove.append('Delete "$INSTDIR\\'+name+'"')
        manifest[name]=sha(file)
    for folder in sorted(dirs,key=lambda s:(-len(s),s)):
        remove.append('RMDir "$INSTDIR\\'+folder+'"')
    # A directory replaced by a junction must not redirect named uninstall
    # operations into an unrelated directory.
    guards=['!insertmacro VerifyDirectory "$INSTDIR"']
    guards.extend('!insertmacro VerifyDirectory "$INSTDIR\\'+n+'"' for n in sorted(dirs | {"Data"}))
    (out/"guards.nsh").write_text("\n".join(guards),encoding="utf-8-sig")
    # The uninstaller must never start an interpreter from the directory it
    # is about to remove. Include only the base runtime and trusted stop code.
    stop_files = {
        "runtime": "pythonw.exe python313.dll python3.dll python313.zip python313._pth "
                   "vcruntime140.dll vcruntime140_1.dll libffi-8.dll _ctypes.pyd "
                   "select.pyd _socket.pyd sqlite3.dll _sqlite3.pyd unicodedata.pyd",
        "xbot": "__init__.py __main__.py profile.py store.py",
    }
    stop=[]
    for folder,names in stop_files.items():
        stop.append('SetOutPath "$PLUGINSDIR\\payload\\'+folder+'"')
        for name in names.split():
            stop.append('File "payload\\'+folder+'\\'+name+'"')
    (out/"stop.nsh").write_text("\n".join(stop),encoding="utf-8-sig")
    for fn,lines in (("install",put),("uninstall",remove)):
        (out/(fn+".nsh")).write_text("\n".join(lines),encoding="utf-8-sig")
    (out/"manifest.json").write_text(json.dumps(manifest,indent=1),encoding="utf8")
    compiler=out/"compiler/nsis-3.11/makensis.exe"
    subprocess.run([str(compiler),"/INPUTCHARSET","UTF8","/V2","setup.nsi"],cwd=out,check=True)
    setup=out/"Xbot-Setup.exe"
    (out/"SHA256SUMS").write_text(sha(setup)+"  "+setup.name+"\n",encoding="ascii")
    print(setup,sha(setup))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path,help="new empty build path")
    parser.add_argument("--cache",type=Path,default=ROOT/".cache")
    args=parser.parse_args()
    build(args.output.resolve(),args.cache.resolve())

