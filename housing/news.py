"""North American housing headlines from free RSS feeds, with rule-based impact notes. No Streamlit import."""
from __future__ import annotations

import html
import re
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus, urljoin, urlparse

UA = "Mozilla/5.0 (compatible; RSS reader)"
_GN = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="
_GN_CA = "https://news.google.com/rss/search?hl=en-CA&gl=CA&ceid=CA:en&q="
# direct publisher feeds first (source name = the feed name), Google News searches as the broad secondary source
FEEDS = [
    ("The New York Times", "https://rss.nytimes.com/services/xml/rss/nyt/RealEstate.xml"),
    ("CNBC", "https://www.cnbc.com/id/10000115/device/rss/rss.html"),
    ("HousingWire", "https://www.housingwire.com/feed/"),
    ("Redfin", "https://www.redfin.com/news/feed/"),
    ("Realtor.com", "https://www.realtor.com/news/feed/"),
    ("Mortgage News Daily", "https://www.mortgagenewsdaily.com/rss/news"),
    ("The Globe and Mail", "https://www.theglobeandmail.com/arc/outboundfeeds/rss/category/real-estate/"),
    ("CBC", "https://www.cbc.ca/webfeed/rss/rss-business"),
    ("Calculated Risk", "https://www.calculatedriskblog.com/feeds/posts/default"),
] + [(f"Google News: {q}", _GN + quote_plus(q + " when:3d")) for q in (
    "housing market", "mortgage rates", "home sales inventory", "homebuilders housing starts", "Fed mortgage rates housing")] + [
    (f"Google News: {q}", _GN_CA + quote_plus(q + " when:3d")) for q in (
    "Canada housing market", "Canada mortgage rates Bank of Canada", "Canada home prices rents")]
# ponytail: The Real Deal, Inman and Financial Post were checked and skipped (403 / HTML), add when they serve RSS
MAX_AGE = timedelta(hours=72)
THEME_CAP = 2
SIMILARITY = 0.5  # Jaccard threshold on content words for 'same story'
MIN_GOOD = 8  # include tier-3 sources only when fewer tier 1-2 stories exist

# crypto, forex and opinion outlets (substring match on the lowercase source name) and opinion headlines
BLOCKED_SOURCES = ("coingape", "tokenpost", "eurasia review", "crypto", "coin", "kucoin", "forex", "fxstreet", "fxempire",
                   "tradingview", "traders union", "tradingkey", "tradingpedia", "tradingnews", "asktraders", "gotrade", "cryptorank")
_OPINION = r"op-?ed|\bopinion\b|commentary"
# daily rate-table posts, celebrity and decor pieces are not market news
_NOISE = (r"rates today|today.s (mortgage|refinance)|compare (today|mortgage)|rates chart|current \w+( \w+)? mortgage|"
          r"celebrit|melania|mansion|christmas|holiday|decor|white house|star (lists|sells|buys)|dream home|\bpets?\b|homes? for sale in")

# source tiers (regex on the lowercase source name): 1 = most highly regarded, 2 = solid, 3 = everything else
TIER1 = (r"reuters|associated press|\bap\b|ap news|bloomberg|wall street journal|\bwsj\b|new york times|nytimes|washington post|financial times|\bft\b|"
         r"globe and mail|\bcbc\b|financial post|\bnpr\b")
TIER2 = (r"cnbc|marketwatch|barron|axios|fortune|forbes|\bcnn\b|\bcbs\b|\babc news|\bnbc|yahoo|fox business|bankrate|housingwire|real deal|inman|"
         r"realtor\.com|redfin|zillow|mortgage news daily|calculated risk")


def tier(source: str) -> int:
    s = source.lower()
    return 1 if re.search(TIER1, s) else 2 if re.search(TIER2, s) else 3


# theme -> keyword regex; checked in this order, first match wins
THEMES = {
    "mortgage rates": r"mortgage|refinanc",
    "Fed and interest rates": r"\bfed\b|federal reserve|fomc|powell|interest rates?|rate (cut|hike)s?|treasury yield|10-year yield",
    "inflation": r"inflation|\bcpi\b|\bpce\b|consumer prices|producer prices",
    "jobs and economy": r"\bjobs?\b|payroll|unemployment|jobless|labor market|hiring|layoff|\bgdp\b|recession",
    "construction": r"housing starts|building permits|homebuild|home ?builder|construction|new[- ]home",
    "rents": r"\brents?\b|rental (market|prices?|housing|vacanc\w*|apartments?|rates?)|renters?|landlords?|tenants?",
    "inventory": r"inventory|listings|housing supply|homes for sale",
    "home sales": r"home sales|existing[- ]home|pending home|housing demand|homebuyers?",
    "home prices": r"home prices?|house prices?|home values?|housing prices?|case-shiller|housing market|real estate",
    "policy": r"tariff|housing (bill|policy|act)|fannie|freddie|fhfa|property tax|capital gains|housing affordability",
}
_UP = r"\b(ris(e|es|ing)|rose|hik(e|es|ed)|jump(s|ed)?|surg(e|es|ed)|climb(s|ed)?|higher|increas\w*|spik\w*|accelerat\w*|hotter|soar\w*)\b"
_DOWN = r"\b(fall(s|ing)?|fell|drop(s|ped)?|cuts?|eas(e|es|ed|ing)|slump\w*|declin\w*|lower|slid(e|es)?|cool\w*|slow\w*|dip(s|ped)?|plung\w*|sink\w*)\b"

_FOREIGN = (r"australia|\bu\.?k\b|britain|british(?! columbia)|(?<!new )england|\bchina\b|chinese|india\b|indian\b|kenya|europe|\becb\b|eurozone|euro zone|japan|\bboj\b|"
            r"germany|france|new zealand|\brba\b|bank of england|taiwan|singapore|cape town|johannesburg|philippines|pakistan|ireland|spain|italy|netherlands|sweden|hong kong|dubai|nigeria|south africa|brazil|(?<!new )mexico|\bturkey\b(?! hill)|\bkorea\b")
# a headline must be about housing or mortgages; Fed / Bank of Canada / jobs / inflation stories only count when they say so
_HOUSING = (r"housing|house[- ](prices?|market|sales?|hunt\w*|flip\w*)|mortgage|refinanc|real estate|home ?(prices?|sales?|values?|buyers?|builders?|loans?|ownership|owners?|equity|insurance)|"
            r"homes? (for sale|sold|sales)|first-time buyers?|\brents?\b|rental (market|prices?|housing|vacanc\w*|apartments?|rates?)|renters?|landlords?|tenants?|condos?|property (tax|market|values?)|"
            r"fannie|freddie|fhfa|zillow|redfin|realtor|\bcmhc\b|\bhud\b|foreclos|building permits|new[- ]home|listings|inventory of homes")
_CA = (r"canad|\bcmhc\b|toronto|vancouver|montreal|calgary|ottawa|edmonton|winnipeg|ontario|alberta|quebec|british columbia|\bb\.?c\.?\b|\bgta\b|"
       r"\bcrea\b|\btrreb\b|\btrso\b|loonie")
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
    ("rents", "up"): "Rising rents may squeeze renters and push some toward buying, while supporting landlords.",
    ("rents", "down"): "Softer rents may ease costs for renters and could reduce the pull toward buying.",
    ("rents", None): "Rents shape housing costs for renters and the buy-versus-rent choice.",
    ("policy", None): "Policy changes can affect housing costs and demand, depending on the details.",
}


@dataclass(frozen=True)
class Story:
    title: str
    link: str
    source: str
    published: datetime  # timezone-aware UTC
    image: str = ""  # hotlinked http(s) thumbnail URL, or ""


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read(5_000_000)  # cap: real feeds are well under 1 MB


def _fetch_page(url: str) -> str:
    """First 200 KB of an article page (short timeout), for og:image."""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=4) as r:
        return r.read(200_000).decode("utf-8", "ignore")


_MRSS = "{http://search.yahoo.com/mrss/}"
_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"


def _http(url: str | None) -> str:
    url = html.unescape((url or "").strip())
    return url if re.match(r"https?://", url, re.I) else ""


def _item_image(item) -> str:
    """Best image URL in an RSS item: media:content / media:thumbnail / enclosure, else the first <img> in the body."""
    cands = []  # (width, url); smallest image of at least 400 px wide is plenty for a thumbnail
    for el in item.iter():
        if el.tag in (_MRSS + "content", _MRSS + "thumbnail", "enclosure"):
            kind = (el.get("type") or el.get("medium") or "").lower()
            url = _http(el.get("url"))
            is_img = el.tag.endswith("thumbnail") or kind.startswith("image") or (not kind and re.search(r"\.(jpe?g|png|webp)(\?|$)", url, re.I))
            if url and is_img:
                cands.append((int(el.get("width") or 0), url))
    if cands:
        big = [c for c in cands if c[0] >= 400]
        return min(big)[1] if big else max(cands)[1]
    for body in (item.findtext(_CONTENT), item.findtext("description")):
        m = re.search(r"<img[^>]+src=[\"']([^\"']+)", body or "", re.I)
        if m and _http(m[1]):
            return _http(m[1])
    return ""


def parse_rss(xml: bytes | str, default_source: str = "") -> list[Story]:
    """Parse RSS items into Stories (headline, link, source, date, image URL; descriptions are never kept)."""
    out = []
    root = ET.fromstring(xml)
    if root.tag.endswith("}feed"):  # Atom
        a = "{http://www.w3.org/2005/Atom}"
        for e in root.iter(a + "entry"):
            link = next((l.get("href", "") for l in e.iter(a + "link") if l.get("rel", "alternate") == "alternate"), "")
            try:
                dt = datetime.fromisoformat((e.findtext(a + "published") or e.findtext(a + "updated") or "").replace("Z", "+00:00")).astimezone(timezone.utc)
            except ValueError:
                continue
            m = re.search(r"<img[^>]+src=[\"']([^\"']+)", html.unescape(e.findtext(a + "content") or ""), re.I)
            title = (e.findtext(a + "title") or "").strip()
            if title and link.startswith("http"):
                out.append(Story(html.unescape(title), link, default_source, dt, _http(m[1]) if m else ""))
        return out
    for item in root.iter("item"):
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
            out.append(Story(html.unescape(title), link, source, dt, _item_image(item)))
    return out


def og_image(page: str, base: str) -> str:
    """og:image / twitter:image URL from article HTML ('' if none or not http(s))."""
    for tag in re.findall(r"<meta\s[^>]*>", page, re.I):
        if re.search(r"(property|name)=[\"'](og:image|twitter:image)(:src)?[\"']", tag, re.I):
            m = re.search(r"content=[\"']([^\"']+)", tag, re.I)
            if m and _http(urljoin(base, html.unescape(m[1]))):
                return _http(urljoin(base, html.unescape(m[1])))
    return ""


def add_images(stories: list[Story]) -> list[Story]:
    """Fill missing images from the article page (direct publisher links only; Google News redirects are skipped)."""
    def one(s):
        if s.image or _is_google(s):
            return s
        try:
            return replace(s, image=og_image(_fetch_page(s.link), s.link))
        except Exception:
            return s
    with ThreadPoolExecutor(12) as ex:
        return list(ex.map(one, stories[:12])) + stories[12:]


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", title.lower()).strip()


_STOP = set("the a an and or of to in on for as at by with from is are was be its it this that after amid new says say will could may what how why".split())


def _tokens(title: str) -> set[str]:
    return {w.rstrip("s") for w in _norm(title).split() if w not in _STOP and len(w) > 2}


def similar(a: str, b: str, threshold: float = SIMILARITY) -> bool:
    """Same event? Jaccard overlap of content words."""
    ta, tb = _tokens(a), _tokens(b)
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) >= threshold


_MARKET = (r"home prices?|house prices?|home values?|home sales|existing[- ]home|pending home|new[- ]home sales|inventory|rents?\b|rental|"
           r"mortgage rates?|affordab|housing starts|building permits|foreclos|delinquen|homebuilders?|housing market|case-shiller|listings")
_TRADE = (r"nominees?|appoints?|\bhires?\b|names? (a |new )?(ceo|president|chief|head)|picks? up|acquires?|acquisition|partners? with|launch(es)? |"
          r"webinar|podcast|capital markets|\bceo\b|committee|rebrands?|promotes?|joins? ")


def relevance(title: str) -> int:
    """Market-news score: boosts price/sales/rate/supply stories, penalises trade, personnel and corporate items."""
    return 2 * bool(re.search(_MARKET, title, re.I)) + bool(re.search(r"\bfed\b|bank of canada|federal reserve", title, re.I)) - 3 * bool(re.search(_TRADE, title, re.I))


def is_canadian(title: str, source: str = "") -> bool:
    return bool(re.search(_CA, title, re.I) or re.search(r"globe and mail|\bcbc\b|financial post", source, re.I))


def is_relevant(title: str) -> bool:
    if re.search(_FOREIGN, title, re.I) and not re.search(_US, title, re.I):
        return False  # about another country's market
    return bool(re.search(_HOUSING, title, re.I))


def _is_google(s: Story) -> bool:
    return urlparse(s.link).netloc.endswith("news.google.com")  # redirect links: no cheap image


def dedupe(stories: list[Story]) -> tuple[list[Story], dict[Story, list[Story]]]:
    """Merge headlines about the same event, keeping the best source tier, then a direct link, then the newest. Returns (kept, {kept: dropped})."""
    kept: list[Story] = []
    merged: dict[Story, list[Story]] = {}
    for s in sorted(stories, key=lambda s: (tier(s.source), not s.image, _is_google(s), -s.published.timestamp())):
        win = next((k for k in kept if similar(k.title, s.title)), None)
        if win is None:
            kept.append(s)
        else:
            merged.setdefault(win, []).append(s)
    return kept, merged


def select(stories: list[Story], now: datetime | None = None, limit: int = 12) -> list[Story]:
    """Recent, relevant, de-duplicated stories (tiers 1-2 preferred), newest first."""
    now = now or datetime.now(timezone.utc)
    ok = [s for s in stories if not re.search(r"\buk\b|australia|india|\bnz\b|south africa", s.source, re.I) and not any(b in s.source.lower() for b in BLOCKED_SOURCES) and not re.search(_OPINION + "|" + _NOISE, s.title, re.I)
          and -timedelta(hours=1) <= now - s.published <= MAX_AGE and is_relevant(s.title)]
    kept, merged = dedupe(ok)
    kept = [replace(k, image=next((d.image for d in merged.get(k, []) if d.image), "")) if not k.image else k for k in kept]  # borrow a duplicate's image
    good = [s for s in kept if tier(s.source) < 3]
    pool = good if len(good) >= MIN_GOOD else kept  # tier-3 only fills in when tiers 1-2 are thin
    pool = [s for s in pool if relevance(s.title) >= 0]
    out, per_theme = [], {}
    for s in sorted(pool, key=lambda s: (-relevance(s.title), tier(s.source), not s.image, -s.published.timestamp())):
        theme = classify(s.title)[0]
        if theme is None or per_theme.get(theme, 0) < THEME_CAP:  # cap repeats (e.g. daily rate recaps) so the page covers more topics
            per_theme[theme] = per_theme.get(theme, 0) + 1
            out.append(s)
    return sorted(out[:limit], key=lambda s: s.published, reverse=True)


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


def impact_note(title: str, mortgage_rate: float | None = None, canada: bool = False) -> str | None:
    """Short hedged note for a headline, or None when no theme matches. Canadian stories skip US-specific wording."""
    theme, direction = classify(title)
    if theme is None:
        return None
    note = NOTES.get((theme, direction)) or NOTES[(theme, None)]
    if canada:
        return re.sub(r"\bFed\b", "central bank", note.replace("Fed decisions", "Central bank decisions"))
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
    return add_images(select([s for r in ok for s in r], now)), len(results) - len(ok)
