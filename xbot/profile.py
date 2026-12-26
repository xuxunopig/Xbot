"""Account-scoped preferences, plain-text character import and local reminders.

The caller holds a write transaction while applying changes or claiming work.
No imported bytes are executed, rendered as HTML or retained as files.
"""
import base64
import calendar
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import PureWindowsPath
import re

DEFAULT_NAME = "智能助手"
MAX_CARD = 4 * 1024 * 1024
CADENCES = {"once": "单次", "daily": "每天", "weekdays": "周一至周五", "weekends": "周六及周日",
            "weekly": "每周", "monthly": "每月", "yearly": "每年"}
GRACE = timedelta(seconds=180)
MINUTE = timedelta(minutes=1)
ROLE_FIELDS = {
    "nickname": ("称呼", 48), "personality": ("性格", 500),
    "style": ("表达风格", 500), "background": ("角色背景", 2000),
    "memory": ("角色记忆", 1000),
}


def schema(db):
    # Use individual statements so we never commit the caller's transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS roles (
        id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, name TEXT NOT NULL,
        description TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0,
        UNIQUE(scope,name))""")
    db.execute("""CREATE TABLE IF NOT EXISTS memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, text TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, text TEXT NOT NULL,
        mode TEXT NOT NULL DEFAULT 'remind', "when" TEXT NOT NULL, repeat TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1,
        anchor_day INTEGER NOT NULL DEFAULT 0)""")
    db.execute("CREATE INDEX IF NOT EXISTS memories_by_scope ON memories(scope,id)")
    db.execute('CREATE INDEX IF NOT EXISTS tasks_due ON tasks(scope,active,"when",id)')
    cols = {r[1] for r in db.execute("PRAGMA table_info(roles)")}
    for key in ROLE_FIELDS:
        if key not in cols:
            db.execute(f"ALTER TABLE roles ADD COLUMN {key} TEXT NOT NULL DEFAULT ''")
    if "role_id" not in {r[1] for r in db.execute("PRAGMA table_info(memories)")}:
        db.execute("ALTER TABLE memories ADD COLUMN role_id INTEGER NOT NULL DEFAULT 0")


def lists(db, scope):
    def rows(sql):
        result = [dict(row) for row in db.execute(sql, (scope,))]
        for row in result:
            if "active" in row:
                row["active"] = bool(row["active"])
        return result

    roles = rows("SELECT id,name,description,active,nickname,personality,style,background,memory "
                 "FROM roles WHERE scope=? ORDER BY id")
    roles.insert(0, {"id": 0, "name": DEFAULT_NAME,
                     "description": "使用默认对话风格。",
                     "active": not any(role["active"] for role in roles), **dict.fromkeys(ROLE_FIELDS, "")})
    return {
        "roles": roles,
        "memory": rows("SELECT id,text,role_id FROM memories WHERE scope=? ORDER BY id"),
        "tasks": rows('SELECT id,text,mode,"when",repeat,active FROM tasks '
                      'WHERE scope=? ORDER BY active DESC,"when",id')
    }


def _text(value, label, maximum):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请填写" + label + "。")
    if "\0" in value:
        raise ValueError(label + "包含无效字符。")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError(label + "包含无法识别的文字。") from None
    value = value.strip()
    if len(value) > maximum:
        raise ValueError(f"{label}最多填写 {maximum} 个字。")
    return value


def _plain(value):
    if not isinstance(value, str):
        return ""
    # Read lines once, including for unclosed or very long fences.
    visible = []
    fence = None
    for line in value.splitlines():
        stripped = line.strip()
        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = None
        elif stripped.startswith(("\x60" * 3, "~~~")):
            fence = stripped[:3]
        else:
            visible.append(line)
    value = "\n".join(visible)
    value = re.sub(r"(?is)<(script|style|iframe|object)\b.*?(?:</\1\s*>|\Z)", "", value)
    value = re.sub(r"<[^<>\n]{1,512}>", "", value)
    value = value.replace("{{char}}", "角色").replace("{{user}}", "用户")
    return re.sub(r"\{\{[^{}]{1,2048}\}\}", "", value).strip()


def _markdown(source, filename):
    source = source.replace("\r\n", "\n").strip()
    intro = ""
    name = ""
    if source.startswith("---\n"):
        parts = re.split(r"(?m)^---[ \t]*$", source[4:], maxsplit=1)
        if len(parts) != 2:
            raise ValueError("角色文件开头的说明格式不完整。")
        front, rest = parts
        lines = front.splitlines()
        for index, line in enumerate(lines):
            key, sep, value = line.partition(":")
            if sep and key in ("name", "description"):
                value = value.strip().strip("'\"")
                if key == "name":
                    name = value
                elif re.fullmatch(r"[|>][+-]?(?:\s+#.*)?", value):
                    # Only the indented text block is data. Never load YAML tags,
                    # referenced files, plugin declarations or execution options.
                    block = []
                    for n in range(index + 1, len(lines)):
                        row = lines[n]
                        if row.strip() and not row[0].isspace():
                            break
                        block.append(row.strip())
                    intro = "\n".join(block).strip()
                    if value[0] == ">":
                        intro = re.sub(r"(?<!\n)\n(?!\n)", " ", intro)
                else:
                    intro = value
        source = rest.strip()
    heading = re.match(r"^#\s+([^\n]+)(?:\n|$)", source)
    if heading:
        name = name or heading[1].strip()
        source = source[heading.end():].strip()
    return _plain(name or filename.stem), _plain((intro + "\n" + source).strip())


def _character(card):
    if not isinstance(card, dict):
        raise ValueError
    data = card.get("data", card)
    if not isinstance(data, dict):
        raise ValueError
    fields = [
        ("description", "角色描述"), ("personality", "性格"),
        ("scenario", "背景"), ("first_mes", "开场白"), ("mes_example", "对话示例"),
    ]
    pieces = []
    for field, label in fields:
        value = _plain(data.get(field))
        if value:
            pieces.append(f"【{label}】\n{value}")
    return _plain(data.get("name")), "\n\n".join(pieces)


def _png_card(raw):
    from PIL import Image
    with Image.open(BytesIO(raw), formats=["PNG"]) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError
        # The card is in textual metadata. Never extract, save or display its image.
        image.verify()
    with Image.open(BytesIO(raw), formats=["PNG"]) as image:
        for key in ("ccv3", "chara"):
            value = image.text.get(key)
            if isinstance(value, str) and len(value) <= MAX_CARD:
                return base64.b64decode("".join(value.split()), validate=True).decode("utf-8-sig")
    raise ValueError


def _read_card(body):
    name = _text(body.get("name"), "文件名", 255)
    filename = PureWindowsPath(name)
    suffix = filename.suffix.lower()
    if suffix not in (".md", ".markdown", ".json", ".png"):
        raise ValueError("请选择 Markdown 文件或 JSON、PNG 角色卡。")
    data = body.get("data")
    if not isinstance(data, str) or not 0 < len(data) <= ((MAX_CARD + 2) // 3) * 4:
        raise ValueError("请选择不超过 4 MB 的角色文件。")
    try:
        raw = base64.b64decode(data, validate=True)
        if len(raw) > MAX_CARD:
            raise ValueError
        source = _png_card(raw) if suffix == ".png" else raw.decode("utf-8-sig")
        if suffix in (".md", ".markdown"):
            return _markdown(source, filename)
        return _character(json.loads(source))
    except Exception:
        # Decoders can include a fragment of the private uploaded content in errors.
        raise ValueError("无法读取角色内容，请检查文件格式和编码，PNG 需包含角色卡信息。") from None


def _record(db, scope, table, ident):
    row = db.execute(f"SELECT * FROM {table} WHERE scope=? AND id=?", (scope, ident)).fetchone()
    if row is None:
        raise ValueError("找不到这条记录，请刷新后再试。")
    return row


def _save_role(db, scope, ident, name, description, fields=None):
    name = _text(name, "角色名称", 48)
    description = _text(description, "角色描述", 12000)
    if "\n" in name or "\r" in name:
        raise ValueError("请用一行文字填写角色名称。")
    old = _record(db, scope, "roles", ident) if ident else None
    extra = []
    for key, (label, maximum) in ROLE_FIELDS.items():
        raw = (fields or {}).get(key, old[key] if old else "")
        extra.append(_text(raw, label, maximum) if raw != "" else "")
    roles = db.execute("SELECT id,name FROM roles WHERE scope=?", (scope,)).fetchall()
    if name == DEFAULT_NAME or any(n.casefold() == name.casefold() and i != ident for i, n in roles):
        raise ValueError("已有同名角色，请换个名称。")
    if ident:
        db.execute("UPDATE roles SET name=?,description=?,nickname=?,personality=?,style=?,background=?,memory=? "
                   "WHERE scope=? AND id=?", (name, description, *extra, scope, ident))
        return "角色已更新。"
    if len(roles) >= 50:
        raise ValueError("最多保留 50 个自定义角色，请先删除不再使用的角色。")
    db.execute("INSERT INTO roles(scope,name,description,nickname,personality,style,background,memory) "
               "VALUES(?,?,?,?,?,?,?,?)", (scope, name, description, *extra))
    return "角色已添加，点击“使用”即可切换。"


def _save_memory(db, scope, ident, value, role_id):
    value = _text(value, "记忆内容", 1000)
    old = _record(db, scope, "memories", ident) if ident else None
    if role_id is None:
        role_id = old["role_id"] if old else 0
    if type(role_id) is not int or not 0 <= role_id < 1 << 63:
        raise ValueError("请选择有效角色。")
    if role_id:
        _record(db, scope, "roles", role_id)
    count, total = db.execute(
        "SELECT count(*),coalesce(sum(length(text)),0) FROM memories WHERE scope=? AND id<>?",
        (scope, ident)).fetchone()
    if count >= 80 or total + len(value) > 4000:
        raise ValueError("记忆最多保存 80 条，合计 4000 字。请先精简已有内容。")
    if ident:
        db.execute("UPDATE memories SET text=?,role_id=? WHERE scope=? AND id=?", (value, role_id, scope, ident))
    else:
        db.execute("INSERT INTO memories(scope,text,role_id) VALUES(?,?,?)", (scope, value, role_id))
    return "记忆已保存。"


def _parse(value):
    try:
        moment = datetime.fromisoformat(value)
        if value != moment.isoformat(timespec="minutes") or moment.tzinfo is not None:
            raise ValueError
        return moment
    except (TypeError, ValueError):
        raise ValueError("请填写有效的本地日期和时间，精确到分钟。") from None


def _stamp(moment):
    return moment.isoformat(timespec="minutes")


def _first(start, minimum, cadence, anchor):
    """Jump directly to the first occurrence on or after minimum, without catch-up loops."""
    if cadence == "once":
        return start if start >= minimum else None
    if cadence == "yearly":
        for year in range(max(start.year, minimum.year), 10000):
            if start.month == 2 and start.day == 29 and not calendar.isleap(year):
                continue
            candidate = start.replace(year=year)
            if candidate >= minimum:
                return candidate
        raise ValueError("提醒的日期超出范围。")
    if cadence == "monthly":
        reference = max(minimum, start)
        year, month = reference.year, reference.month
        for _ in range(2):
            last = calendar.monthrange(year, month)[1]
            candidate = start.replace(year=year, month=month, day=min(last, anchor))
            if candidate >= reference:
                return candidate
            year, month = year + month // 12, month % 12 + 1
        raise ValueError("提醒的日期超出范围。")
    step = 7 if cadence == "weekly" else 1
    days = max(0, (minimum.date() - start.date()).days)
    candidate = start + timedelta(days=days // step * step)
    if candidate < minimum:
        candidate += timedelta(days=step)
    if cadence == "weekdays" and candidate.weekday() >= 5:
        candidate += timedelta(days=7 - candidate.weekday())
    if cadence == "weekends" and candidate.weekday() < 5:
        candidate += timedelta(days=5 - candidate.weekday())
    return candidate


# Only complete, literal reminder requests use this route. Queries and work to
# perform at a later time remain with the model's scheduling tool.
_NUM = r"[零一二三四五六七八九十两0-9]{1,3}"
_FIXED = re.compile(
    r"(?:(?:请|麻烦|帮我|安排|可以|能不能|你能)\s*){0,3}在?"
    rf"(?:(?P<delay>{_NUM}|半)(?P<unit>分钟|个?小时)(?:以后|之后|后)|"
    r"(?P<date>每个工作日|工作日(?:每天)?|每个周末|每周末|周末|每天|每日|每晚|每早|[今明后][天早晚]|"
    rf"每(?:周|星期)[一二三四五六日天]|每月{_NUM}[日号]|每年{_NUM}月{_NUM}[日号])\s*"
    rf"(?P<period>凌晨|早上|早晨|上午|中午|下午|傍晚|晚上)?\s*(?P<hour>{_NUM})\s*"
    rf"(?:[时点](?P<minute>半|{_NUM}分?)?|[:：](?P<mm>[0-5][0-9])))"
    r"\s*[，,]?\s*(?P<verb>提醒我|通知我|跟我说|对我说|给我发(?:一条(?:消息)?)?|发我|给我说)"
    r"\s*[:：]?\s*(?P<body>.{1,300}?)[。！!]*"
)


def _num(value):
    if value.isdecimal():
        return int(value)
    units = "零一二三四五六七八九"
    value = value.replace("两", "二")
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", value):
        left, right = value.split("十")
        return units.index(left or "一") * 10 + units.index(right or "零")
    if len(value) == 2 and value.startswith("零"):
        value = value[1:]
    if len(value) == 1:
        return units.index(value)
    raise ValueError


def _wall_time(fields, now):
    if fields["delay"]:
        if fields["delay"] == "半" and fields["unit"] == "分钟":
            raise ValueError
        minutes = 30 if fields["delay"] == "半" else _num(fields["delay"]) * (
            1 if fields["unit"] == "分钟" else 60)
        if minutes <= 0:
            raise ValueError
        # The local scheduler has minute precision. Avoid firing a relative alarm early.
        return (now + timedelta(minutes=minutes + bool(now.second or now.microsecond))), "once"
    date = fields["date"]
    period = fields["period"]
    hour = _num(fields["hour"])
    if date.endswith(("早", "晚")):
        if period:
            raise ValueError
        period = "晚上" if date.endswith("晚") else "早上"
    if period in ("下午", "晚上", "傍晚") or (period == "中午" and 1 <= hour <= 5):
        if hour < 12:
            hour += 12
    elif period == "凌晨" and hour == 12:
        hour = 0
    elif period and hour > 12:
        raise ValueError
    raw = fields["minute"] or fields["mm"] or "0"
    minute = 30 if raw == "半" else _num(raw.removesuffix("分"))
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if date[0] in "今明后":
        return start + timedelta(days="今明后".index(date[0])), "once"
    if date == "周末":
        return _first(start, now, "weekends", 0), "once"
    if date.endswith("周末"):
        return start, "weekends"
    if "工作日" in date:
        return start, "weekdays"
    if date.startswith(("每周", "每星期")):
        weekday = "一二三四五六日".index(date[-1].replace("天","日"))
        return start + timedelta(days=(weekday - start.weekday()) % 7), "weekly"
    if date.startswith("每月"):
        # Start with a real occurrence that preserves the requested day as the anchor.
        day = _num(date[2:-1])
        if not 1 <= day <= 31:
            raise ValueError
        while day > calendar.monthrange(start.year, start.month)[1]:
            start = start.replace(day=1) + timedelta(days=32)
        return start.replace(day=day), "monthly"
    if date.startswith("每年"):
        month, day = map(_num, date[2:-1].split("月"))
        year = start.year
        if (month, day) == (2, 29):
            while not calendar.isleap(year):
                year += 1
        return start.replace(year=year, month=month, day=day), "yearly"
    return start, "daily"


def local_fixed(text, now):
    """Parse a single direct reminder in the same local time as the management panel."""
    if len(text) > 420 or "\n" in text or "\r" in text:
        return
    fields = _FIXED.fullmatch(text.strip())
    if not fields:
        return
    content = fields["body"].strip()
    if content.endswith(("吗", "吗？", "吗?")) and text.startswith(("可以", "能不能", "你能")):
        content = content.rstrip("？?").removesuffix("吗").strip()
    literal = len(content) >= 2 and content[0] + content[-1] in ("“”", "「」", "『』", '""')
    if literal:
        content = content[1:-1].strip()
    if not content or re.search(r"天气|新闻|股价|行情|汇率|实时|查询|查一下|联网|生成|合成|搜索|执行|代码|"
                                r"法定|调休|节假日|如果|除非|然后|并且|再提醒|提醒我|[？?]|吗$|怎么|翻译|总结", content):
        return
    if fields["verb"] not in ("提醒我", "通知我") and not literal and not re.fullmatch(
            r"早安|早上好|晚安|生日快乐|午安|晚上好", content):
        return
    try:
        start, repeat = _wall_time(fields, now)
    except (ValueError, OverflowError):
        return
    return {"when": _stamp(start), "repeat": repeat, "mode": "remind", "text": content}


def _initial(moment, repeat, anchor):
    now = datetime.now().replace(second=0, microsecond=0)
    try:
        first = _first(moment, now, repeat, anchor)
    except (OverflowError, ValueError):
        raise ValueError("提醒的日期超出范围。") from None
    if first is None:
        raise ValueError("提醒时间已经过去，请选择新的时间。")
    return _stamp(first)


def _save_task(db, scope, ident, body, run):
    text = _text(body.get("text"), "提醒内容", 1500)
    repeat = body.get("repeat", "once")
    mode = "run" if run else body.get("mode", "remind")
    if mode not in ("run", "remind") or repeat not in CADENCES:
        raise ValueError("请选择有效的提醒方式和重复周期。")
    moment = _parse(body.get("when"))
    anchor = moment.day
    if ident:
        previous = _record(db, scope, "tasks", ident)
        if repeat == previous["repeat"] == "monthly" and body["when"] == previous["when"]:
            anchor = previous["anchor_day"] or anchor
    when = _initial(moment, repeat, anchor)
    if ident:
        db.execute('''UPDATE tasks SET text=?,mode=?,"when"=?,repeat=?,anchor_day=?,revision=revision+1
                      WHERE id=? AND scope=?''', (text, mode, when, repeat, anchor, ident, scope))
        return "提醒已更新。" if previous["active"] else "提醒已更新，启用后生效。"
    if db.execute("SELECT count(*) FROM tasks WHERE scope=?", (scope,)).fetchone()[0] >= 50:
        raise ValueError("最多保留 50 条提醒，请先删除不再需要的提醒。")
    db.execute('INSERT INTO tasks(scope,text,mode,"when",repeat,anchor_day) VALUES(?,?,?,?,?,?)',
               (scope, text, mode, when, repeat, anchor))
    return "提醒已添加。"+CADENCES[repeat]+"，"+when.replace("T", " ")+" · "+text[:100]


def edit(db, scope, action, body):
    if not isinstance(body, dict):
        raise ValueError("请检查提交的信息。")
    ident = body.get("id", 0)
    if type(ident) is not int or not 0 <= ident < (1 << 63):
        raise ValueError("请选择有效的记录。")
    if action == "switch":
        if ident:
            _record(db, scope, "roles", ident)
        db.execute("UPDATE roles SET active=(id=?) WHERE scope=?", (ident, scope))
        return "角色已切换。"
    if action == "import":
        return _save_role(db, scope, 0, *_read_card(body))
    if action == "role":
        return _save_role(db, scope, ident, body.get("name"), body.get("description"), body)
    if action == "memory":
        return _save_memory(db, scope, ident, body.get("text"), body.get("role_id"))
    if action in ("task", "run_task"):
        return _save_task(db, scope, ident, body, action == "run_task")
    if action == "toggle":
        row = _record(db, scope, "tasks", ident)
        active = body.get("active")
        if type(active) is not bool:
            raise ValueError("请选择启用或暂停。")
        when = row["when"]
        if active:
            moment = _parse(when)
            when = _initial(moment, row["repeat"], row["anchor_day"] or moment.day)
        db.execute('UPDATE tasks SET active=?,"when"=?,revision=revision+1 WHERE scope=? AND id=?',
                   (active, when, scope, ident))
        return "提醒已启用。" if active else "提醒已暂停。"
    if action in ("drop-role", "forget", "cancel"):
        table = {"drop-role": "roles", "forget": "memories", "cancel": "tasks"}[action]
        _record(db, scope, table, ident)
        if action == "drop-role" and db.execute(
                "SELECT 1 FROM memories WHERE scope=? AND role_id=?", (scope, ident)).fetchone():
            raise ValueError("请先在记忆页删除或转移这个角色的专属记忆。")
        db.execute(f"DELETE FROM {table} WHERE id=? AND scope=?", (ident, scope))
        return "已删除。"
    raise ValueError("不支持这项操作。")


def claim(db, scope, now):
    """Reserve a due occurrence by advancing its schedule before external I/O."""
    now = now.replace(tzinfo=None)
    rows = db.execute('''SELECT * FROM tasks WHERE scope=? AND active=1 AND "when"<=?
                         ORDER BY "when", id''', (scope, _stamp(now))).fetchall()
    for row in rows:
        start = _parse(row["when"])
        anchor = row["anchor_day"] or start.day
        try:
            occurrence = _first(start, now - GRACE, row["repeat"], anchor)
            after = _first(start, now.replace(second=0, microsecond=0) + MINUTE, row["repeat"], anchor)
        except (OverflowError, ValueError):
            occurrence, after = None, None
        changed = db.execute('''UPDATE tasks SET active=?,"when"=?,revision=revision+1
                                WHERE scope=? AND id=? AND revision=? AND active=1''',
                             (after is not None, _stamp(after or start), scope, row["id"], row["revision"]))
        if changed.rowcount and occurrence and occurrence <= now:
            return {**dict(row), "when": _stamp(occurrence), "revision": row["revision"] + 1}
    return None


def current(db, item):
    return db.execute("SELECT 1 FROM tasks WHERE scope=? AND id=? AND revision=?",
                      (item["scope"], item["id"], item["revision"])).fetchone() is not None

