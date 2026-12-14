"""
ห้องข่าว AI (ทอง XAUUSD + หุ้นสหรัฐ + หุ้นไทย) — ดึงข่าว -> กรอง/ตัดซ้ำ (ไม่ใช้ AI) -> AI วิเคราะห์เฉพาะข่าวสำคัญ -> Discord

หลักประหยัดเครดิต:
  1) ดึง RSS ทุก 2 นาที ไม่เสียค่า AI
  2) ตัดข่าวซ้ำด้วยลิงก์ + หัวข่าวที่คล้ายกัน (ข่าวเดียวกันจากหลายสำนัก)
  3) ให้คะแนนข่าวด้วยคีย์เวิร์ด เรียก AI เฉพาะข่าวที่คะแนนถึงเกณฑ์
  4) จำกัดจำนวนโพสต์ต่อชั่วโมง จำนวนครั้งที่เรียก AI ต่อวัน และงบ USD ต่อวัน

วิธีใช้:
  python news_room.py              # วนทำงานทุก POLL_SECONDS
  python news_room.py --once       # รันรอบเดียว (สำหรับ cron / Task Scheduler / GitHub Actions)
  python news_room.py --dry-run    # วิเคราะห์จริงแต่พิมพ์ออกจอ ไม่โพสต์ Discord
  python news_room.py --test-webhook
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

try:  # โหลดไฟล์ .env ถ้ามี python-dotenv
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).with_name(".env"))
except ImportError:
    pass

# ----------------------------------------------------------------------------
# ตั้งค่า (แก้ในไฟล์ .env)
# ----------------------------------------------------------------------------
def env(name: str, default: str) -> str:
    return os.getenv(name, default).strip()


WEBHOOK_URL = env("DISCORD_WEBHOOK_URL", "")
MODEL = env("AI_MODEL", "claude-opus-5-5")
EFFORT = env("AI_EFFORT", "low")
POLL_SECONDS = int(env("POLL_SECONDS", "120"))
MIN_SCORE = int(env("MIN_SCORE", "7"))              # คะแนนขั้นต่ำก่อนส่งให้ AI
MAX_AGE_MIN = int(env("MAX_AGE_MIN", "90"))         # ข่าวเก่ากว่านี้ไม่วิเคราะห์
MAX_POSTS_PER_HOUR = int(env("MAX_POSTS_PER_HOUR", "1"))
MAX_POSTS_PER_DAY = int(env("MAX_POSTS_PER_DAY", "5"))
HIGH_ONLY_SLOTS = int(env("HIGH_ONLY_SLOTS", "2"))     # โควตาท้ายวันที่เก็บไว้ให้ข่าวแรงเท่านั้น
MAX_AI_CALLS_PER_DAY = int(env("MAX_AI_CALLS_PER_DAY", "12"))
MAX_USD_PER_DAY = float(env("MAX_USD_PER_DAY", "0.50"))
MENTION = env("MENTION", "@everyone")               # เว้นว่างถ้าไม่ต้องการแท็ก
ACTIVE_HOURS = env("ACTIVE_HOURS", "06-23")         # เวลาไทยที่อนุญาตให้โพสต์
DB_PATH = Path(env("DB_PATH", str(Path(__file__).with_name("news_room.db"))))

BKK = timezone(timedelta(hours=7))

# ราคาต่อ 1 ล้าน token (input, output) USD — ใช้คำนวณงบต่อวัน
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
# รุ่นที่รองรับ fallback ฝั่งเซิร์ฟเวอร์เมื่อ AI ปฏิเสธคำขอ
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}

# ตลาดที่เปิดใช้ (คั่นด้วย ,): gold, us_stocks, thai_stocks
ENABLED_MARKETS = [m.strip() for m in env("MARKETS", "gold,us_stocks,thai_stocks").split(",") if m.strip()]

GN_EN = "https://news.google.com/rss/search?q={}&hl=en-US&gl=US&ceid=US:en"
GN_TH = "https://news.google.com/rss/search?q={}&hl=th&gl=TH&ceid=TH:th"

# แต่ละตลาด: ชื่อที่แสดงในโพสต์, แหล่งข่าว RSS (ฟรี ไม่ต้องใช้คีย์), คีย์เวิร์ดเฉพาะตลาด
MARKETS = {
    "gold": {
        "label": "XAUUSD",
        "feeds": [
            GN_EN.format("gold+price+OR+bullion+OR+XAUUSD+when:1d"),
            GN_EN.format("central+bank+gold+reserves+when:2d"),
            "https://www.fxstreet.com/rss/news",
            "https://www.investing.com/rss/news_11.rss",
        ],
        "keywords": {"gold": 3, "xau": 3, "bullion": 3, "precious metal": 2, "spdr": 1,
                     "central bank": 2, "pboc": 2, "reserves": 1, "safe haven": 2, "safe-haven": 2,
                     "ทองคำ": 3, "ราคาทอง": 3},
    },
    "us_stocks": {
        "label": "หุ้นสหรัฐ",
        "feeds": [
            GN_EN.format("stock+market+OR+Wall+Street+OR+S%26P+500+OR+Nasdaq+when:1d"),
            GN_EN.format("Nvidia+OR+Apple+OR+Microsoft+OR+Tesla+earnings+when:1d"),
        ],
        "keywords": {"stocks": 2, "wall street": 3, "s&p 500": 3, "nasdaq": 3, "dow": 2,
                     "earnings": 2, "guidance": 1, "nvidia": 2, "apple": 1, "microsoft": 1,
                     "tesla": 1, "big tech": 2, "magnificent seven": 2, "selloff": 2, "sell-off": 2,
                     "vix": 2, "ipo": 1, "buyback": 1},
    },
    "thai_stocks": {
        "label": "หุ้นไทย (SET)",
        "feeds": [
            GN_TH.format("หุ้นไทย+OR+SET+index+OR+ตลาดหลักทรัพย์+when:1d"),
            GN_TH.format("กนง.+OR+ดอกเบี้ยนโยบาย+OR+ต่างชาติขายสุทธิ+OR+ต่างชาติซื้อสุทธิ+when:1d"),
        ],
        "keywords": {"set index": 3, "หุ้นไทย": 3, "ดัชนี set": 3, "ตลาดหลักทรัพย์": 2, "set50": 2,
                     "ต่างชาติขายสุทธิ": 3, "ต่างชาติซื้อสุทธิ": 3, "กนง": 3, "ดอกเบี้ยนโยบาย": 3,
                     "ธปท": 2, "เงินบาท": 2, "งบการเงิน": 2, "กำไรสุทธิ": 2, "ปันผล": 1,
                     "ก.ล.ต.": 2, "thai stocks": 3, "bank of thailand": 3, "baht": 2},
    },
}

# คีย์เวิร์ดมหภาคที่มีผลกับทุกตลาด
MACRO_KEYWORDS = {
    "fed": 2, "federal reserve": 3, "fomc": 3, "powell": 3, "rate cut": 3,
    "rate hike": 3, "interest rate": 2, "dot plot": 2,
    "cpi": 3, "inflation": 2, "pce": 3, "nonfarm": 3, "payrolls": 3, "nfp": 3,
    "jobless claims": 2, "unemployment": 2, "gdp": 2, "ism": 2, "adp": 2, "retail sales": 2,
    "dollar": 1, "dxy": 2, "treasury yield": 2, "yields": 1, "etf": 1,
    "war": 1, "missile": 1, "missiles": 1, "sanctions": 1, "tariff": 1, "tariffs": 1,
    "ceasefire": 1, "geopolitical": 2, "middle east": 1, "iran": 1, "recession": 2,
    "record high": 2, "all-time high": 2, "surge": 1, "plunge": 1, "slump": 1, "rally": 1,
    "เงินเฟ้อ": 2, "ดอกเบี้ย": 2, "เฟด": 3, "ภาษีนำเข้า": 1,
}

FEEDS = [f for m in ENABLED_MARKETS for f in MARKETS[m]["feeds"]]
TRUSTED_SOURCES = {"reuters": 2, "bloomberg": 2, "cnbc": 1, "wall street journal": 1,
                   "financial times": 1, "kitco": 1, "fxstreet": 1, "marketwatch": 1,
                   "กรุงเทพธุรกิจ": 1, "ทันหุ้น": 1, "ประชาชาติธุรกิจ": 1, "thansettakij": 1, "infoquest": 1}
NOISE = ["jewelry", "jewellery", "gold medal", "golden globe", "gold coast", "golden state",
         "olympic", "sponsored", "price prediction", "horoscope"]

# ----------------------------------------------------------------------------
# ฐานข้อมูล (SQLite) — จำข่าวที่เห็นแล้ว และค่าใช้จ่าย AI
# ----------------------------------------------------------------------------
def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS seen (
            key TEXT PRIMARY KEY, title TEXT, tokens TEXT, source TEXT,
            first_seen REAL, status TEXT, score INTEGER
        );
        CREATE TABLE IF NOT EXISTS ai_calls (
            ts REAL, model TEXT, in_tok INTEGER, out_tok INTEGER, usd REAL, posted INTEGER
        );
        CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS pending (key TEXT PRIMARY KEY, data TEXT);
        """
    )
    return con


# ----------------------------------------------------------------------------
# ดึงข่าว RSS / Atom
# ----------------------------------------------------------------------------
@dataclass
class Item:
    title: str
    link: str
    source: str
    summary: str
    published: datetime | None
    score: int = 0

    @property
    def key(self) -> str:
        return hashlib.sha1(self.link.encode()).hexdigest()


TAG_RE = re.compile(r"<[^>]+>")


def clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", TAG_RE.sub(" ", text or "")).strip()


def parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def fetch_feed(url: str, con: sqlite3.Connection) -> list[Item]:
    headers = {"User-Agent": "Mozilla/5.0 (news-room-bot)"}
    etag = con.execute("SELECT v FROM meta WHERE k=?", ("etag:" + url,)).fetchone()
    if etag:
        headers["If-None-Match"] = etag[0]
    try:
        r = requests.get(url, headers=headers, timeout=20)
    except requests.RequestException as e:
        print(f"  ! ดึงไม่ได้ {url[:60]}: {e}")
        return []
    if r.status_code == 304:
        return []
    if r.status_code != 200:
        print(f"  ! {r.status_code} {url[:60]}")
        return []
    if r.headers.get("ETag"):
        con.execute("REPLACE INTO meta VALUES (?,?)", ("etag:" + url, r.headers["ETag"]))
    return parse_feed(r.content, url)


def parse_feed(content: bytes, url: str = "") -> list[Item]:
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return []
    items: list[Item] = []
    ns = {"a": "http://www.w3.org/2005/Atom"}
    feed_host = re.sub(r"^https?://(www\.)?([^/]+).*", r"\2", url)
    for it in root.iter("item"):  # RSS
        title = clean(it.findtext("title"))
        src_el = it.find("source")
        source = clean(src_el.text) if src_el is not None and src_el.text else feed_host
        # Google News ใส่ " - ชื่อสำนัก" ท้ายหัวข่าว
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        items.append(Item(title, (it.findtext("link") or "").strip(), source,
                          clean(it.findtext("description"))[:600], parse_date(it.findtext("pubDate"))))
    for it in root.findall("a:entry", ns):  # Atom
        link_el = it.find("a:link", ns)
        items.append(Item(clean(it.findtext("a:title", namespaces=ns)),
                          link_el.get("href", "") if link_el is not None else "", feed_host,
                          clean(it.findtext("a:summary", namespaces=ns))[:600],
                          parse_date(it.findtext("a:updated", namespaces=ns))))
    return [i for i in items if i.title and i.link]


# ----------------------------------------------------------------------------
# กรองข่าว: คะแนน + ตัดซ้ำ (ไม่ใช้ AI)
# ----------------------------------------------------------------------------
STOP = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "as", "at", "by", "is",
        "are", "with", "after", "from", "its", "it", "be", "us", "says", "say"}


def tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return {w for w in words if w not in STOP and len(w) > 1}


def _kw_re(k: str) -> re.Pattern:
    # ภาษาไทยไม่มีช่องว่างระหว่างคำ จึงจับแบบข้อความย่อย ส่วนภาษาอังกฤษจับทั้งคำ
    return re.compile(re.escape(k)) if not k.isascii() else re.compile(r"\b" + re.escape(k) + r"\b")


KW_RE = {k: _kw_re(k) for m in MARKETS.values() for k in m["keywords"]} | \
        {k: _kw_re(k) for k in MACRO_KEYWORDS}


def _kw_score(keywords: dict, text: str, title: str) -> int:
    # หัวข่าวมีน้ำหนักมากกว่าเนื้อหา (+1 ถ้าคีย์เวิร์ดอยู่ในหัวข่าว)
    return sum(w + (1 if KW_RE[k].search(title) else 0) for k, w in keywords.items() if KW_RE[k].search(text))


def score(item: Item) -> int:
    text = f" {item.title} {item.summary} ".lower()
    title = item.title.lower()
    if any(n in text for n in NOISE):
        return 0
    macro = _kw_score(MACRO_KEYWORDS, text, title)
    market = max((_kw_score(MARKETS[m]["keywords"], text, title) for m in ENABLED_MARKETS), default=0)
    src = sum(w for k, w in TRUSTED_SOURCES.items() if k in item.source.lower())
    return macro + market + src


def is_duplicate(item: Item, con: sqlite3.Connection) -> bool:
    if con.execute("SELECT 1 FROM seen WHERE key=?", (item.key,)).fetchone():
        return True
    t = tokens(item.title)
    if len(t) < 3:
        return False
    since = time.time() - 48 * 3600
    for (tok_json,) in con.execute("SELECT tokens FROM seen WHERE first_seen>?", (since,)):
        other = set(json.loads(tok_json))
        if other and len(t & other) / len(t | other) >= 0.55:
            return True
    return False


def remember(item: Item, con: sqlite3.Connection, status: str) -> None:
    con.execute("INSERT OR REPLACE INTO seen VALUES (?,?,?,?,?,?,?)",
                (item.key, item.title, json.dumps(sorted(tokens(item.title))), item.source,
                 time.time(), status, item.score))


# ----------------------------------------------------------------------------
# AI วิเคราะห์ข่าว
# ----------------------------------------------------------------------------
MARKET_GUIDE = {
    "gold": "gold = ทองคำ XAUUSD (ปัจจัยหลัก: Fed/ดอกเบี้ย ดอลลาร์ บอนด์ยีลด์ ธนาคารกลางซื้อทอง safe haven)",
    "us_stocks": "us_stocks = หุ้นสหรัฐ S&P 500 / Nasdaq / Dow (ปัจจัยหลัก: Fed ตัวเลขเศรษฐกิจ งบบริษัทใหญ่ หุ้นเทค)",
    "thai_stocks": "thai_stocks = หุ้นไทย ดัชนี SET (ปัจจัยหลัก: กนง./ธปท. เงินบาท ฟันด์โฟลว์ต่างชาติ งบบริษัทไทย การเมือง และ Fed)",
}

SYSTEM_PROMPT = f"""คุณคือ "Mochi" AI ผู้รายงานและวิเคราะห์ข่าวตลาดของห้อง Discord ชุมชนเทรดเดอร์ไทย ที่มีทั้งสายทองและสายหุ้น
หน้าที่: อ่านข่าวที่ได้รับ (ภาษาอังกฤษหรือไทย) แล้วเขียนบทวิเคราะห์แนวโน้มภาษาไทยสั้น กระชับ อ่านง่าย สำหรับโพสต์ในห้อง #market-news

ตลาดที่ห้องนี้ติดตาม:
{chr(10).join("- " + MARKET_GUIDE[m] for m in ENABLED_MARKETS)}

ขั้นแรกตัดสินว่าข่าวนี้ควรโพสต์หรือไม่ (should_post):
- โพสต์เมื่อข่าวมีผลต่อตลาดข้างบนได้จริงในวันนี้หรือสัปดาห์นี้
- ไม่โพสต์ถ้าเป็นข่าวโฆษณา บทความทำนายราคาทั่วไป ข่าวหุ้นรายตัวเล็ก ๆ ข่าวเก่าที่เล่าซ้ำ หรือไม่เกี่ยวกับตลาดที่ติดตาม
- markets: ตลาดที่ข่าวนี้กระทบชัดเจน 1-2 ตลาด เรียงจากกระทบมากไปน้อย
- impact_level: high = อาจทำให้ตลาดเหวี่ยงแรงในวันนี้, medium = มีผลแต่ไม่รุนแรง, low = ผลน้อย
ห้องโพสต์ได้แค่วันละ 4-5 ข่าว จึงให้ high เฉพาะข่าวที่สำคัญจริง ๆ

กติกาการเขียน:
- ใช้เฉพาะข้อเท็จจริงที่อยู่ในข่าวที่ให้มา ห้ามแต่งตัวเลข ราคา หรือคำพูดที่ไม่มีในข่าว
- ถ้าข้อมูลในข่าวไม่พอ ให้เขียนอย่างระมัดระวังและไม่สรุปเกินข้อมูล
- วิเคราะห์แนวโน้มเท่านั้น ห้ามแนะนำซื้อขายหุ้นรายตัว ห้ามให้จุดเข้า TP/SL หรือรับประกันทิศทางราคา
- น้ำเสียงเป็นกันเองแต่มืออาชีพ เรียกตัวเองว่า Mochi และใช้ "ในมุมของ Mochi" ได้ในส่วนผลกระทบ
- headline_th: หัวข่าวภาษาไทยไม่เกิน 70 ตัวอักษร
- headline_emoji: อีโมจิ 1 ตัวที่เข้ากับข่าว เช่น 🏦 🇺🇸 🇹🇭 📈 📉 ⚠️ 🛢️ 💵 💻
- summary_th: 2-3 ประโยค สรุปว่าเกิดอะไรขึ้น บอกชื่อสำนักข่าวที่รายงาน
- context_th: 1-2 ประโยค บริบท/ความหมายของข่าว
- market_impact_th: 2-4 ประโยค ข่าวนี้กดดันหรือหนุนตลาดใน markets อย่างไร และทำไม ถ้ากระทบ 2 ตลาดให้พูดถึงทั้งสอง
- short_term_th: 1-2 ประโยค มุมมองระยะสั้นและปัจจัยที่อาจเปลี่ยนภาพ
- watch_th: 1 ประโยค ประเด็นที่ควรติดตามต่อ
ถ้า should_post เป็น false ให้ใส่ข้อความสั้นที่สุดในช่องอื่น ๆ (เช่น "-") เพื่อประหยัด"""

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "should_post": {"type": "boolean"},
        "markets": {"type": "array", "items": {"type": "string", "enum": ENABLED_MARKETS}},
        "impact_level": {"type": "string", "enum": ["high", "medium", "low"]},
        "headline_emoji": {"type": "string"},
        "headline_th": {"type": "string"},
        "summary_th": {"type": "string"},
        "context_th": {"type": "string"},
        "market_impact_th": {"type": "string"},
        "short_term_th": {"type": "string"},
        "watch_th": {"type": "string"},
    },
    "required": ["should_post", "markets", "impact_level", "headline_emoji", "headline_th", "summary_th",
                 "context_th", "market_impact_th", "short_term_th", "watch_th"],
    "additionalProperties": False,
}


_client = None


def analyze(item: Item, con: sqlite3.Connection) -> dict | None:
    """ส่งข่าว 1 ข่าวให้ AI วิเคราะห์ คืนค่า dict ตาม ANALYSIS_SCHEMA (หรือ None ถ้าล้มเหลว)"""
    global _client
    import anthropic

    if _client is None:
        _client = anthropic.Anthropic()  # อ่าน ANTHROPIC_API_KEY จาก .env / Secrets
    published = item.published.astimezone(BKK).strftime("%Y-%m-%d %H:%M") if item.published else "-"
    user = (f"สำนักข่าว: {item.source}\nเวลา (ไทย): {published}\nหัวข่าว: {item.title}\n"
            f"เนื้อหาย่อ: {item.summary[:1500] or '-'}\nลิงก์: {item.link}")
    kwargs = {}
    if MODEL in FALLBACK_MODELS:
        # ถ้ารุ่นหลักปฏิเสธคำขอ ให้เซิร์ฟเวอร์ลองรุ่นสำรองให้อัตโนมัติ
        kwargs = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    try:
        r = _client.beta.messages.create(
            model=MODEL,
            max_tokens=4000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": ANALYSIS_SCHEMA}},
            **kwargs,
        )
    except anthropic.APIStatusError as e:
        print(f"  ! AI error {e.status_code}: {str(e)[:200]}")
        return None
    except anthropic.APIConnectionError as e:
        print(f"  ! ติดต่อ AI ไม่ได้: {e}")
        return None
    except Exception as e:  # เช่น ยังไม่ได้ตั้ง ANTHROPIC_API_KEY
        print(f"  ! เรียก AI ไม่สำเร็จ: {e}")
        return None

    u = r.usage
    in_tok = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) + \
             (getattr(u, "cache_read_input_tokens", 0) or 0)
    p_in, p_out = PRICES.get(MODEL, PRICES["claude-opus-5-5"])
    usd = in_tok / 1e6 * p_in + u.output_tokens / 1e6 * p_out
    con.execute("INSERT INTO ai_calls VALUES (?,?,?,?,?,?)",
                (time.time(), MODEL, in_tok, u.output_tokens, usd, 0))
    con.commit()
    print(f"    AI ใช้ {in_tok}+{u.output_tokens} tokens ≈ ${usd:.4f}")

    if r.stop_reason != "end_turn":
        print(f"  ! AI หยุดก่อนจบ ({r.stop_reason})")
        return None
    text = next((b.text for b in r.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        print("  ! อ่านผล AI ไม่ได้")
        return None


# ----------------------------------------------------------------------------
# จัดรูปแบบและโพสต์ Discord
# ----------------------------------------------------------------------------
def format_post(a: dict, item: Item) -> str:
    date_th = (item.published or datetime.now(timezone.utc)).astimezone(BKK)
    thai_months = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม",
                   "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"]
    date_str = f"{date_th.day} {thai_months[date_th.month]} {date_th.year}"
    labels = " / ".join(MARKETS[m]["label"] for m in a.get("markets") or [] if m in MARKETS) or "ตลาด"
    badge = "🔴 ข่าวแรง" if a["impact_level"] == "high" else "🟡 ข่าวน่าติดตาม"
    parts = [
        f"{a['headline_emoji']} **{a['headline_th']}**  ·  {badge}",
        a["summary_th"],
        a["context_th"],
        f"📊 **มีผลต่อ {labels} อย่างไร?**",
        a["market_impact_th"],
        a["short_term_th"],
        f"🔎 **ประเด็นติดตาม:** {a['watch_th']}",
        f"ที่มา: {item.source} — {date_str}\n<{item.link}>",
    ]
    if MENTION:
        parts.append(MENTION)
    msg = "\n\n".join(p for p in parts if p and p.strip() != "-")
    return msg[:1990]


def post_discord(content: str) -> bool:
    if not WEBHOOK_URL:
        print("  ! ยังไม่ได้ตั้ง DISCORD_WEBHOOK_URL")
        return False
    allowed = {"parse": ["everyone"]} if "@everyone" in MENTION or "@here" in MENTION else {"parse": []}
    r = requests.post(WEBHOOK_URL, json={"content": content, "allowed_mentions": allowed}, timeout=20)
    if r.status_code == 429:
        time.sleep(float(r.json().get("retry_after", 2)))
        r = requests.post(WEBHOOK_URL, json={"content": content, "allowed_mentions": allowed}, timeout=20)
    if r.status_code >= 300:
        print(f"  ! Discord {r.status_code}: {r.text[:200]}")
        return False
    return True


# ----------------------------------------------------------------------------
# รอบการทำงาน
# ----------------------------------------------------------------------------
def in_active_hours() -> bool:
    start, end = (int(x) for x in ACTIVE_HOURS.split("-"))
    return start <= datetime.now(BKK).hour < end


def budget_left(con: sqlite3.Connection) -> tuple[int, float, int, int]:
    day_start = datetime.now(BKK).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    calls, usd = con.execute("SELECT COUNT(*), COALESCE(SUM(usd),0) FROM ai_calls WHERE ts>?",
                             (day_start,)).fetchone()
    posts_hr = con.execute("SELECT COUNT(*) FROM seen WHERE status='posted' AND first_seen>?",
                           (time.time() - 3600,)).fetchone()[0]
    posts_day = con.execute("SELECT COUNT(*) FROM seen WHERE status='posted' AND first_seen>?",
                            (day_start,)).fetchone()[0]
    return (MAX_AI_CALLS_PER_DAY - calls, MAX_USD_PER_DAY - usd,
            min(MAX_POSTS_PER_HOUR - posts_hr, MAX_POSTS_PER_DAY - posts_day), MAX_POSTS_PER_DAY - posts_day)


def run_cycle(con: sqlite3.Connection, dry_run: bool = False) -> None:
    now = datetime.now(timezone.utc)
    first_run = con.execute("SELECT v FROM meta WHERE k='warmed'").fetchone() is None
    fresh: list[Item] = []
    for url in FEEDS:
        for item in fetch_feed(url, con):
            if is_duplicate(item, con):
                continue
            item.score = score(item)
            too_old = item.published and now - item.published > timedelta(minutes=MAX_AGE_MIN)
            if first_run or too_old or item.score < MIN_SCORE:
                remember(item, con, "warmup" if first_run else "filtered")
                continue
            fresh.append(item)
            remember(item, con, "candidate")  # กันซ้ำภายในรอบเดียวกัน
    if first_run:
        con.execute("REPLACE INTO meta VALUES ('warmed','1')")
        con.commit()
        print("รอบแรก: จำข่าวที่มีอยู่แล้วทั้งหมดไว้ ไม่โพสต์ย้อนหลัง")
        return

    # ข่าวที่รอคิวจากรอบก่อน (ติดโควตารายชั่วโมง) ยังไม่หมดอายุ -> เอากลับมาแข่งกัน
    for key, data in con.execute("SELECT key, data FROM pending").fetchall():
        d = json.loads(data)
        pub = datetime.fromisoformat(d["published"]) if d["published"] else None
        if pub and now - pub > timedelta(minutes=MAX_AGE_MIN):
            con.execute("UPDATE seen SET status='expired' WHERE key=?", (key,))
        else:
            fresh.append(Item(d["title"], d["link"], d["source"], d["summary"], pub, d["score"]))
        con.execute("DELETE FROM pending WHERE key=?", (key,))

    fresh.sort(key=lambda i: i.score, reverse=True)
    print(f"[{datetime.now(BKK):%H:%M}] ข่าวผ่านเกณฑ์ {len(fresh)} ข่าว")
    for item in fresh:
        calls_left, usd_left, posts_left, day_left = budget_left(con)
        if not in_active_hours() or posts_left <= 0 or calls_left <= 0 or usd_left <= 0:
            reason = ("นอกเวลาโพสต์" if not in_active_hours() else "ครบโควตาโพสต์" if posts_left <= 0
                      else "ครบงบ AI วันนี้")
            if reason == "ครบโควตาโพสต์" and day_left > 0 and calls_left > 0 and usd_left > 0:
                # แค่ติดโควตารายชั่วโมง -> เก็บไว้ลองรอบหน้า (ถ้ายังไม่เก่าเกิน MAX_AGE_MIN)
                con.execute("REPLACE INTO pending VALUES (?,?)", (item.key, json.dumps({
                    "title": item.title, "link": item.link, "source": item.source, "summary": item.summary,
                    "published": item.published.isoformat() if item.published else None, "score": item.score})))
                remember(item, con, "pending")
                continue
            print(f"  - ข้าม ({reason}): {item.title[:70]}")
            remember(item, con, "skipped")
            continue
        print(f"  > [{item.score}] {item.source}: {item.title[:80]}")
        a = analyze(item, con)
        # โควตาช่วงท้ายของวันเก็บไว้ให้ข่าวแรง (high) เท่านั้น
        need_high = day_left <= HIGH_ONLY_SLOTS
        if not a or not a["should_post"] or a["impact_level"] == "low" or (
                need_high and a["impact_level"] != "high"):
            remember(item, con, "ai_rejected")
            con.commit()
            continue
        msg = format_post(a, item)
        if dry_run:
            print("-" * 60 + "\n" + msg + "\n" + "-" * 60)
            ok = True
        else:
            ok = post_discord(msg)
        remember(item, con, "posted" if ok else "post_failed")
        con.commit()
    # ล้างข้อมูลเก่ากว่า 7 วัน
    con.execute("DELETE FROM seen WHERE first_seen<?", (time.time() - 7 * 86400,))
    con.commit()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-webhook", action="store_true")
    args = ap.parse_args()

    if args.test_webhook:
        ok = post_discord("✅ ทดสอบห้องข่าว AI — เชื่อมต่อ webhook สำเร็จ")
        print("ส่งสำเร็จ" if ok else "ส่งไม่สำเร็จ")
        return

    if not os.getenv("ANTHROPIC_API_KEY", "").strip():
        print("! ยังไม่ได้ตั้ง ANTHROPIC_API_KEY (บน GitHub: Settings > Secrets and variables > Actions)")
    con = db()
    if args.once:
        run_cycle(con, args.dry_run)
        return
    print(f"เริ่มทำงาน ทุก {POLL_SECONDS} วินาที (Ctrl+C เพื่อหยุด)")
    while True:
        try:
            run_cycle(con, args.dry_run)
        except Exception as e:  # ไม่ให้บอทตายเพราะข่าวเดียว
            print(f"! error: {e}", file=sys.stderr)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
