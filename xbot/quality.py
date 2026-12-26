"""Read-only, bounded checks on outputs, before staging or automatic delivery."""
import hashlib
import io
import math
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

MAX_MEDIA = 15 * 1024 * 1024
OUTPUT_FORMATS = {"docx", "xlsx", "pptx", "pdf", "png", "jpg", "jpeg", "webp", "csv", "tsv", "txt", "md", "json"}


def clean_filename(value):
    # This is only a display name. Never interpret any path supplied by a tool.
    name = re.split(r"[/\\]", str(value))[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', "_", name).strip(" .")
    if len(name) > 110:
        name = name[-110:].strip(" .")
    if not name:
        raise Invalid("缺少文件名")
    if re.match(r"(?i)^(?:aux|con|nul|prn|com\d|lpt\d)(?:\.|$)", name):
        name = "_" + name
    return name


def image_mime(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class Invalid(ValueError):
    pass


def need(value, reason):
    if not value:
        raise Invalid(reason)


def raster(data):
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        need(0 < im.width*im.height <= 24000000,"图片像素范围异常")
        im.load()
        if im.mode=="RGBA":
            bg=Image.new("RGB",im.size,"white")
            bg.paste(im,mask=im.getchannel("A"))
            return bg
        return im.convert("RGB")


def thumbnail(data):
    im=raster(data)
    return im.size, im.resize((144,96))


def equivalent(a,b):
    from PIL import ImageChops,ImageStat
    (w,h),small=a
    (x,y),other=b
    if abs((w/h)/(x/y)-1)>.012:
        return False
    diff=ImageChops.difference(small,other)
    stats=ImageStat.Stat(diff)
    # Do not collapse similar same-size charts, nor variations sharing a background.
    if diff.getbbox() is None:
        return True
    return (min(w,x)*1.25<=max(w,x) and max(stats.mean)<0.7 and max(stats.rms)<3
            and max(v[1] for v in stats.extrema)<26)


def unique(files):
    result, seen, images=[],set(),{}
    for name,data in files:
        key=hashlib.sha256(data).digest()
        if key in seen:
            continue
        seen.add(key)
        if image_mime(data):
            try:
                thumb=thumbnail(data)
            except (OSError,ValueError,ImportError):
                thumb=None
            if thumb:
                match=next((idx for idx,other in images.items() if equivalent(thumb,other)),None)
                if match is not None:
                    old=result[match][0]
                    if thumb[0][0]>images[match][0][0]:
                        images[match]=thumb
                        result[match]=(old if name.startswith("cfile_") and not old.startswith("cfile_") else name,data)
                    elif old.startswith("cfile_") and not name.startswith("cfile_"):
                        result[match]=(name,result[match][1])
                    continue
                images[len(result)]=thumb
        result.append((name,data))
    return result


def workbook(data):
    import openpyxl
    book=openpyxl.load_workbook(io.BytesIO(data),read_only=True,data_only=False,keep_links=False)
    cached=openpyxl.load_workbook(io.BytesIO(data),read_only=True,data_only=True,keep_links=False)
    try:
        populated=0
        for sheet in book:
            # Iterate the stored cells, not an arbitrarily large declared rectangle.
            sheet.reset_dimensions()
            table={}
            values=cached[sheet.title]
            values.reset_dimensions()
            cells=0
            operations=0
            for row,row_values in zip(sheet.iter_rows(),values.iter_rows()):
                cells+=max(1,len(row))
                need(cells<500000,"工作表过大，无法完成核验")
                for cell,stored in zip(row,row_values):
                    if cell.value is None:
                        continue
                    populated+=1
                    need(cell.data_type!="e" and stored.data_type!="e","存在计算错误的单元格")
                    table[cell.coordinate]=(cell.value,stored.value)
            for address,(value,cached_value) in table.items():
                if not isinstance(value,str) or not value.startswith("="):
                    continue
                need(not re.search(r"#(?:REF!|DIV/0!|NAME\?|VALUE!|NUM!)",value,re.I),"公式中有错误引用")
                match=re.fullmatch(r"=(SUM|AVERAGE|MIN|MAX|COUNT)\(([A-Z]+)(\d+):\2(\d+)\)",value.upper().replace("$","").replace(" ",""))
                if not match:
                    continue
                op,col,lo,hi=match.groups()
                lo,hi=int(lo),int(hi)
                if lo>hi:
                    lo,hi=hi,lo
                need(not (re.fullmatch(col+r"\d+",address) and lo<=cell_row(address)<=hi),"合计公式包含循环引用")
                if hi-lo>50000 or cached_value is None:
                    continue
                operations += hi-lo+1
                need(operations <= 3000000, "公式引用范围过大，请分表计算")
                items=[table.get(col+str(i),(None,None)) for i in range(lo,hi+1)]
                if any(isinstance(x,str) and x.startswith("=") for x,_ in items):
                    continue
                nums=[x for x,_ in items if type(x) in (float,int)]
                if nums:
                    expected={"SUM":sum(nums),"AVERAGE":sum(nums)/len(nums),"MIN":min(nums),"MAX":max(nums),"COUNT":len(nums)}[op]
                    need(type(cached_value) in (int,float) and math.isclose(expected,cached_value,rel_tol=1e-7,abs_tol=1e-7),"公式缓存与重新计算不一致")
        need(populated,"工作簿没有数据")
    finally:
        book.close()
        cached.close()


def cell_row(address):
    return int(re.search(r"\d+$",address)[0])


def inspect(name,data):
    suffix=Path(name).suffix.lower()
    need(suffix[1:] in OUTPUT_FORMATS, "不支持此文件格式")
    need(0<len(data)<=MAX_MEDIA,"文件为空或超出大小限制")
    if suffix in {".png",".jpg",".jpeg",".webp"}:
        mime = image_mime(data)
        expected = "jpeg" if suffix == ".jpg" else suffix[1:]
        need(mime == "image/" + expected, "图片扩展名与格式不符")
        im=raster(data)
        need(im.getextrema()!=((255,255),)*3 and any(a!=b for a,b in im.getextrema()),"图片为空白")
    if suffix in {".csv",".tsv",".txt",".md",".json",".html",".xml"}:
        need(data.strip() and b"\x00" not in data[:500],"文本文件为空或格式异常")
        if suffix==".json":
            import json
            json.loads(data)
    if suffix==".pdf":
        need(data.startswith(b"%PDF-") and b"%%EOF" in data[-2048:] and b"startxref" in data[-2048:],"PDF 不完整")
        from pypdf import PdfReader
        pdf = PdfReader(io.BytesIO(data))
        need(not pdf.is_encrypted and 0 < len(pdf.pages) <= 500, "PDF 为空、页数异常或加密")
        need("/OpenAction" not in pdf.root_object or not isinstance(pdf.root_object["/OpenAction"], dict), "PDF 包含自动操作")
    if suffix not in {".xlsx",".pptx",".docx"}:
        return
    _office_structure(data,suffix)
    if suffix==".xlsx":
        workbook(data)


def _office_structure(data,suffix):
    with ZipFile(io.BytesIO(data)) as z:
        entries=z.infolist()
        need(0<len(entries)<=3000 and sum(i.file_size for i in entries)<=80000000,"压缩文件结构或体积异常")
        need(not z.testzip(),"压缩包校验失败")
        names=set(z.namelist())
        need(len(names) == len(entries), "文件内部路径重复")
        need(not any("vbaproject" in n.lower() or "/embeddings/" in n.lower() for n in names),
             "不支持包含宏或嵌入对象的文件")
        main={".docx":"word/document.xml",".pptx":"ppt/presentation.xml",".xlsx":"xl/workbook.xml"}[suffix]
        need({"[Content_Types].xml",main,"_rels/.rels"}<=names,"Office 文件缺少必要部分")
        units=0
        for entry in names:
            if entry.endswith((".xml",".rels")):
                raw=z.read(entry)
                need(b"<!DOCTYPE" not in raw.upper() and b"<!ENTITY" not in raw.upper(),"意外的 XML 声明")
                doc=ET.fromstring(raw)
                if entry=="word/document.xml" or re.fullmatch(r"ppt/slides/slide\d+\.xml",entry):
                    units+=1
                    need(any(n.tag.endswith("}t") and n.text and n.text.strip() or n.tag.endswith(("}blip","}chart","}pic")) for n in doc.iter()),"文档或幻灯片内容为空")
        if suffix!=".xlsx":
            need(units,"缺少正文或幻灯片")


def workbook_layout(data, *, verified=False):
    """Read the attachment, not a provider's spreadsheet preview. Never follow links."""
    import openpyxl
    try:
        if not verified:
            _office_structure(data,".xlsx")
        book=openpyxl.load_workbook(io.BytesIO(data),read_only=True,data_only=False,keep_links=False)
        result={}
        try:
            with ZipFile(io.BytesIO(data)) as archive:
                for sheet in book.worksheets:
                    # Read-only mode avoids instantiating all cells but omits panes
                    # and hyperlinks. Read those from the same validated OOXML part.
                    path=sheet._worksheet_path
                    folder,filename=path.rsplit("/",1)
                    rels=folder+"/_rels/"+filename+".rels"
                    targets={}
                    if rels in archive.namelist():
                        targets={item.get("Id"):item.get("Target") for item in ET.fromstring(archive.read(rels))
                                 if item.get("Type","").endswith("/hyperlink")}
                    xml=ET.fromstring(archive.read(path))
                    pane=xml.find(".//{*}pane")
                    frozen=""
                    if pane is not None and pane.get("state","").startswith("frozen"):
                        frozen=pane.get("topLeftCell","")
                        if not re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,6}",frozen):
                            frozen=""
                    links={}
                    for item in xml.iterfind(".//{*}hyperlink"):
                        rid=next((v for k,v in item.attrib.items() if k.endswith("}id")),None)
                        links[item.get("ref")]=(targets.get(rid),item.get("location"))
                    # The sample is only for comparing leading columns. It is never
                    # included in the model hint or in a failure diagnostic.
                    sheet.reset_dimensions()
                    top=list(sheet.iter_rows(max_row=6,max_col=128,values_only=True))
                    header=[str(v) if v is not None else "" for v in top[0]] if top else []
                    while header and not header[-1]:
                        header.pop()
                    result[sheet.title]=dict(header=header,frozen=frozen,links=links,
                                             sample=[row[0] for row in top[1:]],
                                             visible=sheet.sheet_state=="visible")
            return result
        finally:
            book.close()
    except Invalid:
        raise
    except Exception:
        raise Invalid("无法核对 Excel 原表结构，请确认文件未加密且能够正常打开") from None


def check_workbook_edit(source, files, goal):
    """Reject demonstrated shifts or broken preservation, not unrelated redesigns."""
    books=[raw for name,raw in files if name.lower().endswith(".xlsx")]
    if not source or len(books)!=1:
        return
    result=workbook_layout(books[0],verified=True)
    redesign=re.search(r"重制|重做|重建|重排|重新(?:制作|设计|排|整理)|另[做建]|新建|汇总表|透视表|"
                       r"rebuild|redesign|pivot|new (?:table|workbook)",goal,re.I)
    index_requested=re.search(r"(?:增加|添加|加上|补|插入|新增|保留|生成|设为|改成|放|创建|设置).{0,10}(?:序号|编号|索引|行号|index)|"
                              r"\b(?:add|insert|include|keep|create)\b.{0,30}\b(?:index|row numbers?)\b",goal,re.I)
    keep=re.search(r"(?:保留|保持|不动|不改|沿用).{0,8}(?:原表|原有表|原始表|原列|原有列|原始列|原格式|原布局|原结构)|"
                   r"原表.{0,8}不变|(?:keep|preserve).{0,16}(?:original|existing) (?:sheet|table|layout|columns)",goal,re.I)
    keep_links=re.search(r"(?:保留|保持|沿用|不改).{0,20}(?:链接|网址)|(?:keep|preserve).{0,30}(?:links|urls)",goal,re.I)
    for title,old in source.items():
        if not old["visible"]:
            continue
        new=result.get(title)
        if not new and len(source)==len(result)==1:
            new=next(iter(result.values()))
        if not new:
            continue
        before,after=old["header"],new["header"]
        if before and after and not (index_requested or redesign):
            shifted=before[:127]==after[1:1+min(127,len(before))]
            series=[v for v in new["sample"] if v is not None]
            numbered=len(series)>=2 and series in (list(range(len(series))),list(range(1,len(series)+1)))
            implicit=bool(re.fullmatch(r"index|level_0|unnamed:\s*0",after[0].strip(),re.I))
            if shifted and (implicit or (not after[0] and numbered)):
                raise Invalid("首列多出原表没有的索引，原列整体右移。请从原件重做，去掉额外索引并核对公式、链接和冻结位置")
            changing_layout=re.search(r"改名|重命名|表头|首行|标题|换列|移动|插入|删列|排序|调换|调整.{0,6}列|rename|reorder|insert",goal,re.I)
            if keep and not changing_layout:
                need(after[:len(before)]==before,"原表首行列名或顺序发生变化，请恢复未要求修改的原列")
                if old["frozen"] and not re.search(r"冻结|取消锁定|freeze",goal,re.I):
                    need(old["frozen"]==new["frozen"],"原表冻结位置已变化，请恢复至 "+old["frozen"])
        if keep_links:
            from collections import Counter
            missing=Counter(old["links"].values())-Counter(new["links"].values())
            need(not missing,"原表有可点击的超链接丢失或目标被改动，请恢复原链接而非只保留显示文字")


def verified(files, formats):
    files=unique(files)
    need(0 < len(formats) <= 6 and all(ext in OUTPUT_FORMATS for ext in formats), "请指定受支持的成品格式")
    needed=["jpg" if ext=="jpeg" else ext for ext in formats]
    given=[]
    # Prefer an explicit downloadable artifact over a generated inline preview.
    for name,data in sorted(files,key=lambda f:f[0].startswith("cfile_")):
        ext=Path(name).suffix.lower()[1:]
        key="jpg" if ext=="jpeg" else ext
        if key in needed:
            given.append((name,data))
            needed.remove(key)
    need(not needed,"缺少要求的成品 "+", ".join(needed))
    for name,data in given:
        try:
            inspect(name,data)
        except Invalid:
            raise
        except Exception as exc:
            raise Invalid("文件无法读取或内部结构损坏") from exc
    need(sum(len(data) for _, data in given) <= 32 * 1024 * 1024, "成品总大小超限")
    return given


def check_sources(files, sources):
    if not sources:
        return
    from urllib.parse import urlsplit
    domains={urlsplit(source).hostname for source in sources}
    domains={host.removeprefix("www.") for host in domains if host}
    for name,data in files:
        if not name.lower().endswith((".xlsx",".docx",".pptx")):
            continue
        with ZipFile(io.BytesIO(data)) as archive:
            matched=False
            for entry in archive.namelist():
                if not entry.endswith((".xml",".rels")):
                    continue
                raw=archive.read(entry).decode("utf8","replace")
                need(not re.search("用户提供的.{0,60}(?:资料|数据)|本表未另行联网|未进行联网",raw),"请只标原始发布机构和来源")
                if any(host in raw.lower() for host in domains):
                    matched=True
            need(matched,"缺少刚才查证过的原始网页链接")
