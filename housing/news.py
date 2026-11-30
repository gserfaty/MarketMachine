"""Economic and housing headlines from free RSS feeds, with rule-based impact notes. No Streamlit import."""
from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

UA = "Mozilla/5.0 (compatible; RSS reader)"
_GN = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="
FEEDS = [(f"Google News: {q}", _GN + quote_plus(q + " when:3d")) for q in (
    "housing market", "mortgage rates", "Federal Reserve interest rates", "inflation CPI", "jobs report")] + [
    ("Federal Reserve", "https://www.federalreserve.gov/feeds/press_all.xml")]
MAX_AGE = timedelta(hours=72)

# crypto, forex and opinion outlets (substring match on the lowercase source name) and opinion headlines
BLOCKED_SOURCES = ("coingape", "tokenpost", "eurasia review", "crypto", "coin", "kucoin", "forex", "fxstreet", "fxempire",
                   "tradingview", "traders union", "tradingkey", "tradingpedia", "tradingnews", "asktraders", "gotrade", "cryptorank")
_OPINION = r"op-?ed|\bopinion\b|commentary"

# theme -> keyword regex; checked in this order, first match wins
THEMES = {
    "mortgage rates": r"mortgage|refinanc",
    "Fed and interest rates": r"\bfed\b|federal reserve|fomc|powell|interest rates?|rate (cut|hike)s?|treasury yield|10-year yield",
    "inflation": r"inflation|\bcpi\b|\bpce\b|consumer prices|producer prices",
    "jobs and economy": r"\bjobs?\b|payroll|unemployment|jobless|labor market|hiring|layoff|\bgdp\b|recession",
    "construction": r"housing starts|building permits|homebuild|home ?builder|construction|new[- ]home",
    "inventory": r"inventory|listings|housing supply|homes for sale",
    "home sales": r"home sales|existing[- ]home|pending home|housing demand|homebuyers?",
    "home prices": r"home prices?|house prices?|home values?|housing prices?|case-shiller|housing market|real estate",
    "policy": r"tariff|housing (bill|policy|act)|fannie|freddie|fhfa|property tax|capital gains|housing affordability",
}
_UP = r"\b(ris(e|es|ing)|rose|hik(e|es|ed)|jump(s|ed)?|surg(e|es|ed)|climb(s|ed)?|higher|increas\w*|spik\w*|accelerat\w*|hotter|soar\w*)\b"
_DOWN = r"\b(fall(s|ing)?|fell|drop(s|ped)?|cuts?|eas(e|es|ed|ing)|slump\w*|declin\w*|lower|slid(e|es)?|cool\w*|slow\w*|dip(s|ped)?|plung\w*|sink\w*)\b"

_FOREIGN = (r"australia|\bu\.?k\b|britain|british|(?<!new )england|canad|\bchina\b|chinese|india\b|indian\b|kenya|europe|\becb\b|eurozone|euro zone|japan|\bboj\b|"
            r"germany|france|new zealand|\brba\b|bank of england|bank of canada|singapore|hong kong|dubai|nigeria|south africa|brazil|(?<!new )mexico|\bturkey\b(?! hill)|\bkorea\b")
_US = r"\bu\.?s\.?\b|america|\bfed\b|federal reserve|fomc|fannie|freddie|fhfa|wall street"

NOTES = {
    ("mortgage rates", "up"): "Higher mortgage rates may raise monthly payments and cool buyer demand.",
    ("mortgage rates", "down"): "Lower mortgage rates could cut monthly payments and bring buyers back.",
    ("mortgage rates", None): "Mortgage rates set monthly payments, so moves can shift what buyers afford.",
    ("Fed and interest rates", "up"): "Higher rates may push mortgage rates up and slow buying.",
    ("Fed and interest rates", "down"): "Falling rates could ease mortgage rates over time, though lenders do not always follow.",
    ("Fed and interest rates", None): "Fed decisions can move mortgage rates, which affect affordability and demand.",
    ("inflation", "up"): "Hotter inflation may keep rates higher for longer, which could weigh on affordability.",
    ("inflation", "down"): "Cooling inflation could make rate cuts more likely, which may help affordability.",
    ("inflation", None): "Inflation shapes Fed rate decisions, which feed into mortgage rates.",
    ("jobs and economy", "up"): "A strong job market can support buyer demand, but may also keep rates elevated.",
    ("jobs and economy", "down"): "A weaker job market may reduce demand and could lead to lower rates.",
    ("jobs and economy", None): "Jobs and income drive who can afford to buy and may influence Fed decisions.",
    ("home prices", "up"): "Rising prices could squeeze buyers and favor sellers.",
    ("home prices", "down"): "Softer prices may help buyers and could reduce sellers' leverage.",
    ("home prices", None): "Price trends affect what buyers pay and how much equity owners have.",
    ("home sales", "up"): "More sales may signal stronger demand, which could support prices.",
    ("home sales", "down"): "Fewer sales may signal weaker demand, which could slow price growth.",
    ("home sales", None): "Sales volume gauges demand and can hint at where prices are heading.",
    ("inventory", "up"): "More homes for sale may give buyers more choice and ease price pressure.",
    ("inventory", "down"): "Fewer homes for sale could keep competition and prices up.",
    ("inventory", None): "The supply of homes for sale is a key driver of price pressure.",
    ("construction", "up"): "More building could add supply over time and ease price pressure.",
    ("construction", "down"): "Less building may keep supply tight and support prices.",
    ("construction", None): "Construction activity affects future housing supply.",
    ("policy", None): "Policy changes can affect housing costs and demand, depending on the details.",
}


@dataclass(frozen=True)
class Story:
    title: str
    link: str
    source: str
    published: datetime  # timezone-aware UTC


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read()


def parse_rss(xml: bytes | str, default_source: str = "") -> list[Story]:
    """Parse RSS items into Stories (headline, link, source, date only; descriptions are ignored)."""
    out = []
    for item in ET.fromstring(xml).iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        src = item.find("source")
        source = (src.text or "").strip() if src is not None and src.text else default_source
        if src is not None and source and title.endswith(" - " + source):
            title = title[: -len(source) - 3].rstrip()  # Google News appends the outlet name
        try:
            dt = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (TypeError, ValueError):
            continue
        dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        if title and link.startswith("http"):
            out.append(Story(title, link, source, dt))
    return out


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", title.lower()).strip()


def is_relevant(title: str) -> bool:
    if re.search(_FOREIGN, title, re.I) and not re.search(_US, title, re.I):
        return False  # about another country's market
    return any(re.search(p, title, re.I) for p in THEMES.values())


def select(stories: list[Story], now: datetime | None = None, limit: int = 10) -> list[Story]:
    """Recent, relevant, de-duplicated stories, newest first."""
    now = now or datetime.now(timezone.utc)
    seen, out = set(), []
    for s in sorted(stories, key=lambda s: s.published, reverse=True):
        key = _norm(s.title)[:60]
        age = now - s.published
        if key in seen or any(b in s.source.lower() for b in BLOCKED_SOURCES) or re.search(_OPINION, s.title, re.I) or age > MAX_AGE or age < -timedelta(hours=1) or not is_relevant(s.title):
            continue
        seen.add(key)
        out.append(s)
    return out[:limit]


_NEG_JOBS = r"unemployment|jobless|layoffs?|job cuts|job losses|lays? off"


def classify(title: str) -> tuple[str | None, str | None]:
    """(theme, direction) for a headline; direction is 'up', 'down' or None."""
    theme = next((t for t, p in THEMES.items() if re.search(p, title, re.I)), None)
    up, down = re.search(_UP, title, re.I), re.search(_DOWN, title, re.I)
    if up and down:  # mixed signals: do not guess
        return theme, None
    direction = "up" if up else "down" if down else None
    if theme == "jobs and economy" and direction and re.search(_NEG_JOBS, title, re.I):
        direction = "down" if direction == "up" else "up"  # rising unemployment = weaker labor market
    return theme, direction


def impact_note(title: str, mortgage_rate: float | None = None) -> str | None:
    """Short hedged note for a headline, or None when no theme matches."""
    theme, direction = classify(title)
    if theme is None:
        return None
    note = NOTES.get((theme, direction)) or NOTES[(theme, None)]
    if theme == "mortgage rates" and mortgage_rate:
        note += f" The latest 30-year average is {mortgage_rate:.2f}%."
    return note


def fetch_all(now: datetime | None = None) -> tuple[list[Story], int]:
    """Fetch every feed in parallel. Returns (selected stories, number of feeds that failed)."""
    def one(feed):
        try:
            return parse_rss(_fetch(feed[1]), feed[0])
        except Exception:
            return None
    with ThreadPoolExecutor(len(FEEDS)) as ex:
        results = list(ex.map(one, FEEDS))
    ok = [r for r in results if r is not None]
    return select([s for r in ok for s in r], now), len(results) - len(ok)
