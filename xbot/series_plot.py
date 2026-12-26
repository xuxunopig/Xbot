"""Verified time series to one native high-resolution image, with no intermediate exports."""
import math
from datetime import datetime
from io import BytesIO

from os import environ
from pathlib import Path

from .quality import clean_filename
from .series_data import LOCAL


def font(size):
    from PIL import ImageFont
    fonts = Path(environ.get("WINDIR", "")) / "Fonts"
    names = ["msyh.ttc", "simhei.ttf", "simsun.ttc"]
    for name in names:
        candidate = fonts / name
        if candidate.is_absolute() and candidate.is_file():
            return ImageFont.truetype(str(candidate), size=size)
    raise ValueError("未找到中文字体，请先在 Windows 安装简体中文字体。")


def render(series, goal):
    from PIL import Image, ImageDraw
    series.validate()
    dates=list(series.rows)
    values=list(series.rows.values())
    n=len(dates)
    width=1620
    groups={}
    for i,unit in enumerate(series.units):
        groups.setdefault(unit,[]).append(i)
    height=1020+max(0,len(groups)-1)*355
    page=Image.new("RGB",(width,height),"white")
    draw=ImageDraw.Draw(page)
    ink="#122e44"
    quiet="#526b7e"
    colors=["#007e83","#c4512d","#4b62b6"]
    typefaces={size:font(size) for size in (21,23,25,28,30,34,38,44,48,54)}
    def label(x,y,text,size,color=ink,anchor="lm",limit=None,bold=False):
        text=" ".join(str(text).split())
        if limit:
            while size>21 and draw.textlength(text,font=typefaces[size])>limit:
                size=max(k for k in typefaces if k<size)
            if draw.textlength(text,font=typefaces[size])>limit:
                raise ValueError("图中文字过长")
        draw.text((x,y),text,font=typefaces[size],fill=color,anchor=anchor,stroke_width=int(bold),stroke_fill=color)
    title=goal.get("title") or series.labels[0]
    draw.rounded_rectangle((65,52,75,105),4,fill=colors[0])
    label(102,78,title,48,bold=True,limit=1380)
    label(68,155,f"{series.start:%Y.%m.%d}  —  {series.end:%Y.%m.%d}     ·     {n} 个有效日期",28,quiet)
    caption="预报至" if series.notes else "最后数据日"
    label(1554,155,f"{caption}   {dates[-1]:%Y.%m.%d}",25,quiet,"rm")
    draw.line((68,202,1552,202),fill="#d8e4ea",width=2)
    left,right=190,1505
    xs=[left+(right-left)*i/(n-1) for i in range(n)]
    top=330
    for index,(unit,cols) in enumerate(groups.items()):
        bottom=top+(470 if index==0 else 226)
        use_bars=goal.get("layout")=="bar" and len(cols)==1
        data=[[row[k] for row in values] for k in cols]
        hi=max(max(v) for v in data)
        lo=min(min(v) for v in data)
        if use_bars:
            lo=min(lo,0)
            hi=max(hi,0)
        span=hi-lo or max(.01,abs(hi)*.05)
        hi+=span*.15
        if not use_bars or lo<0:
            lo-=span*.15
        decimals=min(8,max(0,1-math.floor(math.log10(hi-lo))))
        if decimals==0 and hi-lo<30:
            decimals=1
        def number(x):
            return f"{x:,.{decimals}f}"
        def y(x):
            return bottom-(x-lo)/(hi-lo)*(bottom-top)
        def latest(x):
            digits=1 if unit=="°C" else max(5 if abs(x)<1 else 2,decimals)
            return f"{x:,.{digits}f}"
        count=5 if bottom-top>300 else 3
        for j in range(count+1):
            tick=lo+(hi-lo)*j/count
            yy=y(tick)
            draw.line((left-25,yy,right+25,yy),fill="#e2ebf0",width=2)
            label(left-46,yy,number(tick),23,quiet,"rm",132)
        label(68,top-68,unit,28,quiet,limit=385)
        for pos,(idx,curve) in enumerate(zip(cols,data)):
            color=colors[idx%3]
            x0=1536-(len(cols)-pos-1)*345
            desc=series.labels[idx] if series.notes else series.labels[idx]+"   "+latest(curve[-1])
            label(x0,top-68,desc,30,color,"rm",330,bold=True)
            if use_bars:
                w=min(47,(right-left)/n*.60)
                for x,z in zip(xs,curve):
                    start,end=sorted((y(0),y(z)))
                    draw.rounded_rectangle((x-w/2,start,x+w/2,end),radius=min(6,w/3),fill=color)
            else:
                points=[(x,y(v)) for x,v in zip(xs,curve)]
                draw.line(points,fill=color,width=6,joint="curve")
                if n<=60:
                    for x,yy in points:
                        draw.ellipse((x-6,yy-6,x+6,yy+6),fill=color)
                x,yy=points[-1]
                draw.ellipse((x-10,yy-10,x+10,yy+10),fill=color,outline="white",width=3)
                if n<=8 and len(data)<=2 and bottom-top>300:
                    for i,(x,yy) in enumerate(points):
                        above= len(data)==1 or curve[i]>=data[1-pos][i]
                        label(x,yy+(-29 if above else 29),number(curve[i]),25,color,"mm",115,True)
        top=bottom+129
    last=height-220
    k=min(n,8)
    for index in range(k):
        i=round(index*(n-1)/(k-1))
        label(xs[i],last+46,dates[i].strftime("%m/%d" if (series.end-series.start).days<360 else "%y/%m/%d"),25,quiet,"mm")
        if dates[i] in series.notes:
            label(xs[i],last+90,series.notes[dates[i]],25,ink,"mm",150)
    draw.rounded_rectangle((58,height-94,width-58,height-27),13,fill="#eff5f7")
    label(82,height-61,"来源   "+series.source,23,quiet,limit=940 if series.cadence=="daily" else 670)
    note="按来源有报价的日期排列，缺失日未补值" if series.cadence=="sessions" else "按日排列"
    label(width-82,height-61,note+"    ·    "+datetime.now(LOCAL).strftime("北京时间 %m/%d %H:%M 获取"),21,quiet,"rm",740)
    buf=BytesIO()
    page.save(buf,"PNG")
    return clean_filename(title[:56]+".png"),buf.getvalue()
