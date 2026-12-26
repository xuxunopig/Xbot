"""Public, read-only time series inputs. No model-supplied URLs, headers or executable code."""
from dataclasses import dataclass
import csv
from datetime import date, datetime, timedelta, timezone
from io import StringIO
import json
import math
import re
import time
import httpx

from calendar import monthrange

LOCAL = timezone(timedelta(hours=8))


def require(value, message):
    if not value:
        raise ValueError(message)


@dataclass
class Series:
    start: date
    end: date
    source: str
    reference: str
    labels: list
    units: list
    rows: dict
    cadence: str
    notes: dict

    def validate(self):
        require(self.source and self.reference.startswith("https://"),"缺少可核对的数据来源")
        require(self.cadence in {"daily","sessions"},"数据频率不明确")
        require(1<=(self.end-self.start).days<=730,"日期区间异常")
        span=(self.end-self.start).days+1
        calendar=[self.start+timedelta(days=i) for i in range(span)]
        if self.cadence=="sessions":
            calendar=[d for d in calendar if d.weekday()<5]
        require(self.labels and len(self.units)==len(self.labels) and all(s.strip() for s in self.units),"无有效单位")
        required=len(calendar)
        actual=sum(d in self.rows for d in calendar)
        require(actual>=2 and required>0 and actual/required>=(.88 if self.cadence=="sessions" else 1),
                f"只核实到 {actual} 个日期，区间内有 {required} 个待核日期")
        require(self.start<=min(self.rows)<=max(self.rows)<=self.end,"超出日期区间")
        missing=0
        for d in calendar:
            missing=0 if d in self.rows else missing+1
            require(missing<3,"日期有连续缺口")
        for values in self.rows.values():
            require(len(values)==len(self.units) and all(math.isfinite(v) for v in values),"数据有空缺或非数值")
        self.rows=dict(sorted(self.rows.items()))
        return self

    def summary(self):
        return (f"{self.start} 至 {self.end}，{len(self.rows)} 个有效日期，"
                f"最后数据日 {max(self.rows)}。来源 {self.source} {self.reference}")

    def csv(self):
        text=StringIO()
        writer=csv.writer(text)
        writer.writerow(["日期",*[f"{n} ({u})" for n,u in zip(self.labels,self.units)],"备注"])
        for d,row in self.rows.items():
            writer.writerow([d,*row,self.notes.get(d,"")])
        return text.getvalue()


def fetch(endpoint, params):
    # Isolated transport. It cannot carry the model API's headers, proxy settings or cookies.
    with httpx.Client(trust_env=False,follow_redirects=False,timeout=9,headers={
            "User-Agent":"Xbot/1.0","Accept-Encoding":"identity"}) as c:
        with c.stream("GET",endpoint,params=params) as res:
            res.raise_for_status()
            stream=bytearray()
            deadline=time.monotonic()+12
            for block in res.iter_bytes(65536):
                stream.extend(block)
                require(len(stream)<=2500000 and time.monotonic()<deadline,"来源过大或超时")
            return stream.decode("utf-8-sig"), str(res.url)


def fx(src,start,end):
    pair=src["key"].upper()
    require(re.fullmatch("[A-Z]{3}/[A-Z]{3}",pair),"币种不明确")
    base,quote=pair.split("/")
    first=src["feed"]=="rates"
    require(base!=quote,"基础币与目标币相同")
    if first:
        raw,url=fetch("https://api.frankfurter.dev/v2/rates",
                      {"from":start,"to":end,"base":base,"quotes":quote})
        body=json.loads(raw)
    rows={}
    if first:
        for row in body:
            require(row["base"]==base and row["quote"]==quote,"报价方向与目标不符")
            d=date.fromisoformat(row["date"])
            rate=float(row["rate"])
            require(d not in rows and rate>0,"重复或无效报价")
            rows[d]=[rate]
    else:
        codes="+".join(sorted({base,quote}-{"EUR"}))
        raw,url=fetch(f"https://data-api.ecb.europa.eu/service/data/EXR/D.{codes}.EUR.SP00.A",
                      {"startPeriod":start,"endPeriod":end,"format":"csvdata"})
        basket={}
        for line in csv.DictReader(StringIO(raw)):
            require(line["CURRENCY_DENOM"]=="EUR" and line["FREQ"]=="D","报价基准不符")
            day=date.fromisoformat(line["TIME_PERIOD"])
            q=basket.setdefault(day,{"EUR":1.0})
            code=line["CURRENCY"]
            require(code not in q and float(line["OBS_VALUE"])>0,"重复或无效观测")
            q[code]=float(line["OBS_VALUE"])
        for day,q in basket.items():
            rows[day]=[q[quote]/q[base]]
    return Series(start,end,"Frankfurter · 综合参考汇率" if first else "ECB · 当日欧元参考价折算",url,
                  ["参考汇率"],[f"{quote} / 1 {base}"],rows,"daily" if first else "sessions",{})


WEATHER={0:"晴",1:"晴间多云",2:"多云",3:"阴",45:"雾",48:"雾凇",51:"小毛雨",53:"毛雨",55:"强毛雨",
         56:"冻毛雨",57:"冻毛雨",61:"小雨",63:"中雨",65:"大雨",66:"冻雨",67:"冻雨",71:"小雪",73:"中雪",
         75:"大雪",77:"雪粒",80:"阵雨",81:"阵雨",82:"强阵雨",85:"阵雪",86:"强阵雪",95:"雷雨",96:"雷雨冰雹",99:"雷雨冰雹"}


def daily(src,start,end):
    lat,lon,tz=[s.strip() for s in src["key"].split(",")]
    require(-90<=float(lat)<=90 and -180<=float(lon)<=180 and re.fullmatch(r"[A-Za-z_+/+-]{1,45}",tz),"位置不明确")
    titles={"temperature_2m_max":"最高温","temperature_2m_min":"最低温","temperature_2m_mean":"平均气温",
            "precipitation_sum":"降水量","wind_speed_10m_max":"最大风速","precipitation_probability_max":"降水概率"}
    fields=list(dict.fromkeys(f for f in src["fields"] if f!="weather_code"))
    require(1<=len(fields)<=3 and set(fields)<=titles.keys(),"缺少可核验的逐日指标")
    raw,url=fetch("https://api.open-meteo.com/v1/forecast",{
        "latitude":round(float(lat),3),"longitude":round(float(lon),3),"timezone":tz,
        "daily":",".join([*fields,"weather_code"]),"start_date":start,"end_date":end})
    data=json.loads(raw)
    body=data["daily"]
    require(abs(data["latitude"]-float(lat))<1 and abs(data["longitude"]-float(lon))<1,"预报位置不符")
    rows,notes={},{}
    for i,day in enumerate(body["time"]):
        d=date.fromisoformat(day)
        require(d not in rows,"重复的预报日期")
        rows[d]=[float(body[f][i]) for f in fields]
        notes[d]=WEATHER[body["weather_code"][i]]
        if "temperature_2m_min" in fields and "temperature_2m_max" in fields:
            require(body["temperature_2m_min"][i]<=body["temperature_2m_max"][i],"最高与最低温矛盾")
    return Series(start,end,"Open-Meteo · 重绘 · CC BY 4.0 · creativecommons.org/licenses/by/4.0/",url,[titles[k] for k in fields],
                  [data["daily_units"][f] for f in fields],rows,"daily",notes)


READERS = {"rates": fx, "ecb": fx, "forecast": daily}


class Unavailable(ValueError):
    """A public data series could not be verified."""


def period(goal, anchor):
    unit = goal["period"]
    count = goal["count"]
    if unit == "fixed":
        return date.fromisoformat(goal["start"]), date.fromisoformat(goal["end"])
    require(type(count) is int and 1 <= count <= 731, "时间跨度异常")
    if unit == "past_days":
        return anchor - timedelta(days=count - 1), anchor
    if unit == "future_days":
        return anchor, anchor + timedelta(days=count - 1)
    require(unit == "past_months" and count <= 24, "日期范围不明确")
    year, month = divmod(anchor.year * 12 + anchor.month - 1 - count, 12)
    day = min(anchor.day, monthrange(year, month + 1)[1])
    return date(year, month + 1, day), anchor


def collect(goal, anchor):
    try:
        start, end = period(goal, anchor)
    except (TypeError, ValueError, KeyError):
        raise Unavailable("请说明需要的起止日期。") from None
    if not 1 <= (end - start).days <= 730:
        raise Unavailable("需要连续 2 至 731 天的数据，请调整起止日期。")
    choices = [goal["feed"]]
    # Switching a data publisher never changes the pair, dates or quote direction.
    if goal["alternatives"] and choices[0] in {"rates", "ecb"}:
        choices.append("ecb" if choices[0] == "rates" else "rates")
    reason = "没有取得足够的可核实记录"
    for feed in choices:
        try:
            return READERS[feed]({**goal, "feed": feed}, start, end).validate()
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, httpx.HTTPError) as error:
            if type(error) is ValueError and str(error).startswith("只核实到"):
                reason = str(error)
    raise Unavailable(f"{start} 至 {end} {reason}，请核对日期、名称或提供原始数据。")
