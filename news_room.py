"""
MidasAI News — บอทข่าว AI สำหรับ 2 ห้อง Discord (ห้อง VIP + ห้องฟรี)
ตลาด: ทองคำ (XAUUSD), Forex majors, คริปโต (BTC/ETH) [+ หุ้นสหรัฐ/หุ้นไทย ถ้าเปิดใน MARKETS]

ห้อง VIP (DISCORD_WEBHOOK_VIP)
  - ทุกข่าวสำคัญ โพสต์ทันที ทุกระดับ 🔴 แรง / 🟠 กลาง / 🟡 เบา + ข่าวด่วน
  - เตือนล่วงหน้า 15 นาทีก่อนข่าวเศรษฐกิจแรง พร้อมคาดการณ์/ครั้งก่อน และฉากทัศน์ ถ้าออกมาดีกว่า/แย่กว่าคาด
  - หลังประกาศ: ตัวเลขจริงเทียบคาดการณ์ + เหตุผลที่ตลาดตอบสนอง
  - ปฏิทินเศรษฐกิจตอนเช้า, มุมมองรายวัน (และรายสัปดาห์ทุกวันจันทร์)

ห้องฟรี (DISCORD_WEBHOOK_FREE หรือ DISCORD_WEBHOOK_URL)
  - ข่าวเดียวกับ VIP แต่แบบสั้น (สรุป 1-2 ประโยค + ทิศทาง USD/ทอง/BTC) ช้ากว่า VIP 15 นาที
  - บอกว่า VIP ได้รับข่าวนี้ตั้งแต่กี่โมง (ใช้คำตอบ AI เดียวกับ VIP ไม่เสียค่า AI เพิ่ม)
  - ปฏิทินข่าวแรงของวันตอน 06:00

ทั้งสองห้องไม่ให้จุดเข้า TP/SL หรือผลกำไรขาดทุน
ใช้สีฟ้า/เทาในกรอบข้อความ (ไม่ใช้แดง/เขียว ซึ่งดูเหมือนสัญญาณขาย/ซื้อ) และแท็ก @everyone เฉพาะข่าวแรง

วิธีใช้:
  python news_room.py              # วนทำงานทุก POLL_SECONDS
  python news_room.py --once       # รันรอบเดียว
  python news_room.py --dry-run    # วิเคราะห์จริงแต่พิมพ์ออกจอ ไม่โพสต์ Discord
  python news_room.py --test-webhook
  python news_room.py --test-calendar   # แสดงปฏิทินข่าวที่ดึงได้ (ไม่โพสต์)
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
from urllib.parse import quote_plus

import requests

try:  # โหลดไฟล์ .env ถ้ามี python-dotenv
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).with_name(".env"))
except ImportError:
    pass


# ----------------------------------------------------------------------------
# ตั้งค่า (แก้ในไฟล์ .env หรือ GitHub > Settings > Secrets and variables > Actions > Variables)
# ----------------------------------------------------------------------------
def env(name: str, default: str) -> str:
    return (os.getenv(name) or default).strip()


WEBHOOK_VIP = env("DISCORD_WEBHOOK_VIP", "")                                   # ห้อง #vip-news
WEBHOOK_FREE = env("DISCORD_WEBHOOK_FREE", "") or env("DISCORD_WEBHOOK_URL", "")  # ห้อง #market-news
# ถ้าตั้ง DISCORD_BOT_TOKEN + ID ห้อง จะโพสต์ในนามบอทจริง (ชื่อมีสีตามยศ) แทน webhook
BOT_TOKEN = env("DISCORD_BOT_TOKEN", "")
VIP_CHANNEL_ID = env("VIP_CHANNEL_ID", "")
FREE_CHANNEL_ID = env("FREE_CHANNEL_ID", "")
BOT_NAME = env("BOT_NAME", "")   # เว้นว่าง = ใช้ชื่อและรูปที่ตั้งไว้ใน webhook ของแต่ละห้อง
MODEL = env("AI_MODEL", "claude-sonnet-5-5")
EFFORT = env("AI_EFFORT", "low")
POLL_SECONDS = int(env("POLL_SECONDS", "120"))
MIN_SCORE = int(env("MIN_SCORE", "7"))              # คะแนนขั้นต่ำก่อนส่งให้ AI
MAX_AGE_MIN = int(env("MAX_AGE_MIN", "90"))         # ข่าวเก่ากว่านี้ไม่วิเคราะห์
MAX_AI_CALLS_PER_DAY = int(env("MAX_AI_CALLS_PER_DAY", "30"))
MAX_USD_PER_DAY = float(env("MAX_USD_PER_DAY", "1.00"))
# กระจายงบทั้งวัน: ข่าวทั่วไปเรียก AI ได้ไม่เกินชั่วโมงละ N ครั้ง และเก็บงบส่วนท้ายไว้ให้ข่าวเศรษฐกิจ/มุมมองตลาด
MAX_NEWS_AI_PER_HOUR = int(env("MAX_NEWS_AI_PER_HOUR", "2"))
RESERVED_AI_CALLS = int(env("RESERVED_AI_CALLS", "6"))
MENTION = env("MENTION", "@everyone")               # ใช้เฉพาะข่าวแรง เว้นว่างถ้าไม่ต้องการแท็ก

VIP_MAX_POSTS_PER_DAY = int(env("VIP_MAX_POSTS_PER_DAY", "20"))
VIP_ACTIVE_HOURS = env("VIP_ACTIVE_HOURS", "00-24")
FREE_MAX_POSTS_PER_DAY = int(env("FREE_MAX_POSTS_PER_DAY", "20"))
FREE_MIN_GAP_MIN = int(env("FREE_MIN_GAP_MIN", "0"))
FREE_ACTIVE_HOURS = env("FREE_ACTIVE_HOURS", "00-24")
FREE_DELAY_MIN = int(env("FREE_DELAY_MIN", "15"))   # ห้องฟรีได้ข่าวช้ากว่า VIP กี่นาที

CALENDAR_URL = env("CALENDAR_URL", "https://nfs.faireconomy.media/ff_calendar_thisweek.json")
CAL_CURRENCIES = [c.strip().upper() for c in env("CAL_CURRENCIES", "USD,EUR,GBP,JPY,CNY").split(",") if c.strip()]
PRE_ALERT_MIN = int(env("PRE_ALERT_MIN", "15"))
MORNING_HOUR = int(env("MORNING_HOUR", "6"))        # ปฏิทินเช้า (เวลาไทย)
OUTLOOK_HOUR = int(env("OUTLOOK_HOUR", "7"))        # มุมมองรายวัน/รายสัปดาห์ (VIP)

DB_PATH = Path(env("DB_PATH", str(Path(__file__).with_name("news_room.db"))))

BKK = timezone(timedelta(hours=7))

# สีกรอบข้อความ: ฟ้า = ข่าวแรง/กลาง, เทา = ข่าวเบา/ปฏิทิน
COLOR_BLUE = 0x2F80ED
COLOR_LIGHT_BLUE = 0x56A0F5
COLOR_GREY = 0x95A5A6
IMPACT_LABEL = {"high": "🔴 ข่าวแรง", "medium": "🟠 ข่าวกลาง", "low": "🟡 ข่าวเบา"}
IMPACT_COLOR = {"high": COLOR_BLUE, "medium": COLOR_LIGHT_BLUE, "low": COLOR_GREY}
DIR_LABEL = {"up": "↗ ขึ้น", "down": "↘ ลง", "neutral": "➖ ทรงตัว", "unclear": "❔ ยังไม่ชัด"}
RESULT_LABEL = {"better": "ดีกว่าคาด", "worse": "แย่กว่าคาด", "inline": "ตามคาด", "unknown": "-"}

# ราคาต่อ 1 ล้าน token (input, output) USD — ใช้คำนวณงบต่อวัน
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
# รุ่นที่รองรับ fallback ฝั่งเซิร์ฟเวอร์เมื่อ AI ปฏิเสธคำขอ
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}

# ตลาดที่เปิดใช้ (คั่นด้วย ,): gold, forex, crypto, us_stocks, thai_stocks
ENABLED_MARKETS = [m.strip() for m in env("MARKETS", "gold,forex,crypto").split(",") if m.strip()]

GN_EN = "https://news.google.com/rss/search?q={}&hl=en-US&gl=US&ceid=US:en"
GN_TH = "https://news.google.com/rss/search?q={}&hl=th&gl=TH&ceid=TH:th"

# แต่ละตลาด: ชื่อที่แสดงในโพสต์, แหล่งข่าว RSS (ฟรี ไม่ต้องใช้คีย์), คีย์เวิร์ดเฉพาะตลาด
MARKETS = {
    "gold": {
        "label": "ทองคำ (XAUUSD)",
        "feeds": [
            GN_EN.format("gold+price+OR+bullion+OR+XAUUSD+when:1d"),
            GN_EN.format("central+bank+gold+reserves+when:2d"),
            "https://www.investing.com/rss/news_11.rss",
        ],
        "keywords": {"gold": 3, "xau": 3, "bullion": 3, "precious metal": 2, "spdr": 1,
                     "central bank": 2, "pboc": 2, "reserves": 1, "safe haven": 2, "safe-haven": 2,
                     "ทองคำ": 3, "ราคาทอง": 3},
    },
    "forex": {
        "label": "Forex",
        "feeds": [
            GN_EN.format("forex+OR+%22EUR%2FUSD%22+OR+%22USD%2FJPY%22+OR+%22GBP%2FUSD%22+OR+%22dollar+index%22+when:1d"),
            GN_EN.format("ECB+OR+%22Bank+of+England%22+OR+%22Bank+of+Japan%22+rate+decision+when:1d"),
            "https://www.investing.com/rss/news_1.rss",
        ],
        "keywords": {"forex": 2, "eur/usd": 3, "usd/jpy": 3, "gbp/usd": 3, "dollar index": 3, "greenback": 2,
                     "ecb": 3, "european central bank": 3, "boe": 3, "bank of england": 3, "boj": 3,
                     "bank of japan": 3, "lagarde": 2, "ueda": 2, "bailey": 1, "yen": 2, "euro": 1,
                     "sterling": 2, "pound": 1, "intervention": 2, "currency": 1},
    },
    "crypto": {
        "label": "คริปโต (BTC/ETH)",
        "feeds": [
            GN_EN.format("bitcoin+OR+ethereum+OR+%22crypto+market%22+when:1d"),
            "https://www.coindesk.com/arc/outboundfeeds/rss/",
            "https://cointelegraph.com/rss",
        ],
        "keywords": {"bitcoin": 3, "btc": 3, "ethereum": 3, "ether": 2, "eth": 2, "crypto": 2,
                     "cryptocurrency": 2, "stablecoin": 2, "spot etf": 2, "binance": 2, "coinbase": 2,
                     "liquidation": 2, "liquidations": 2, "halving": 2, "sec": 1, "blackrock": 1},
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
ENABLED_MARKETS = [m for m in ENABLED_MARKETS if m in MARKETS]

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
    "breaking": 2, "unexpected": 1, "emergency": 2,
    "เงินเฟ้อ": 2, "ดอกเบี้ย": 2, "เฟด": 3, "ภาษีนำเข้า": 1,
}

FEEDS = list(dict.fromkeys(f for m in ENABLED_MARKETS for f in MARKETS[m]["feeds"]))
TRUSTED_SOURCES = {"reuters": 2, "bloomberg": 2, "cnbc": 1, "wall street journal": 1,
                   "financial times": 1, "kitco": 1, "fxstreet": 1, "marketwatch": 1, "coindesk": 1,
                   "the block": 1, "กรุงเทพธุรกิจ": 1, "ทันหุ้น": 1, "ประชาชาติธุรกิจ": 1,
                   "thansettakij": 1, "infoquest": 1}
NOISE = ["jewelry", "jewellery", "gold medal", "golden globe", "gold coast", "golden state",
         "olympic", "sponsored", "price prediction", "horoscope", "presale", "airdrop", "meme coin"]

COUNTRY_NAME = {"USD": "US", "EUR": "Eurozone", "GBP": "UK", "JPY": "Japan", "CNY": "China",
                "AUD": "Australia", "CAD": "Canada", "CHF": "Swiss", "NZD": "New Zealand"}


# ----------------------------------------------------------------------------
# ฐานข้อมูล (SQLite) — ความจำของบอท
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
        CREATE TABLE IF NOT EXISTS posts (room TEXT, ts REAL, kind TEXT, title TEXT);
        CREATE TABLE IF NOT EXISTS free_queue (
            key TEXT PRIMARY KEY, ready_ts REAL, vip_ts REAL, payload TEXT
        );
        CREATE TABLE IF NOT EXISTS events (
            id TEXT PRIMARY KEY, title TEXT, country TEXT, ts REAL, impact TEXT,
            forecast TEXT, previous TEXT, alerted INTEGER DEFAULT 0, resulted INTEGER DEFAULT 0,
            attempts INTEGER DEFAULT 0
        );
        """
    )
    return con


def meta_get(con: sqlite3.Connection, k: str) -> str | None:
    row = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return row[0] if row else None


def meta_set(con: sqlite3.Connection, k: str, v: str) -> None:
    con.execute("REPLACE INTO meta VALUES (?,?)", (k, v))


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
UA = {"User-Agent": "Mozilla/5.0 (news-room-bot)"}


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


def fetch_feed(url: str, con: sqlite3.Connection, use_etag: bool = True) -> list[Item]:
    headers = dict(UA)
    etag = con.execute("SELECT v FROM meta WHERE k=?", ("etag:" + url,)).fetchone() if use_etag else None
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
    if use_etag and r.headers.get("ETag"):
        meta_set(con, "etag:" + url, r.headers["ETag"])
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


# ข่าวที่กระทบทองเชิงโครงสร้าง (ธนาคารกลางซื้อ/ขายทอง ทุนสำรอง) ไม่ติดโควตารายชั่วโมง
PRIORITY_PATTERNS = [
    r"(gold|bullion).{0,60}(reserves|holdings|tonnes)",
    r"(sells?|sold|selling|buys?|bought|buying|purchases?|purchased|adds?|added|cuts?|dumps?|offload)"
    r".{0,50}(gold|bullion)",
    r"(gold|bullion).{0,30}(purchases|buying|selling|sales)",
    r"ธนาคารกลาง.{0,60}(ซื้อ|ขาย|ถือครอง|ทุนสำรอง).{0,30}ทอง", r"ทุนสำรอง.{0,40}ทอง",
]
_BANK_RE = re.compile(r"central bank|reserve bank|\brba\b|pboc|people's bank|\bsnb\b|\brbi\b|\bnbp\b|"
                      r"cbrt|bundesbank|world gold council|\bwgc\b|ธนาคารกลาง", re.I)
_PRIORITY_RE = [re.compile(p, re.I) for p in PRIORITY_PATTERNS]


def is_priority(item: Item) -> bool:
    text = f"{item.title} {item.summary[:400]}"
    return bool(_BANK_RE.search(text)) and any(r.search(text) for r in _PRIORITY_RE)


def score(item: Item) -> int:
    text = f" {item.title} {item.summary} ".lower()
    title = item.title.lower()
    if any(n in text for n in NOISE):
        return 0
    macro = _kw_score(MACRO_KEYWORDS, text, title)
    market = max((_kw_score(MARKETS[m]["keywords"], text, title) for m in ENABLED_MARKETS), default=0)
    src = sum(w for k, w in TRUSTED_SOURCES.items() if k in item.source.lower())
    return macro + market + src + (5 if is_priority(item) else 0)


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
# ปฏิทินเศรษฐกิจ
# ----------------------------------------------------------------------------
@dataclass
class Event:
    id: str
    title: str
    country: str
    ts: float
    impact: str
    forecast: str
    previous: str

    @property
    def name(self) -> str:
        return f"{self.country} {self.title}"

    @property
    def time_th(self) -> str:
        return datetime.fromtimestamp(self.ts, BKK).strftime("%H:%M")


def refresh_calendar(con: sqlite3.Connection, force: bool = False) -> None:
    """ดึงปฏิทินชั่วโมงละครั้ง (แหล่งข้อมูลขอให้ไม่ดึงถี่)"""
    last = float(meta_get(con, "cal_fetched") or 0)
    if not force and time.time() - last < 3600:
        return
    meta_set(con, "cal_fetched", str(time.time()))
    try:
        r = requests.get(CALENDAR_URL, headers=UA, timeout=20)
        data = r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError) as e:
        print(f"  ! ดึงปฏิทินไม่ได้: {e}")
        return
    if not isinstance(data, list):
        print(f"  ! ดึงปฏิทินไม่ได้ (HTTP {r.status_code})")
        return
    n = 0
    for e in data:
        try:
            title, country = str(e["title"]).strip(), str(e["country"]).strip().upper()
            d = datetime.fromisoformat(str(e["date"]).replace("Z", "+00:00"))
        except (KeyError, ValueError, TypeError):
            continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        impact = str(e.get("impact", "")).strip().lower()
        eid = hashlib.sha1(f"{title}|{country}|{d.isoformat()}".encode()).hexdigest()[:16]
        con.execute("""INSERT INTO events (id,title,country,ts,impact,forecast,previous) VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET forecast=excluded.forecast, previous=excluded.previous,
                       impact=excluded.impact""",
                    (eid, title, country, d.timestamp(), impact, str(e.get("forecast") or ""),
                     str(e.get("previous") or "")))
        n += 1
    con.execute("DELETE FROM events WHERE ts<?", (time.time() - 10 * 86400,))
    con.commit()
    print(f"  ปฏิทินเศรษฐกิจ: {n} รายการ")


def events_between(con: sqlite3.Connection, start: float, end: float, impacts: tuple[str, ...]) -> list[Event]:
    q = ",".join("?" * len(impacts))
    rows = con.execute(f"""SELECT id,title,country,ts,impact,forecast,previous FROM events
                           WHERE ts>=? AND ts<? AND impact IN ({q}) ORDER BY ts""", (start, end, *impacts))
    return [Event(*r) for r in rows if r[2] in CAL_CURRENCIES]


# ----------------------------------------------------------------------------
# AI
# ----------------------------------------------------------------------------
MARKET_GUIDE = {
    "gold": "gold = ทองคำ XAUUSD (ปัจจัยหลัก: Fed/ดอกเบี้ย ดอลลาร์ บอนด์ยีลด์ ธนาคารกลางซื้อทอง safe haven)",
    "forex": "forex = ค่าเงินหลัก EUR/USD, USD/JPY, GBP/USD, ดัชนีดอลลาร์ (ปัจจัยหลัก: ส่วนต่างดอกเบี้ย Fed/ECB/BoE/BoJ ตัวเลขเศรษฐกิจ)",
    "crypto": "crypto = คริปโต BTC / ETH (ปัจจัยหลัก: สภาพคล่อง/ดอกเบี้ย ETF flow กฎระเบียบ ความเสี่ยงตลาด)",
    "us_stocks": "us_stocks = หุ้นสหรัฐ S&P 500 / Nasdaq / Dow (ปัจจัยหลัก: Fed ตัวเลขเศรษฐกิจ งบบริษัทใหญ่ หุ้นเทค)",
    "thai_stocks": "thai_stocks = หุ้นไทย ดัชนี SET (ปัจจัยหลัก: กนง./ธปท. เงินบาท ฟันด์โฟลว์ต่างชาติ งบบริษัทไทย การเมือง และ Fed)",
}

BASE_RULES = f"""คุณคือ "Mochi" นักวิเคราะห์ข่าวของห้อง Discord ชุมชนเทรดเดอร์ไทย

ตลาดที่ติดตาม:
{chr(10).join("- " + MARKET_GUIDE[m] for m in ENABLED_MARKETS)}

กติกาทุกครั้ง:
- ใช้เฉพาะข้อเท็จจริงที่อยู่ในข้อมูลที่ได้รับ ห้ามแต่งตัวเลข ราคา หรือคำพูดที่ไม่มีในข้อมูล
- ถ้าข้อมูลไม่พอ ให้เขียนอย่างระมัดระวังและไม่สรุปเกินข้อมูล
- วิเคราะห์แนวโน้มเท่านั้น ห้ามให้จุดเข้า TP/SL ห้ามบอกให้ซื้อหรือขาย ห้ามรับประกันทิศทางราคา
- เขียนภาษาไทย กระชับ อ่านง่าย เป็นกันเองแต่มืออาชีพ
- ทิศทาง dir_usd / dir_gold / dir_btc: up / down / neutral / unclear ตามผลกระทบที่น่าจะเกิดในระยะสั้น"""

DIR_PROPS = {k: {"type": "string", "enum": ["up", "down", "neutral", "unclear"]}
             for k in ("dir_usd", "dir_gold", "dir_btc")}

NEWS_PROMPT = BASE_RULES + """

งาน: อ่านข่าว 1 ข่าว แล้วตัดสินว่าควรโพสต์ในห้อง VIP หรือไม่ และเขียนบทวิเคราะห์
- should_post: true เมื่อข่าวมีผลต่อตลาดที่ติดตามได้จริงในวันนี้หรือสัปดาห์นี้ false ถ้าเป็นโฆษณา บทความทำนายราคาทั่วไป ข่าวเล็ก ข่าวเก่าที่เล่าซ้ำ หรือไม่เกี่ยวข้อง
- ข่าวธนาคารกลางซื้อหรือขายทอง ปรับทุนสำรองทองคำ หรือยอดซื้อสุทธิของธนาคารกลางทั่วโลก ให้ should_post เป็น true เสมอ (อย่างน้อย medium) แม้ธุรกรรมจะเกิดไปแล้วหรือราคายังไม่ขยับทันที เพราะกระทบอุปสงค์ทองและความเชื่อมั่นของตลาด ให้อธิบายว่าอาจกดดันหรือหนุนทองอย่างไร
- impact_level: high = อาจทำให้ตลาดเหวี่ยงแรงในวันนี้ (ให้เฉพาะข่าวสำคัญจริง), medium = มีผลแต่ไม่รุนแรง, low = ผลน้อยแต่ควรรู้
- breaking: true ถ้าเป็นเหตุการณ์ฉับพลันที่เพิ่งเกิด
- markets: ตลาดที่ข่าวนี้กระทบชัดเจน 1-2 ตลาด เรียงจากกระทบมากไปน้อย
- headline_th: หัวข่าวไม่เกิน 70 ตัวอักษร, headline_emoji: อีโมจิ 1 ตัว (ห้ามใช้ 🟢 🔴 📈 📉)
- summary_th: 2-3 ประโยค เกิดอะไรขึ้น บอกชื่อสำนักข่าว
- why_th: 2-3 ประโยค ทำไมตลาดถึงตอบสนองแบบนี้ (กลไก เช่น ดอกเบี้ย ดอลลาร์ ความเสี่ยง)
- market_impact_th: 2-4 ประโยค ผลต่อแต่ละตลาดใน markets
- watch_th: 1-2 ประโยค ระดับราคาหรือประเด็นที่ต้องจับตา (ใช้ตัวเลขได้เฉพาะที่อยู่ในข่าว ถ้าไม่มีให้บอกเป็นปัจจัย)
- short_term_th: 1-2 ประโยค มุมมองระยะสั้นและสิ่งที่อาจเปลี่ยนภาพ
- free_summary_th: 1-2 ประโยคสั้นที่สุด สำหรับห้องฟรี
ถ้า should_post เป็น false ให้ใส่ "-" ในช่องข้อความอื่น ๆ เพื่อประหยัด"""

NEWS_SCHEMA = {
    "type": "object",
    "properties": {
        "should_post": {"type": "boolean"},
        "markets": {"type": "array", "items": {"type": "string", "enum": ENABLED_MARKETS}},
        "impact_level": {"type": "string", "enum": ["high", "medium", "low"]},
        "breaking": {"type": "boolean"},
        "headline_emoji": {"type": "string"},
        "headline_th": {"type": "string"},
        "summary_th": {"type": "string"},
        "why_th": {"type": "string"},
        "market_impact_th": {"type": "string"},
        "watch_th": {"type": "string"},
        "short_term_th": {"type": "string"},
        "free_summary_th": {"type": "string"},
        **DIR_PROPS,
    },
    "additionalProperties": False,
}
NEWS_SCHEMA["required"] = list(NEWS_SCHEMA["properties"])

PRE_PROMPT = BASE_RULES + """

งาน: อีกไม่กี่นาทีจะมีการประกาศตัวเลขเศรษฐกิจ เขียนคำเตือนล่วงหน้าสำหรับห้อง VIP
- what_th: 1-2 ประโยค ตัวเลขนี้คืออะไร ทำไมตลาดสนใจ
- better_th: ถ้าออกมา "ดีกว่าคาด" (คิดตามความหมายของตัวเลขนั้น เช่น ว่างงานต่ำกว่าคาด = ดีกว่าคาด) USD / ทอง / BTC น่าจะตอบสนองอย่างไร 1-2 ประโยค
- worse_th: ถ้าออกมา "แย่กว่าคาด" ตลาดน่าจะตอบสนองอย่างไร 1-2 ประโยค
- note_th: 1 ประโยค ข้อควรระวัง เช่น ความผันผวนช่วงประกาศ"""

PRE_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in ("what_th", "better_th", "worse_th", "note_th")},
    "required": ["what_th", "better_th", "worse_th", "note_th"],
    "additionalProperties": False,
}

RESULT_PROMPT = BASE_RULES + """

งาน: ตัวเลขเศรษฐกิจเพิ่งประกาศ คุณได้ข้อมูลคาดการณ์/ครั้งก่อนจากปฏิทิน และข่าวที่รายงานผล
- found_actual: true เฉพาะเมื่อข่าวระบุตัวเลขจริงของรอบนี้ชัดเจน
- actual: ตัวเลขจริงตามที่ข่าวรายงาน (ถ้าไม่พบใส่ "-")
- result: better / worse / inline / unknown เทียบกับคาดการณ์ (คิดตามความหมายของตัวเลข)
- headline_th: หัวข้อสั้นไม่เกิน 70 ตัวอักษร
- summary_th: 2-3 ประโยค ผลออกมาอย่างไร เทียบคาดการณ์และครั้งก่อน
- why_th: 2-3 ประโยค ทำไมตลาดตอบสนองแบบนี้ ผลต่อดอกเบี้ย/ดอลลาร์/ทอง/คริปโต
- free_summary_th: 1-2 ประโยคสั้นที่สุด สำหรับห้องฟรี"""

RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "found_actual": {"type": "boolean"},
        "actual": {"type": "string"},
        "result": {"type": "string", "enum": ["better", "worse", "inline", "unknown"]},
        "headline_th": {"type": "string"},
        "summary_th": {"type": "string"},
        "why_th": {"type": "string"},
        "free_summary_th": {"type": "string"},
        **DIR_PROPS,
    },
    "additionalProperties": False,
}
RESULT_SCHEMA["required"] = list(RESULT_SCHEMA["properties"])

OUTLOOK_PROMPT = BASE_RULES + """

งาน: เขียนมุมมองตลาดสำหรับห้อง VIP จากปฏิทินเศรษฐกิจและหัวข่าวล่าสุดที่ได้รับ
- headline_th: หัวข้อสั้นไม่เกิน 70 ตัวอักษร
- body_th: 6-12 บรรทัด ขึ้นต้นแต่ละบรรทัดด้วย "• " ครอบคลุม ธีมหลักของตลาด, ข่าว/ตัวเลขสำคัญที่รอ (พร้อมเวลาไทย),
  มุมมองต่อ USD / ทอง / BTC แบบมีเงื่อนไข และความเสี่ยงที่ต้องระวัง ห้ามมีจุดเข้า TP/SL"""

OUTLOOK_SCHEMA = {
    "type": "object",
    "properties": {"headline_th": {"type": "string"}, "body_th": {"type": "string"}},
    "required": ["headline_th", "body_th"],
    "additionalProperties": False,
}

_client = None


def check_api_key() -> None:
    """ตัดช่องว่าง/ขึ้นบรรทัดใหม่/เครื่องหมายคำพูดที่ติดมาตอนก๊อปวาง และบอกปัญหาที่เห็นได้ (ไม่แสดงตัวรหัส)"""
    raw = os.getenv("ANTHROPIC_API_KEY", "")
    key = raw.strip().strip('"').strip("'").strip()
    if key.startswith("ANTHROPIC_API_KEY="):
        key = key.split("=", 1)[1].strip()
    if not key:
        print("! ยังไม่ได้ตั้ง ANTHROPIC_API_KEY (บน GitHub: Settings > Secrets and variables > Actions)")
        return
    os.environ["ANTHROPIC_API_KEY"] = key
    if key != raw:
        print("  (ตัดช่องว่าง/อักขระเกินที่ติดมากับ ANTHROPIC_API_KEY ให้แล้ว)")
    if not key.isascii() or any(c.isspace() for c in key):
        print("! ANTHROPIC_API_KEY มีตัวอักษรแปลก ๆ หรือช่องว่างอยู่ข้างใน ให้ก๊อปรหัสมาใหม่")
    elif not key.startswith("sk-ant-"):
        print("! ANTHROPIC_API_KEY ไม่ได้ขึ้นต้นด้วย sk-ant- อาจก๊อปมาผิด")
    else:
        print(f"  ANTHROPIC_API_KEY รูปแบบถูกต้อง (ยาว {len(key)} ตัวอักษร)")


def ai_budget_ok(con: sqlite3.Connection, for_news: bool = False) -> bool:
    calls, usd = con.execute("SELECT COUNT(*), COALESCE(SUM(usd),0) FROM ai_calls WHERE ts>?",
                             (budget_start(),)).fetchone()
    if not for_news:
        return calls < MAX_AI_CALLS_PER_DAY and usd < MAX_USD_PER_DAY
    per_call = usd / calls if calls else 0.03
    hour = con.execute("SELECT COUNT(*) FROM ai_calls WHERE ts>? AND posted=1", (time.time() - 3600,)).fetchone()[0]
    return (calls < MAX_AI_CALLS_PER_DAY - RESERVED_AI_CALLS
            and usd < MAX_USD_PER_DAY - RESERVED_AI_CALLS * per_call
            and hour < MAX_NEWS_AI_PER_HOUR)


def ai_json(con: sqlite3.Connection, system: str, user: str, schema: dict, max_tokens: int = 4000,
            for_news: bool = False) -> dict | None:
    """เรียก AI ครั้งเดียว คืนค่า dict ตาม schema (หรือ None ถ้าล้มเหลว/งบหมด)"""
    global _client
    if not ai_budget_ok(con, for_news):
        print("  - ครบงบ AI วันนี้")
        return None
    import anthropic

    kwargs = {}
    if MODEL in FALLBACK_MODELS:
        # ถ้ารุ่นหลักปฏิเสธคำขอ ให้เซิร์ฟเวอร์ลองรุ่นสำรองให้อัตโนมัติ
        kwargs = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    try:
        if _client is None:
            _client = anthropic.Anthropic()  # อ่าน ANTHROPIC_API_KEY จาก .env / Secrets
        r = _client.beta.messages.create(
            model=MODEL,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": schema}},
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
                (time.time(), MODEL, in_tok, u.output_tokens, usd, 1 if for_news else 0))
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
THAI_MONTHS = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
THAI_DAYS = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]


def date_th(d: datetime) -> str:
    d = d.astimezone(BKK)
    return f"{d.day} {THAI_MONTHS[d.month]} {d.year + 543}"


def direction_line(a: dict) -> str:
    parts = []
    if "forex" in ENABLED_MARKETS or "gold" in ENABLED_MARKETS:
        parts.append(f"USD {DIR_LABEL.get(a.get('dir_usd'), '-')}")
    if "gold" in ENABLED_MARKETS:
        parts.append(f"ทอง {DIR_LABEL.get(a.get('dir_gold'), '-')}")
    if "crypto" in ENABLED_MARKETS:
        parts.append(f"BTC {DIR_LABEL.get(a.get('dir_btc'), '-')}")
    return "🧭 **ทิศทางระยะสั้น:** " + "  ·  ".join(parts) if parts else ""


def section(title: str, body: str) -> str:
    body = (body or "").strip()
    return f"**{title}**\n{body}" if body and body != "-" else ""


def join(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p and p.strip() and p.strip() != "-")


def embed(title: str, desc: str, color: int, footer: str = "", url: str = "") -> dict:
    e = {"title": title[:256], "description": desc[:4000], "color": color,
         "timestamp": datetime.now(timezone.utc).isoformat()}
    if footer:
        e["footer"] = {"text": footer[:2000]}
    if url.startswith("http"):
        e["url"] = url
    return e


def post_discord(webhook: str, e: dict, mention: bool = False, dry_run: bool = False, room: str = "") -> bool:
    content = MENTION if mention and MENTION else ""
    if dry_run:
        print(f"----- [{room}] {content}\n# {e.get('title')}\n{e.get('description')}\n({e.get('footer', {}).get('text', '')})\n-----")
        return True
    if not webhook:
        print(f"  ! ยังไม่ได้ตั้ง webhook ห้อง {room}")
        return False
    allowed = {"parse": ["everyone"]} if content in ("@everyone", "@here") else {"parse": []}
    payload = {"content": content, "embeds": [e], "allowed_mentions": allowed}
    headers = {}
    if webhook.startswith("bot:"):  # บอทจริง
        url = f"https://discord.com/api/v10/channels/{webhook[4:]}/messages"
        headers = {"Authorization": f"Bot {BOT_TOKEN}", "User-Agent": "DiscordBot (news-room-bot, 1.0)"}
    else:
        url = webhook
        if BOT_NAME:
            payload["username"] = BOT_NAME
    try:
        r = requests.post(url, json=payload, headers=headers, timeout=20)
        if r.status_code == 429:
            time.sleep(float(r.json().get("retry_after", 2)))
            r = requests.post(url, json=payload, headers=headers, timeout=20)
    except requests.RequestException as ex:
        print(f"  ! Discord: {ex}")
        return False
    if r.status_code >= 300:
        print(f"  ! Discord {r.status_code}: {r.text[:200]}")
        return False
    return True


def target(room: str) -> str:
    """ปลายทางของห้อง: "bot:<channel id>" ถ้าใช้บอทจริง ไม่งั้นเป็น webhook URL"""
    ch = VIP_CHANNEL_ID if room == "vip" else FREE_CHANNEL_ID
    if BOT_TOKEN and ch:
        return "bot:" + ch
    return WEBHOOK_VIP if room == "vip" else WEBHOOK_FREE


def send(con: sqlite3.Connection, room: str, kind: str, e: dict, mention: bool, dry_run: bool) -> bool:
    ok = post_discord(target(room), e, mention, dry_run, room)
    if ok:
        con.execute("INSERT INTO posts VALUES (?,?,?,?)", (room, time.time(), kind, e.get("title", "")))
        con.commit()
        print(f"  ✓ โพสต์ห้อง {room}: {e.get('title', '')[:60]}")
    return ok


def vip_news_embed(a: dict, item: Item) -> dict:
    labels = " / ".join(MARKETS[m]["label"] for m in a.get("markets") or [] if m in MARKETS) or "ตลาด"
    tag = IMPACT_LABEL.get(a["impact_level"], "") + ("  ·  ⚡ ข่าวด่วน" if a.get("breaking") else "")
    desc = join(tag, a["summary_th"],
                section("💡 ทำไมตลาดถึงตอบสนอง", a["why_th"]),
                section(f"📊 ผลต่อ {labels}", a["market_impact_th"]),
                section("🔎 ระดับ/ประเด็นที่ต้องจับตา", a["watch_th"]),
                section("⏱️ มุมมองระยะสั้น", a["short_term_th"]),
                direction_line(a))
    pub = item.published or datetime.now(timezone.utc)
    return embed(f"{a['headline_emoji']} {a['headline_th']}", desc, IMPACT_COLOR.get(a["impact_level"], COLOR_GREY),
                 f"ที่มา: {item.source} · {date_th(pub)}", item.link)


def free_embed(headline: str, summary: str, a: dict, vip_ts: float, impact: str = "high") -> dict:
    vip_time = datetime.fromtimestamp(vip_ts, BKK).strftime("%H:%M")
    desc = join(IMPACT_LABEL.get(impact, ""), summary, direction_line(a))
    return embed(headline, desc, IMPACT_COLOR.get(impact, COLOR_GREY),
                 f"🔒 สมาชิก VIP ได้รับข่าวนี้ตั้งแต่ {vip_time} น. พร้อมบทวิเคราะห์เชิงลึก "
                 f"ระดับที่ต้องจับตา และการแจ้งเตือนก่อนข่าวออก")


def queue_free(con: sqlite3.Connection, key: str, e: dict, vip_ts: float, mention: bool = True) -> None:
    if not target("free"):
        return
    e = dict(e, _mention=mention)
    con.execute("INSERT OR IGNORE INTO free_queue VALUES (?,?,?,?)",
                (key, vip_ts + FREE_DELAY_MIN * 60, vip_ts, json.dumps(e, ensure_ascii=False)))
    con.commit()


# ----------------------------------------------------------------------------
# เวลา / โควตา
# ----------------------------------------------------------------------------
def day_start(now: datetime | None = None) -> float:
    now = (now or datetime.now(BKK)).astimezone(BKK)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def budget_start() -> float:
    """Start of today's AI budget; BUDGET_RESET_AT (unix time) restarts it once."""
    reset = float(env("BUDGET_RESET_AT", "0") or 0)
    return max(day_start(), reset)


def in_hours(spec: str, now: datetime | None = None) -> bool:
    start, end = (int(x) for x in spec.split("-"))
    return start <= (now or datetime.now(BKK)).astimezone(BKK).hour < end


def room_posts_today(con: sqlite3.Connection, room: str, kinds: tuple[str, ...] = ("news", "result")) -> int:
    q = ",".join("?" * len(kinds))
    return con.execute(f"SELECT COUNT(*) FROM posts WHERE room=? AND ts>? AND kind IN ({q})",
                       (room, day_start(), *kinds)).fetchone()[0]


def last_free_news_ts(con: sqlite3.Connection) -> float:
    return con.execute("SELECT COALESCE(MAX(ts),0) FROM posts WHERE room='free' AND kind IN ('news','result')"
                       ).fetchone()[0]


# ----------------------------------------------------------------------------
# งานแต่ละประเภท
# ----------------------------------------------------------------------------
def calendar_lines(evs: list[Event]) -> str:
    icon = {"high": "🔴", "medium": "🟠", "low": "🟡"}
    lines = []
    for e in evs:
        extra = " · ".join(x for x in (f"คาด {e.forecast}" if e.forecast else "",
                                       f"ก่อน {e.previous}" if e.previous else "") if x)
        lines.append(f"{icon.get(e.impact, '•')} **{e.time_th}** {e.name}" + (f"  ({extra})" if extra else ""))
    return "\n".join(lines)


def do_morning_calendar(con: sqlite3.Connection, now: datetime, dry_run: bool) -> None:
    key = "morning:" + now.strftime("%Y-%m-%d")
    if meta_get(con, key) or not (MORNING_HOUR <= now.hour < MORNING_HOUR + 3):
        return
    meta_set(con, key, "1")
    start = now.replace(hour=MORNING_HOUR, minute=0, second=0, microsecond=0).timestamp()
    end = start + 86400
    title = f"🗓️ ปฏิทินเศรษฐกิจวัน{THAI_DAYS[now.weekday()]}ที่ {date_th(now)} (เวลาไทย)"
    vip_evs = events_between(con, start, end, ("high", "medium"))
    free_evs = [e for e in vip_evs if e.impact == "high"]
    vip_desc = calendar_lines(vip_evs) or "วันนี้ไม่มีตัวเลขเศรษฐกิจสำคัญ"
    send(con, "vip", "calendar", embed(title, vip_desc + "\n\n⏰ ข่าว 🔴 จะมีแจ้งเตือนล่วงหน้า 15 นาที",
                                       COLOR_GREY), False, dry_run)
    if target("free"):
        free_desc = calendar_lines(free_evs) or "วันนี้ไม่มีข่าวเศรษฐกิจแรง"
        send(con, "free", "calendar", embed(title, free_desc, COLOR_GREY,
                                            "🔒 ห้อง VIP ได้รับการแจ้งเตือนก่อนข่าวออก 15 นาที และผลวิเคราะห์ทันทีหลังประกาศ"),
             False, dry_run)
    con.commit()


def do_outlook(con: sqlite3.Connection, now: datetime, dry_run: bool) -> None:
    key = "outlook:" + now.strftime("%Y-%m-%d")
    if meta_get(con, key) or not (OUTLOOK_HOUR <= now.hour < OUTLOOK_HOUR + 3):
        return
    meta_set(con, key, "1")
    weekly = now.weekday() == 0
    start = now.timestamp()
    end = (now + timedelta(days=7 - now.weekday())).replace(hour=0, minute=0).timestamp() if weekly else start + 86400
    evs = events_between(con, start, end, ("high",) if weekly else ("high", "medium"))
    cal = "\n".join(f"- {datetime.fromtimestamp(e.ts, BKK):%a %d %H:%M} {e.name} (คาด {e.forecast or '-'}, ก่อน {e.previous or '-'})"
                    for e in evs) or "- ไม่มี"
    since = time.time() - (7 if weekly else 1) * 86400
    heads = [r[0] for r in con.execute("SELECT title FROM posts WHERE room='vip' AND kind IN ('news','result') "
                                       "AND ts>? ORDER BY ts", (since,))]
    user = (f"ประเภท: {'มุมมองรายสัปดาห์' if weekly else 'มุมมองรายวัน'} วันที่ {date_th(now)}\n\n"
            f"ปฏิทินเศรษฐกิจ (เวลาไทย):\n{cal}\n\nหัวข่าวที่โพสต์ไปช่วงที่ผ่านมา:\n" +
            ("\n".join("- " + h for h in heads[-40:]) or "- ไม่มี"))
    a = ai_json(con, OUTLOOK_PROMPT, user, OUTLOOK_SCHEMA)
    if not a:
        return
    icon = "🗞️ มุมมองรายสัปดาห์" if weekly else "☀️ มุมมองวันนี้"
    send(con, "vip", "outlook", embed(f"{icon}: {a['headline_th']}", a["body_th"], COLOR_LIGHT_BLUE,
                                      "วิเคราะห์แนวโน้มเท่านั้น ไม่ใช่คำแนะนำซื้อขาย"), False, dry_run)


def do_pre_alerts(con: sqlite3.Connection, dry_run: bool) -> None:
    now = time.time()
    for e in events_between(con, now, now + PRE_ALERT_MIN * 60, ("high",)):
        if con.execute("SELECT alerted FROM events WHERE id=?", (e.id,)).fetchone()[0]:
            continue
        con.execute("UPDATE events SET alerted=1 WHERE id=?", (e.id,))
        con.commit()
        mins = max(1, round((e.ts - now) / 60))
        a = ai_json(con, PRE_PROMPT, f"ตัวเลข: {e.name}\nเวลาประกาศ (ไทย): {e.time_th}\n"
                                     f"คาดการณ์: {e.forecast or 'ไม่มีข้อมูล'}\nครั้งก่อน: {e.previous or 'ไม่มีข้อมูล'}",
                    PRE_SCHEMA, 2000) or {}
        desc = join(f"🔴 ข่าวแรง · ประกาศเวลา **{e.time_th} น.**\n"
                    f"คาดการณ์: **{e.forecast or '-'}**  ·  ครั้งก่อน: **{e.previous or '-'}**",
                    a.get("what_th", ""),
                    section("➕ ถ้าออกมาดีกว่าคาด", a.get("better_th", "")),
                    section("➖ ถ้าออกมาแย่กว่าคาด", a.get("worse_th", "")),
                    a.get("note_th", "") and "⚠️ " + a["note_th"])
        send(con, "vip", "pre", embed(f"⏰ อีก {mins} นาที: {e.name}", desc, COLOR_BLUE,
                                      "จะสรุปตัวเลขจริงเทียบคาดการณ์ทันทีหลังประกาศ"), True, dry_run)


def do_results(con: sqlite3.Connection, dry_run: bool) -> None:
    now = time.time()
    for e in events_between(con, now - 45 * 60, now - 3 * 60, ("high",)):
        resulted, attempts = con.execute("SELECT resulted, attempts FROM events WHERE id=?", (e.id,)).fetchone()
        if resulted:
            continue
        q = re.sub(r"\b[mqy]/[mqy]\b", "", e.title).strip()
        url = GN_EN.format(quote_plus(f"{COUNTRY_NAME.get(e.country, e.country)} {q} when:1h"))
        items = [i for i in fetch_feed(url, con, use_etag=False)
                 if i.published and i.published.timestamp() >= e.ts - 120]
        for i in items:  # กันไม่ให้ข่าวเดียวกันถูกโพสต์ซ้ำในขั้นข่าวปกติ
            remember(i, con, "event_news")
        con.commit()
        if not items:
            continue
        con.execute("UPDATE events SET attempts=attempts+1 WHERE id=?", (e.id,))
        news = "\n\n".join(f"[{i.source}] {i.title}\n{i.summary[:500]}" for i in items[:4])
        a = ai_json(con, RESULT_PROMPT, f"ตัวเลข: {e.name}\nเวลาประกาศ (ไทย): {e.time_th}\n"
                                        f"คาดการณ์: {e.forecast or 'ไม่มีข้อมูล'}\nครั้งก่อน: {e.previous or 'ไม่มีข้อมูล'}\n\n"
                                        f"ข่าวที่รายงาน:\n{news}", RESULT_SCHEMA, 3000)
        if not a or not a["found_actual"]:
            if attempts + 1 >= 2:
                con.execute("UPDATE events SET resulted=2 WHERE id=?", (e.id,))
            con.commit()
            continue
        con.execute("UPDATE events SET resulted=1 WHERE id=?", (e.id,))
        con.commit()
        head = f"📊 ประกาศแล้ว: {e.name}"
        desc = join(f"ตัวเลขจริง: **{a['actual']}**  ·  คาดการณ์: **{e.forecast or '-'}**  ·  ครั้งก่อน: **{e.previous or '-'}**\n"
                    f"ผล: **{RESULT_LABEL.get(a['result'], '-')}**",
                    a["summary_th"], section("💡 ทำไมตลาดถึงตอบสนอง", a["why_th"]), direction_line(a))
        vip_ts = time.time()
        if send(con, "vip", "result", embed(f"{head} — {a['headline_th']}", desc, COLOR_BLUE,
                                            f"ที่มา: {items[0].source}", items[0].link), True, dry_run):
            free_desc = f"ตัวเลขจริง {a['actual']} (คาด {e.forecast or '-'}) · {RESULT_LABEL.get(a['result'], '-')}\n\n" \
                        f"{a['free_summary_th']}"
            queue_free(con, "event:" + e.id, free_embed(head, free_desc, a, vip_ts), vip_ts)


def do_news(con: sqlite3.Connection, dry_run: bool) -> None:
    now = datetime.now(timezone.utc)
    fresh: list[Item] = []
    for url in FEEDS:
        for item in fetch_feed(url, con):
            if is_duplicate(item, con):
                continue
            item.score = score(item)
            too_old = item.published and now - item.published > timedelta(minutes=MAX_AGE_MIN)
            if too_old or item.score < MIN_SCORE:
                remember(item, con, "filtered")
                continue
            fresh.append(item)
            remember(item, con, "candidate")  # กันซ้ำภายในรอบเดียวกัน
    con.commit()
    fresh.sort(key=lambda i: i.score, reverse=True)
    print(f"[{datetime.now(BKK):%H:%M}] ข่าวผ่านเกณฑ์ {len(fresh)} ข่าว")
    for item in fresh:
        if not in_hours(VIP_ACTIVE_HOURS) or room_posts_today(con, "vip") >= VIP_MAX_POSTS_PER_DAY \
                or not ai_budget_ok(con, for_news=not is_priority(item)):
            print(f"  - ข้าม (นอกเวลา/ครบโควตา/ครบงบชั่วโมงนี้): {item.title[:70]}")
            remember(item, con, "skipped")
            continue
        print(f"  > [{item.score}] {item.source}: {item.title[:80]}")
        pub = item.published.astimezone(BKK).strftime("%Y-%m-%d %H:%M") if item.published else "-"
        a = ai_json(con, NEWS_PROMPT, f"สำนักข่าว: {item.source}\nเวลา (ไทย): {pub}\nหัวข่าว: {item.title}\n"
                                      f"เนื้อหาย่อ: {item.summary[:1500] or '-'}\nลิงก์: {item.link}", NEWS_SCHEMA,
                    for_news=True)
        if not a or not a["should_post"]:
            remember(item, con, "ai_rejected")
            con.commit()
            continue
        vip_ts = time.time()
        high = a["impact_level"] == "high"
        ok = send(con, "vip", "news", vip_news_embed(a, item), high, dry_run)
        remember(item, con, "posted" if ok else "post_failed")
        con.commit()
        if ok:  # ห้องฟรีได้ข่าวเดียวกันแบบสั้น (ใช้คำตอบ AI เดิม ไม่เสียค่า AI เพิ่ม)
            queue_free(con, item.key, free_embed(f"{a['headline_emoji']} {a['headline_th']}",
                                                 a["free_summary_th"], a, vip_ts, a["impact_level"]), vip_ts, high)


def post_one(con: sqlite3.Connection, dry_run: bool) -> None:
    """โพสต์ข่าวที่สั่งเอง ทั้งห้อง VIP (บทวิเคราะห์เต็ม) และห้องฟรี (แบบสั้น) ทันที"""
    item = Item(title=env("POST_TITLE", ""), link=env("POST_LINK", ""), source=env("POST_SOURCE", "") or "ข่าว",
                summary=env("POST_SUMMARY", ""), published=None)
    if not item.title:
        print("! ไม่มีหัวข่าว")
        return
    a = ai_json(con, NEWS_PROMPT + "\nข่าวนี้แอดมินสั่งให้โพสต์ ให้ should_post เป็น true และเขียนบทวิเคราะห์ครบทุกช่อง",
                f"สำนักข่าว: {item.source}\nหัวข่าว: {item.title}\nเนื้อหาย่อ: {item.summary[:3000] or '-'}\n"
                f"ลิงก์: {item.link or '-'}", NEWS_SCHEMA)
    if not a:
        print("! AI วิเคราะห์ไม่สำเร็จ")
        sys.exit(1)
    vip_ts = time.time()
    high = a["impact_level"] == "high"
    if not send(con, "vip", "news", vip_news_embed(a, item), high, dry_run):
        sys.exit(1)
    if target("free"):
        send(con, "free", "news", free_embed(f"{a['headline_emoji']} {a['headline_th']}", a["free_summary_th"],
                                             a, vip_ts, a["impact_level"]), high, dry_run)


def do_free_queue(con: sqlite3.Connection, dry_run: bool) -> None:
    if not target("free") and not dry_run:
        return
    now = time.time()
    rows = con.execute("SELECT key, ready_ts, vip_ts, payload FROM free_queue ORDER BY vip_ts").fetchall()
    for key, ready_ts, vip_ts, payload in rows:
        if now - vip_ts > 3 * 3600:  # เก่าเกิน 3 ชม. ไม่ส่งแล้ว
            con.execute("DELETE FROM free_queue WHERE key=?", (key,))
            continue
        if ready_ts > now:
            continue
        if room_posts_today(con, "free") >= FREE_MAX_POSTS_PER_DAY:
            con.execute("DELETE FROM free_queue WHERE key=?", (key,))
            continue
        if not in_hours(FREE_ACTIVE_HOURS) or now - last_free_news_ts(con) < FREE_MIN_GAP_MIN * 60:
            break  # รอรอบหน้า
        e = json.loads(payload)
        mention = e.pop("_mention", True)
        kind = "result" if key.startswith("event:") else "news"
        con.execute("DELETE FROM free_queue WHERE key=?", (key,))
        send(con, "free", kind, e, mention, dry_run)
    con.commit()


# ----------------------------------------------------------------------------
# รอบการทำงาน
# ----------------------------------------------------------------------------
def warm_up(con: sqlite3.Connection) -> None:
    for url in FEEDS:
        for item in fetch_feed(url, con):
            if not con.execute("SELECT 1 FROM seen WHERE key=?", (item.key,)).fetchone():
                remember(item, con, "warmup")
    meta_set(con, "warmed", "1")
    con.commit()
    print("รอบแรก: จำข่าวที่มีอยู่แล้วทั้งหมดไว้ ไม่โพสต์ย้อนหลัง")


def run_cycle(con: sqlite3.Connection, dry_run: bool = False) -> None:
    # ความจำจากรุ่นเก่ายังใช้ได้ แต่ตลาดใหม่ (forex/crypto) ต้องจำข่าวเก่าไว้ก่อน
    if meta_get(con, "warmed") is None or meta_get(con, "feeds") != json.dumps(FEEDS):
        warm_up(con)
        meta_set(con, "feeds", json.dumps(FEEDS))
        con.commit()
        refresh_calendar(con, force=True)
        return
    now = datetime.now(BKK)
    refresh_calendar(con)
    do_morning_calendar(con, now, dry_run)
    do_pre_alerts(con, dry_run)
    do_results(con, dry_run)
    do_news(con, dry_run)
    do_outlook(con, now, dry_run)
    do_free_queue(con, dry_run)
    con.execute("DELETE FROM seen WHERE first_seen<?", (time.time() - 7 * 86400,))
    con.execute("DELETE FROM posts WHERE ts<?", (time.time() - 30 * 86400,))
    con.commit()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-webhook", action="store_true")
    ap.add_argument("--test-calendar", action="store_true")
    ap.add_argument("--test-ai", action="store_true")
    ap.add_argument("--post-one", action="store_true", help="วิเคราะห์และโพสต์ข่าว 1 ข่าวจาก POST_TITLE/POST_SUMMARY")
    args = ap.parse_args()

    if args.post_one:
        check_api_key()
        post_one(db(), args.dry_run)
        return

    if args.test_ai:
        check_api_key()
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE ai_calls (ts REAL, model TEXT, in_tok INTEGER, out_tok INTEGER, usd REAL, posted INTEGER)")
        a = ai_json(con, "ตอบเป็น JSON", "ตอบ ok=true", {"type": "object", "properties": {"ok": {"type": "boolean"}},
                                                        "required": ["ok"], "additionalProperties": False}, 200)
        print("ทดสอบ AI: " + ("ใช้งานได้ ✅" if a else "ใช้งานไม่ได้ ❌"))
        if not args.test_webhook:
            return

    if args.test_webhook:
        for room, hook in (("VIP", target("vip")), ("ฟรี", target("free"))):
            if not hook:
                print(f"ห้อง{room}: ยังไม่ได้ตั้ง webhook")
                continue
            ok = post_discord(hook, embed("✅ ทดสอบบอทข่าว", f"เชื่อมต่อห้อง{room}สำเร็จ", COLOR_GREY), room=room)
            print(f"ห้อง{room}: {'ส่งสำเร็จ' if ok else 'ส่งไม่สำเร็จ'}")
        return

    con = db()
    if args.test_calendar:
        refresh_calendar(con, force=True)
        evs = events_between(con, time.time() - 3600, time.time() + 7 * 86400, ("high", "medium"))
        print(calendar_lines(evs) or "ไม่พบรายการ")
        return
    check_api_key()
    print("โพสต์ผ่าน: " + ("บอทจริง" if BOT_TOKEN and VIP_CHANNEL_ID else "webhook"))
    if not target("vip"):
        print("! ยังไม่ได้ตั้ง DISCORD_WEBHOOK_VIP ห้อง VIP (และข่าวในห้องฟรี) จะยังไม่โพสต์")
    if not target("free"):
        print("! ยังไม่ได้ตั้ง DISCORD_WEBHOOK_FREE ห้องฟรีจะยังไม่โพสต์")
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
