"""Public resources the user explicitly supplied. Never share model credentials."""
from html.parser import HTMLParser
from io import BytesIO
import re
import time
from urllib.parse import urlsplit, urljoin, unquote_plus, unquote
import httpx

from . import providers, quality, video

_MAX_PAGE = 1024 * 1024
_SIZE = "文件过大、传输不完整或读取超时，请改发较小文件。"
_PUBLIC = "请使用不含登录信息、签名或密钥的公开 HTTPS 链接。"
_TEXT = {"text/html", "text/plain", "text/markdown", "text/csv", "text/tab-separated-values", "application/json"}
_MEDIA = re.compile(r"(?i)\.(?:mp4|mov|webm|mp3|wav|png|jpe?g|gif|webp)(?:[?#]|$)")


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip=0
        self.parts=[]
        self.links=set()

    def handle_starttag(self,tag,attrs):
        if tag in ("script","style","noscript","template","svg"):
            self.skip+=1
        if self.skip or len(self.links) > 128:
            return
        fields=dict(attrs)
        if tag in ("video","audio","img","source"):
            value=fields.get("src")
        elif tag=="a" and _MEDIA.search(fields.get("href") or ""):
            value=fields["href"]
        elif tag=="meta" and fields.get("property") in ("og:audio","og:video","og:image"):
            value=fields.get("content")
        else:
            return
        if value and len(value)<=2048:
            self.links.add(value.strip())

    def handle_endtag(self,tag):
        if tag in ("script","style","noscript","template","svg") and self.skip:
            self.skip-=1

    def handle_data(self,content):
        if not self.skip and content.strip():
            self.parts.append(content.strip())


def _url(text):
    urls=re.findall(r"""https?://[^\s<>"'“”‘’，。；、！【】（）「」]+""",text,re.I)
    if len(urls)!=1:
        raise ValueError("请提供一个无需登录的公开 HTTPS 直链。")
    link=urls[0].rstrip(".,;!)")
    return _validate(link)


def _validate(link):
    try:
        parsed=urlsplit(link)
        port=parsed.port
    except ValueError:
        raise ValueError(_PUBLIC) from None
    decoded=unquote_plus(unquote_plus(link))
    if (parsed.scheme!="https" or port not in (443,None) or len(link)>2048
            or parsed.username is not None or not parsed.hostname or any(c.isspace() for c in link)
            or re.search(r"[\x00-\x1f\\\x7f]",decoded)
            or re.search(r"(?i)(?:token|signature|password|session|api.?key|cookie|secret|access.key|"
                         r"authorization|credential|[?&;](?:sig|auth|key|code|jwt|policy|expires))\s*=",decoded)):
        raise ValueError(_PUBLIC)
    providers.validate_base_url("https://"+parsed.netloc)
    return link.split("#",1)[0]


def _file_url(link):
    """Only rewrite a user-supplied GitHub file URL, never a page's outbound links."""
    parsed=urlsplit(link)
    if parsed.hostname!="github.com":
        return link
    match=re.fullmatch(r"/([a-zA-Z0-9-]+)/([a-zA-Z0-9._-]+)/(?:blob|raw)/([^/]+)/(.+)",parsed.path)
    if not match:
        return link
    if parsed.query not in ("","raw=true","raw=1") or any(
            unquote(part) in ("",".","..") or "/" in unquote(part) or "%" in unquote(part)
            for part in parsed.path[1:].split("/")):
        raise ValueError(_PUBLIC)
    return _validate("https://raw.githubusercontent.com/"+"/".join(match.groups()))


def _read(link,limit,deadline):
    try:
        link=_validate(link)
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise ValueError(_SIZE)
        with httpx.Client(trust_env=False,follow_redirects=False,timeout=min(12,remaining),
                          transport=providers.public_transport(),headers={"Accept-Encoding":"identity"}) as client:
            with client.stream("GET",link) as response:
                if response.status_code!=200 or response.headers.get("content-encoding","identity")!="identity":
                    raise ValueError("该链接不能直接读取，请提供公开原始文件或上传附件。")
                mime=response.headers.get("content-type","").split(";")[0].strip().lower()
                if mime in _TEXT:
                    limit=min(limit,_MAX_PAGE)
                length=response.headers.get("content-length")
                if length is not None and (not re.fullmatch(r"\d{1,12}",length) or int(length)>limit):
                    raise ValueError(_SIZE)
                content=bytearray()
                for chunk in response.iter_bytes(65536):
                    if len(content)+len(chunk)>limit or time.monotonic()>deadline:
                        raise ValueError(_SIZE)
                    content.extend(chunk)
                if not content or (length is not None and int(length)!=len(content)):
                    raise ValueError(_SIZE)
                return mime,bytes(content)
    except (httpx.HTTPError, OSError):
        raise ValueError("暂时无法读取该公开链接，请确认地址或上传原文件。") from None


def page(text):
    link=_url(text)
    mime,data=_read(_file_url(link),_MAX_PAGE,time.monotonic()+32)
    if mime not in _TEXT or b"\0" in data:
        raise ValueError("链接未返回可读的文本页面。")
    article=data.decode("utf-8-sig",errors="replace")
    if mime=="text/html":
        parser=Text()
        parser.feed(article)
        parser.close()
        article="\n".join(parser.parts)
    if not article.strip():
        raise ValueError("页面没有可读的正文。")
    return article[:24000],link


def _embedded(link,data):
    parser=Text()
    parser.feed(data.decode("utf-8-sig",errors="replace"))
    parser.close()
    matches=set()
    if len(parser.links)<=128:
        for value in parser.links:
            try:
                candidate=_validate(urljoin(link,value))
            except ValueError:
                continue
            if candidate!=link and urlsplit(candidate).hostname==urlsplit(link).hostname:
                matches.add(candidate)
    if len(matches)!=1:
        raise ValueError("页面没有唯一可确认的同站媒体。请发送有权使用的原始文件链接。")
    return matches.pop()


def download(text):
    deadline=time.monotonic()+32
    link=_file_url(_url(text))
    mime,data=_read(link,quality.MAX_MEDIA,deadline)
    if mime=="text/html":
        link=_embedded(link,data)
        mime,data=_read(link,quality.MAX_MEDIA,deadline)
    if urlsplit(link).hostname=="raw.githubusercontent.com":
        name=quality.clean_filename(unquote(urlsplit(link).path.rsplit("/",1)[-1]))
        if mime in _TEXT-{"text/html"} and re.search(r"(?i)\.(?:txt|md|csv|tsv|json)$",name):
            if b"\0" in data or data.startswith(b"version https://git-lfs.github.com/"):
                raise ValueError("未读取到可用的文本文件。")
            return name,data
    suffix=None
    if len(data)>=16 and data[4:8]==b"ftyp" and mime in {"video/mp4","video/quicktime"}:
        video._check_container(data)
        suffix="mp4" if mime=="video/mp4" else "mov"
    elif mime=="video/webm" and data.startswith(b"\x1aE\xdf\xa3") and b"webm" in data[:256]:
        suffix="webm"
    elif mime=="audio/mpeg" and len(data)>16 and data.startswith((b"ID3",b"\xff\xfb",b"\xff\xf3",b"\xff\xf2")):
        suffix="mp3"
    elif mime in ("audio/wav","audio/x-wav") and len(data)>44 and data[:4]==b"RIFF" and data[8:12]==b"WAVE":
        suffix="wav"
    elif mime in {"image/png","image/webp","image/jpeg","image/gif"}:
        from PIL import Image
        try:
            with Image.open(BytesIO(data),formats=["PNG","WEBP","JPEG","GIF"]) as image:
                if image.width*image.height<=24000000 and Image.MIME.get(image.format)==mime:
                    image.verify()
                    suffix={"PNG":"png","WEBP":"webp","JPEG":"jpg","GIF":"gif"}[image.format]
        except (Image.DecompressionBombError, SyntaxError, OSError, ValueError):
            pass
    if not suffix:
        raise ValueError("未找到可验证的媒体直链。请提供已获授权的原始音视频或图片链接。")
    return "媒体."+suffix,data

