"""
Kairalz Market News Alert (code only, no AI)

- RSS news + official RBI / SEBI feeds (regulator items go first)
- Category by keywords
- Tamil translation (deep-translator, free) with finance terms kept in English
- Positive / Negative sectors ONLY when a clear rule matches
- Telegram HTML mode (no more Markdown errors)

Env vars:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID  (required)
  DRY_RUN=1   -> print messages, do not send, do not touch seen_news.json
"""
import hashlib
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

try:
    from deep_translator import GoogleTranslator
except Exception:  # noqa: BLE001
    GoogleTranslator = None

# (name, url, official_regulator)
RSS_FEEDS = [
    ("RBI Press Releases", "https://www.rbi.org.in/pressreleases_rss.xml", True),
    ("RBI Notifications", "https://www.rbi.org.in/notifications_rss.xml", True),
    ("SEBI", "https://www.sebi.gov.in/sebirss.xml", True),
    ("Economic Times Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms", False),
    ("Economic Times Stocks", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms", False),
    ("Hindu BusinessLine Markets", "https://www.thehindubusinessline.com/markets/feeder/default.rss", False),
    ("Financial Express Market", "https://www.financialexpress.com/market/feed/", False),
    ("Google News India Markets",
     "https://news.google.com/rss/search?q=Indian+stock+market+Nifty+RBI+FII+earnings&hl=en-IN&gl=IN&ceid=IN:en", False),
    ("Google News RBI/SEBI",
     "https://news.google.com/rss/search?q=RBI+OR+SEBI+announces+when:1d&hl=en-IN&gl=IN&ceid=IN:en", False),
]

SKIP_TITLE_PATTERNS = (
    "share price highlights",
    "stock price history",
    "share price live updates",
    "live updates:",
    "check details",
    "how many do you own",
)

MARKET_KEYWORDS = (
    "nifty", "sensex", "bank nifty", "rbi", "repo", "fii", "fpi", "dii",
    "ipo", "earnings", "q1", "q2", "q3", "q4", "dividend", "sebi",
    "stock", "stocks", "equity", "futures", "options", "f&o",
    "crude", "oil", "rupee", "inflation", "gdp", "budget",
    "defence", "pharma", "auto", "metal", "banking", "bank", "market",
    "iran", "israel", "hormuz", "opec", "ceasefire", "tariff", "tariffs",
    "sanctions", "fed", "gold", "copper", "usfda", "brent", "war",
)
_MARKET_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(k) for k in MARKET_KEYWORDS) + r")(?![A-Za-z0-9])",
    re.I,
)

# These stay in English inside the Tamil text
KEEP_TERMS = [
    "Bank Nifty", "GIFT Nifty", "Nifty 50", "Nifty", "Sensex", "NSE", "BSE", "RBI", "SEBI",
    "FII", "FPI", "DII", "IPO", "F&O", "GDP", "CPI", "MPC", "OPEC", "ETF",
    "crude oil", "Brent crude", "Brent", "WTI", "dividend", "bonus", "stock split",
    "record date", "buyback", "repo rate", "board meeting", "listing", "mutual fund",
    "Nasdaq", "Dow Jones", "S&P 500", "Wall Street", "Fed", "US Fed", "Hormuz",
    "Q1", "Q2", "Q3", "Q4", "EBITDA", "NBFC", "PSU", "USFDA",
]
_KEEP_RE = re.compile(
    r"(?<![A-Za-z0-9])(" + "|".join(re.escape(t) for t in sorted(KEEP_TERMS, key=len, reverse=True)) + r")(?![A-Za-z0-9])",
    re.I,
)

STATE_FILE = "seen_news.json"
MAX_ITEMS_PER_RUN = 10
MAX_AGE_HOURS = 8             # normal news older than this is skipped
MAX_AGE_HOURS_OFFICIAL = 36   # RBI / SEBI
MAX_UNDATED_PER_FEED = 5      # feeds without dates: take only the newest few
SEND_DELAY_SEC = 1.0
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


# --------------------------------------------------------------------------
# state
# --------------------------------------------------------------------------
def clean_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def load_state() -> tuple[list[str], set[str]]:
    if not os.path.exists(STATE_FILE):
        return [], set()
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            ids = [str(x) for x in data]
            return ids, set(ids)
        if isinstance(data, dict):
            ids = [str(x) for x in data.get("seen_ids", []) if isinstance(x, (str, int))]
            return ids, set(ids)
    except Exception as exc:  # noqa: BLE001
        print(f"[State] Warning reading {STATE_FILE}: {exc}")
    return [], set()


def save_state(seen_ids: list[str]) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"seen_ids": seen_ids[-2000:]}, f, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------
# fetch
# --------------------------------------------------------------------------
def parse_dt(raw: str | None):
    if not raw:
        return None
    raw = raw.strip()
    dt = None
    try:
        dt = parsedate_to_datetime(raw)
    except Exception:  # noqa: BLE001
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except Exception:  # noqa: BLE001
            return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def fetch_rss_items() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_in_run: set[str] = set()
    headers = {"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml, */*"}
    now_utc = datetime.now(timezone.utc)

    for source_name, feed_url, official in RSS_FEEDS:
        try:
            req = urllib.request.Request(feed_url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                xml_data = resp.read()
            root = ET.fromstring(xml_data)
        except Exception as exc:  # noqa: BLE001
            print(f"[RSS] Failed fetching {source_name}: {exc}")
            continue

        undated_taken = 0
        for elem in root.iter():
            tag = elem.tag.split("}")[-1].lower()
            if tag not in ("item", "entry"):
                continue

            title = link = summary = guid = pub_raw = ""
            for child in elem:
                ctag = child.tag.split("}")[-1].lower()
                text = (child.text or "").strip()
                if ctag == "title" and not title:
                    title = clean_html(text)
                elif ctag == "link":
                    if text:
                        link = text
                    elif child.attrib.get("href"):
                        link = child.attrib["href"].strip()
                elif ctag in ("description", "summary") and not summary:
                    summary = clean_html(text)
                elif ctag in ("guid", "id") and not guid:
                    guid = text
                elif ctag in ("pubdate", "published", "updated", "date") and not pub_raw:
                    pub_raw = text

            if not title:
                continue
            if any(p in title.lower() for p in SKIP_TITLE_PATTERNS):
                continue
            if not official and not _MARKET_RE.search(f"{title} {summary}"):
                continue

            published = parse_dt(pub_raw)
            if published:
                age = now_utc - published
                limit = MAX_AGE_HOURS_OFFICIAL if official else MAX_AGE_HOURS
                if age > timedelta(hours=limit):
                    continue
            else:
                if undated_taken >= MAX_UNDATED_PER_FEED:
                    continue
                undated_taken += 1

            # same id scheme as the old bot -> old seen_news.json keeps working
            unique_basis = guid or link or title
            item_id = hashlib.sha256(unique_basis.encode("utf-8")).hexdigest()[:16]
            if item_id in seen_in_run:
                continue
            seen_in_run.add(item_id)

            items.append(
                {
                    "id": item_id,
                    "title": title,
                    "summary": summary[:450],
                    "link": link,
                    "source": source_name,
                    "official": official,
                    "published": published,
                }
            )
    return items


# --------------------------------------------------------------------------
# Tamil translation (English finance terms kept)
# --------------------------------------------------------------------------
def protect_terms(text: str) -> tuple[str, list[str]]:
    store: list[str] = []

    def repl(m: re.Match) -> str:
        store.append(m.group(0))
        return f" XQ{len(store) - 1}Q "

    return _KEEP_RE.sub(repl, text), store


def restore_terms(text: str, store: list[str]) -> tuple[str, bool]:
    all_found = True
    for i, term in enumerate(store):
        pat = re.compile(rf"X\s*Q\s*{i}\s*Q", re.I)
        if not pat.search(text):
            all_found = False
            continue
        text = pat.sub(term, text)
    return text, all_found


def _gt(text: str) -> str | None:
    try:
        return GoogleTranslator(source="en", target="ta").translate(text)
    except Exception as exc:  # noqa: BLE001
        print(f"[Translate] failed: {exc}")
        return None


def translate_ta(text: str) -> str | None:
    if not text or GoogleTranslator is None:
        return None
    protected, store = protect_terms(text)
    out = _gt(protected)
    if out:
        out, ok = restore_terms(out, store)
        if ok:
            return re.sub(r"\s+", " ", out).strip()
        print("[Translate] term placeholder lost -> retrying without protection")
    out = _gt(text)
    return re.sub(r"\s+", " ", out).strip() if out else None


def short_summary(title: str, summary: str) -> str:
    s = summary.strip()
    if not s:
        return ""
    t_low, s_low = title.lower(), s.lower()
    if t_low[:40] in s_low or s_low in t_low:
        return ""  # summary only repeats the headline
    if len(s) > 220:
        cut = s[:220]
        dot = cut.rfind(". ")
        s = cut[: dot + 1] if dot > 80 else cut.rstrip() + "…"
    return s


# --------------------------------------------------------------------------
# category + sector rules (keywords only, no guessing)
# --------------------------------------------------------------------------
def has(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def get_category(item: dict[str, Any]) -> str:
    text = f"{item['title']} {item['summary']}".lower()
    if item["official"]:
        return "🏛 Regulator (RBI / SEBI அதிகாரப்பூர்வ அறிவிப்பு)"
    if has(text, r"\b(rbi|sebi|repo rate|monetary policy|inflation|cpi|gdp|budget|gst|bond yields?|fiscal)\b"):
        return "Macro & Policy (பொருளாதாரம் & கொள்கை)"
    if has(text, r"\b(fii|fpi|dii|foreign inflows?|foreign investors?|mutual funds?)\b"):
        return "Institutional Flows (FII / DII முதலீட்டு ஓட்டம்)"
    if has(text, r"\b(q[1-4]|results?|earnings|profit|revenue|dividend|bonus|stock split|buyback|ipo|listing)\b"):
        return "Corporate & Earnings (நிறுவன முடிவுகள்)"
    if has(text, r"\b(iran|israel|war|hormuz|ceasefire|tariffs?|sanctions?|ukraine|russia|china|trump|fed|opec|"
                 r"crude|brent|oil|gold|silver|copper|dollar|rupee|nasdaq|wall street)\b"):
        return "Global & Commodities (உலகளாவிய & கமாடிட்டி)"
    return "Equities & Market Action (பங்குச் சந்தை நிலவரம்)"


# Each rule needs a trigger. A sector line appears only if the direction
# (up/down) is also clear from the words. Otherwise nothing is shown.
SECTOR_RULES = [
    {
        "trigger": r"\b(crude|brent|oil prices?|opec|hormuz|iran|israel|red sea)\b",
        "up": r"\b(surge|surges|jump|jumps|spike|spikes|rise|rises|climb|climbs|soar|soars|rally|rallies|"
              r"war|attack|attacks|strike|strikes|closed|closure|shut|tension|tensions|escalat\w*|disrupt\w*)\b",
        "down": r"\b(fall|falls|drop|drops|slump|slumps|tumble|tumbles|ease|eases|cool|cools|decline|declines|"
                r"slide|slides|ceasefire|truce|peace)\b",
        "up_pos": "Upstream Oil & Gas (ONGC, Oil India)",
        "up_neg": "Aviation (IndiGo, SpiceJet), Paints (Asian Paints, Berger), OMCs (IOC, BPCL, HPCL)",
        "down_pos": "Aviation (IndiGo, SpiceJet), Paints (Asian Paints, Berger), OMCs (IOC, BPCL, HPCL)",
        "down_neg": "Upstream Oil & Gas (ONGC, Oil India)",
    },
    {
        "trigger": r"\b(rbi|repo rate|monetary policy|mpc)\b",
        "up": r"\b(hike|hikes|hiked|raises|raised|tightens|tightening)\b",
        "down": r"\b(cut|cuts|lowers|lowered|slashes|slashed|eases|reduces|reduced)\b",
        "up_pos": "Banks (HDFC Bank, ICICI Bank)",
        "up_neg": "Realty (DLF, Godrej Properties), Auto (Maruti, M&M), NBFC (Bajaj Finance)",
        "down_pos": "Realty (DLF, Godrej Properties), Auto (Maruti, M&M), NBFC (Bajaj Finance)",
        "down_neg": "Bank margins (HDFC Bank, ICICI Bank, Kotak Bank)",
    },
    {
        "trigger": r"\brupee\b",
        "up": r"\b(weakens|weakened|falls|fell|slips|slipped|tumbles|slumps|record low|depreciat\w*)\b",
        "down": r"\b(gains|gained|rises|rose|strengthens|strengthened|rallies|best month|appreciat\w*)\b",
        "up_pos": "IT & Pharma exporters (TCS, Infosys, Sun Pharma)",
        "up_neg": "Importers (OMCs, Aviation)",
        "down_pos": "Importers (OMCs, Aviation)",
        "down_neg": "IT & Pharma exporters (TCS, Infosys, Sun Pharma)",
    },
    {
        "trigger": r"\b(copper|aluminium|aluminum|zinc|steel|iron ore|hindalco|vedanta)\b",
        "up": r"\b(surge|surges|jump|jumps|rise|rises|rally|rallies|record|gain|gains)\b",
        "down": r"\b(fall|falls|drop|drops|slump|slumps|decline|declines|slide|slides|tumble|tumbles)\b",
        "up_pos": "Metals (Hindalco, Vedanta, Tata Steel, JSW Steel)",
        "down_neg": "Metals (Hindalco, Vedanta, Tata Steel, JSW Steel)",
    },
    {
        "trigger": r"\b(defence|defense|mazagon|missile|hal|bel)\b",
        "up": r"\b(order|orders|contract|wins|bags|boost|export|exports)\b",
        "down": r"(?!x)x",
        "up_pos": "Defence (HAL, BEL, Mazagon Dock, Bharat Dynamics)",
    },
    {
        "trigger": r"\b(nasdaq|it stocks|software|infosys|tcs|wipro|hcltech)\b",
        "up": r"\b(surge|surges|jump|jumps|rise|rises|rally|rallies|gain|gains|record)\b",
        "down": r"\b(fall|falls|drop|drops|slump|slumps|decline|declines|slide|slides|tumble|tumbles)\b",
        "up_pos": "IT Services (TCS, Infosys, HCLTech, Wipro)",
        "down_neg": "IT Services (TCS, Infosys, HCLTech, Wipro)",
    },
    {
        "trigger": r"\b(usfda|us fda)\b",
        "up": r"\b(approval|approves|approved|nod|clears|cleared)\b",
        "down": r"\b(warning letter|import alert|observations|ban|banned)\b",
        "up_pos": "Pharma (Sun Pharma, Cipla, Dr Reddy's)",
        "down_neg": "Pharma (the company named in the news)",
    },
    {
        "trigger": r"\b(fii|fpi)\b",
        "up": r"\b(inflow|inflows|buy|buying|bought|net buyers?)\b",
        "down": r"\b(outflow|outflows|sell|selling|sold|dumped|net sellers?)\b",
        "up_pos": "Large caps & financials (HDFC Bank, ICICI Bank, Reliance)",
        "down_neg": "Large caps & financials (HDFC Bank, ICICI Bank, Reliance)",
    },
]


def get_sectors(item: dict[str, Any]) -> tuple[list[str], list[str]]:
    text = f"{item['title']} {item['summary']}"
    pos: list[str] = []
    neg: list[str] = []
    for r in SECTOR_RULES:
        if not has(text, r["trigger"]):
            continue
        up, down = has(text, r["up"]), has(text, r["down"])
        if up == down:  # neither or both -> direction unclear -> skip
            continue
        d = "up" if up else "down"
        if r.get(f"{d}_pos"):
            pos.append(r[f"{d}_pos"])
        if r.get(f"{d}_neg"):
            neg.append(r[f"{d}_neg"])
    return list(dict.fromkeys(pos)), list(dict.fromkeys(neg))


# --------------------------------------------------------------------------
# message + telegram
# --------------------------------------------------------------------------
def format_message(item: dict[str, Any]) -> str:
    esc = html.escape
    title = item["title"]
    ta_title = translate_ta(title)
    ta_sum = ""
    sm = short_summary(title, item["summary"])
    if sm:
        ta_sum = translate_ta(sm) or ""

    lines = ["🚨 <b>Kairalz Market News</b>", f"📌 <b>Category:</b> {esc(get_category(item))}", ""]
    if ta_title:
        lines.append(f"📰 <b>{esc(ta_title)}</b>")
        if ta_sum:
            lines.append(esc(ta_sum))
    else:
        lines.append("📰 (தமிழாக்கம் கிடைக்கவில்லை)")
    lines.append("")
    lines.append(f"🇬🇧 <i>{esc(title)}</i>")

    pos, neg = get_sectors(item)
    if pos or neg:
        lines.append("")
        if pos:
            lines.append(f"✅ <b>Positive:</b> {esc(' | '.join(pos))}")
        if neg:
            lines.append(f"⚠️ <b>Negative:</b> {esc(' | '.join(neg))}")
        lines.append("<i>(keyword அடிப்படையிலான கணிப்பு, முதலீட்டு ஆலோசனை அல்ல)</i>")

    link = (item.get("link") or "").strip()
    if link:
        lines.append("")
        lines.append(f'🔗 <a href="{html.escape(link, quote=True)}">Source</a> – {esc(item["source"])}')
    return "\n".join(lines)


def _post(bot_token: str, payload: dict[str, str]) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(payload).encode("utf-8"), method="POST")
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if body.get("ok"):
            return True
        print(f"[Telegram] ok=false: {body}")
    except Exception as exc:  # noqa: BLE001
        print(f"[Telegram] error: {exc}")
    return False


def send_telegram_message(bot_token: str, chat_id: str, text: str) -> bool:
    base = {"chat_id": chat_id, "disable_web_page_preview": "true"}
    if _post(bot_token, {**base, "text": text[:4000], "parse_mode": "HTML"}):
        return True
    # fallback: plain text (no formatting) so one bad character never blocks the queue
    plain = html.unescape(re.sub(r"<[^>]+>", "", text))
    return _post(bot_token, {**base, "text": plain[:4000]})


def main() -> None:
    dry = os.environ.get("DRY_RUN") == "1"
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not dry and (not bot_token or not chat_id):
        raise RuntimeError("Missing required env vars: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")

    seen_ids, seen_set = load_state()
    fetched = fetch_rss_items()
    print(f"[Fetcher] {len(fetched)} relevant items (after keyword + age filter).")

    new_items = [i for i in fetched if i["id"] not in seen_set]
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    # regulators first, then oldest -> newest
    new_items.sort(key=lambda i: (0 if i["official"] else 1, i["published"] or epoch))
    new_items = new_items[:MAX_ITEMS_PER_RUN]
    print(f"[Tracker] {len(new_items)} new items to send.")
    if not new_items:
        return

    for item in new_items:
        msg = format_message(item)
        if dry:
            print("=" * 60)
            print(msg)
            continue
        if send_telegram_message(bot_token, chat_id, msg):
            seen_ids.append(item["id"])
            seen_set.add(item["id"])
            save_state(seen_ids)
            print(f"[Sent] {item['title']}")
        time.sleep(SEND_DELAY_SEC)
    print("[Tracker] Run completed.")


if __name__ == "__main__":
    main()
