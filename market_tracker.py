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
    ("Moneycontrol Market Reports", "https://www.moneycontrol.com/rss/marketreports.xml", False),
    ("Moneycontrol Market Outlook", "https://www.moneycontrol.com/rss/marketoutlook.xml", False),
    ("Moneycontrol Economy", "https://www.moneycontrol.com/rss/economy.xml", False),
    ("Moneycontrol Latest", "https://www.moneycontrol.com/rss/latestnews.xml", False),
    ("Google News Why Market Moved",
     "https://news.google.com/rss/search?q=Sensex+Nifty+fall+OR+rise+reason+when:1d&hl=en-IN&gl=IN&ceid=IN:en", False),
    ("Google News Global Cues",
     "https://news.google.com/rss/search?q=Fed+OR+crude+OR+Hormuz+OR+tariff+Sensex+Nifty+when:1d&hl=en-IN&gl=IN&ceid=IN:en", False),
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
    "gold rate today", "gold price today", "silver rate today", "today's gold rate",
    "petrol price", "diesel price",
    "weekly winners", "concurrent gainers", "do you own any",
)

# RBI / SEBI routine or individual-enforcement notices (not market news).
# Edit this list freely.
OFFICIAL_SKIP_PATTERNS = (
    "notice of demand", "settlement order", "adjudication order", "exemption order",
    "prosecution", "conviction", "recovery certificate", "attachment of",
    "weekly statistical supplement", "bulletin", "tender", "auction",
    "treasury bills", "money market operations", "reserve money", "show cause",
    "cooperative bank", "co-operative bank", "sovereign gold bond", "floating rate bond",
    "premature redemption",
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

# --------------------------------------------------------------------------
# relevance: only market-moving news (why Sensex/Nifty moved, RBI/SEBI rules,
# global cues, FII flows, heavyweights). Everything else is dropped.
# --------------------------------------------------------------------------
_NOISE_RE = re.compile(
    r"recruitment|vacanc|notification out|apply online|admit card|horoscope|astrolog|penny stock|multibagger|"
    r"stocks? to (?:buy|sell|watch)|buy or sell|should you buy|fixed deposit|\bfd rates?\b|savings account|"
    r"credit card|\bgmp\b|\bitr\b|tax.saving|\bsip\b|top \d+|best \d+|\d+ (?:stocks|shares) (?:that|which|to)|"
    r"how many do you own|check details|weekly winners|concurrent gainers|gold rate|silver rate|petrol|diesel|"
    r"price history|share price (?:highlights|live)|quiz|review\b",
    re.I,
)
_MOVE = (
    r"fall|falls|fell|drop|drops|dropped|slip|slips|slump|slumps|tumble|tumbles|crash|crashes|plunge|plunges|"
    r"decline|declines|dip|dips|sink|sinks|rise|rises|rose|jump|jumps|surge|surges|rally|rallies|gain|gains|"
    r"climb|climbs|snap|snaps|end|ends|close|closes|open|opens|settle|settles|extend|extends|hit|hits|record|"
    r"weaken|weakens|strengthen|strengthens|spike|spikes|soar|soars|slide|slides"
)
_MOVER_RES = [
    # why / how the index moved
    re.compile(rf"\b(sensex|nifty|bank nifty|nifty bank|gift nifty|wall street|nasdaq|dow jones|s&p 500)\b.*\b(?:{_MOVE})\b", re.I),
    re.compile(r"\b(why|reasons?|selloff|sell-off|rout|bloodbath|closing bell|opening bell|market wrap|stock market today|d-street|dalal street)\b", re.I),
    # macro / central banks
    re.compile(r"\b(inflation|cpi|wpi|gdp|iip|pmi|trade deficit|fiscal deficit|gst collections?|jobs report|nonfarm|nfp|"
               r"fomc|federal reserve|\bfed\b|ecb|boj|bank of england|treasury yields?|bond yields?)\b", re.I),
    # flows
    re.compile(r"\b(fiis?|fpis?|diis?|foreign (?:investors|institutional))\b.*\b(sell|selling|sold|buy|buying|bought|inflows?|outflows?|dump|dumped|net|pull|pulled|withdraw|withdrew|exit|exits|pour|pours|pump|pumps|invest|invests)\b", re.I),
    # commodities / currency with a move
    re.compile(rf"\b(crude|brent|wti|opec|oil prices?|rupee|dollar index|gold prices?)\b.*\b(?:{_MOVE})\b", re.I),
]
_POLICY_WHO = re.compile(r"\b(rbi|sebi|finance ministry|cbdt|irdai|pfrda|mpc|monetary policy|repo rate|crr|slr)\b", re.I)
_POLICY_WHAT = re.compile(
    r"\b(policy|rates?|hike|hikes|cut|cuts|norms|rules?|regulations?|framework|circular|guidelines?|ban|bans|penalty|fine|"
    r"mandate|limit|margin|f&o|expiry|lending|liquidity|approves|announces|proposes|tightens|eases|decision)\b", re.I)
_GEO = re.compile(r"\b(war|ceasefire|iran|israel|hormuz|red sea|tariffs?|sanctions?|trade (?:deal|war)|ukraine|russia)\b", re.I)
_GEO_MARKET = re.compile(r"\b(market|markets|sensex|nifty|stocks|investors|crude|oil|rupee|dollar|gold|inflation|trade|exports?|supply)\b", re.I)
_HEAVY = re.compile(
    r"\b(reliance|hdfc bank|icici bank|infosys|tcs|sbi|state bank|bharti airtel|airtel|l&t|larsen|itc|kotak|axis bank|"
    r"hul|hindustan unilever|adani|tata motors|maruti|sun pharma|wipro|hcl)\b", re.I)
_HEAVY_WHAT = re.compile(
    r"\b(results?|q[1-4]|profit|loss|revenue|guidance|merger|acquisition|acquires|stake|penalty|fine|ban|probe|raid|fraud|"
    r"downgrade|upgrade|buyback|dividend|split|bonus)\b", re.I)
_OFFICIAL_IMPORTANT = re.compile(
    r"monetary policy|repo|\bmpc\b|f&o|margin|\bipo\b|mutual fund|investor|disclosure|listing|trading|exchange|"
    r"depositor|broker|research analyst|lending|nbfc|bank|capital|liquidity|\bcrr\b|\bslr\b|master direction|"
    r"framework|norms|regulations?|circular|guidelines?|amendment|penalty|consultation|ban", re.I)


def is_market_mover(title: str) -> bool:
    if _NOISE_RE.search(title):
        return False
    if any(r.search(title) for r in _MOVER_RES):
        return True
    if _POLICY_WHO.search(title) and _POLICY_WHAT.search(title):
        return True
    if _GEO.search(title) and _GEO_MARKET.search(title):
        return True
    if _HEAVY.search(title) and _HEAVY_WHAT.search(title):
        return True
    return False


def is_important_official(title: str) -> bool:
    return bool(_OFFICIAL_IMPORTANT.search(title))


STATE_FILE = "seen_news.json"
MAX_ITEMS_PER_RUN = 5
MAX_AGE_HOURS = 6             # normal news older than this is skipped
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
    dropped = 0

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
            low_title = title.lower().replace("\u2019", "'")
            if any(p in low_title for p in SKIP_TITLE_PATTERNS):
                continue
            if official and any(p in low_title for p in OFFICIAL_SKIP_PATTERNS):
                continue
            if official:
                if not is_important_official(title):
                    dropped += 1
                    continue
            elif not is_market_mover(title):
                dropped += 1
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
    print(f"[Filter] kept {len(items)} market-moving items, dropped {dropped} not relevant")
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


_google_blocked = False


def _gt(text: str) -> str | None:
    """Google (deep-translator). One failure -> skip Google for the rest of this run."""
    global _google_blocked
    if _google_blocked or GoogleTranslator is None:
        return None
    try:
        return GoogleTranslator(source="en", target="ta").translate(text)
    except Exception as exc:  # noqa: BLE001
        print(f"[Translate/Google] failed, skipping Google for this run: {str(exc)[:120]}")
        _google_blocked = True
        return None


_mm_exhausted = False


def _mymemory(text: str) -> str | None:
    """MyMemory free API. Set MYMEMORY_EMAIL (any real email) for a bigger daily limit."""
    global _mm_exhausted
    if _mm_exhausted:
        return None
    params = {"q": text[:480], "langpair": "en|ta"}
    email = os.environ.get("MYMEMORY_EMAIL", "").strip()
    if email:
        params["de"] = email
    url = "https://api.mymemory.translated.net/get?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out = (data.get("responseData") or {}).get("translatedText", "")
        if out.upper().startswith("MYMEMORY WARNING"):
            print("[Translate/MyMemory] daily free limit reached")
            _mm_exhausted = True
            return None
        if not out or str(data.get("responseStatus")) != "200":
            return None
        return html.unescape(out)
    except Exception as exc:  # noqa: BLE001
        print(f"[Translate/MyMemory] failed: {str(exc)[:120]}")
        return None


def translate_with(fn, text: str) -> str | None:
    if not text:
        return None
    protected, store = protect_terms(text)
    out = fn(protected)
    if out:
        out, ok = restore_terms(out, store)
        if ok:
            return re.sub(r"\s+", " ", out).strip()
    out = fn(text)
    return re.sub(r"\s+", " ", out).strip() if out else None


_GEMINI_MODEL_CACHE: dict = {}


def resolve_gemini_model(key: str) -> str:
    """Use GEMINI_MODEL if it exists for this key, otherwise pick the newest Flash model automatically."""
    if "m" in _GEMINI_MODEL_CACHE:
        return _GEMINI_MODEL_CACHE["m"]
    preferred = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite").strip().replace("models/", "")
    chosen = preferred
    try:
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
            headers={"x-goog-api-key": key},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            models = json.loads(resp.read().decode("utf-8")).get("models", [])
        names = [
            m["name"].replace("models/", "")
            for m in models
            if "generateContent" in (m.get("supportedGenerationMethods") or [])
        ]
        if preferred not in names:
            cands = [
                n for n in names
                if "flash" in n and not re.search(r"image|tts|live|audio|embedding|robotics|computer|thinking|exp|preview", n)
            ]

            def ver(n: str) -> float:
                m = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
                return float(m.group(1)) if m else 0.0

            cands.sort(key=lambda n: (ver(n), "lite" not in n), reverse=True)
            if cands:
                chosen = cands[0]
        print(f"[Gemini] using model: {chosen}")
    except Exception as exc:  # noqa: BLE001
        print(f"[Gemini] could not list models ({str(exc)[:80]}), using {chosen}")
    _GEMINI_MODEL_CACHE["m"] = chosen
    return chosen


def gemini_json(prompt: str, timeout: int = 45):
    """Call Gemini and return parsed JSON, or None. Tries: main model with JSON mode -> same model without
    JSON mode -> a lite fallback model. Every failure is printed so the Actions log shows the real reason."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    primary = resolve_gemini_model(key)
    alt = "gemini-3.5-flash" if primary == "gemini-3.1-flash-lite" else "gemini-3.1-flash-lite"
    models = [primary, alt]
    for model in models:
        for json_mode in (True, False):
            cfg: dict = {"temperature": 0.1}
            if json_mode:
                cfg["responseMimeType"] = "application/json"
            body = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": cfg}).encode("utf-8")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                req = urllib.request.Request(
                    url, data=body, method="POST",
                    headers={"Content-Type": "application/json", "x-goog-api-key": key},
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                parts = data["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                text = re.sub(r"^```(?:json)?|```$", "", text).strip()
                try:
                    out = json.loads(text)
                except ValueError:
                    m = re.search(r"(\[.*\]|\{.*\})", text, re.S)
                    if not m:
                        raise
                    out = json.loads(m.group(1))
                print(f"[Gemini] OK model={model} json_mode={json_mode}")
                return out
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", "ignore")[:200]
                except Exception:  # noqa: BLE001
                    pass
                print(f"[Gemini] {model} json_mode={json_mode} HTTP {exc.code}: {detail}")
            except Exception as exc:  # noqa: BLE001
                print(f"[Gemini] {model} json_mode={json_mode} failed: {str(exc)[:150]}")
                if "timed out" in str(exc).lower():
                    break  # same model will time out again -> try the next model
    return None


def gemini_translate(items: list[dict[str, Any]]) -> None:
    """ONE Gemini call for all pending items (only if GEMINI_API_KEY is set)."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key or not items:
        return
    model = resolve_gemini_model(key)
    payload_items = [
        {"title": it["title"], "summary": short_summary(it["title"], it["summary"])} for it in items
    ]
    prompt = (
        "Translate each item below into simple, natural spoken Tamil for an Indian stock-market trader. "
        "Keep these in English: company names, Nifty, Sensex, Bank Nifty, IPO, dividend, bonus, split, "
        "record date, crude oil, Brent, RBI, SEBI, NSE, BSE, FII, FPI, DII, F&O, repo rate. "
        "Translate only what is written; do NOT add facts, dates or numbers. "
        "Return ONLY a JSON array with exactly the same number of objects, in the same order, "
        'each like {"title": "...", "summary": "..."} (summary may be empty).\n\n'
        + json.dumps(payload_items, ensure_ascii=False)
    )
    try:
        out = gemini_json(prompt)
        if out is None:
            return
        if not isinstance(out, list) or len(out) != len(items):
            print("[Translate/Gemini] unexpected response shape")
            return
        for it, o in zip(items, out):
            it["ta_title"] = (o.get("title") or "").strip() or None
            it["ta_summary"] = (o.get("summary") or "").strip()
    except Exception as exc:  # noqa: BLE001
        print(f"[Translate/Gemini] failed ({model}): {str(exc)[:150]}")


def prepare_translations(items: list[dict[str, Any]]) -> None:
    """Order: Google (free) -> Gemini (1 batch call, optional) -> MyMemory (last resort)."""
    for it in items:
        it["ta_title"] = None
        it["ta_summary"] = ""
        it["_sm"] = short_summary(it["title"], it["summary"])

    for it in items:
        it["ta_title"] = translate_with(_gt, it["title"])
        if it["ta_title"] and it["_sm"]:
            it["ta_summary"] = translate_with(_gt, it["_sm"]) or ""
        if _google_blocked:
            break

    missing = [it for it in items if not it["ta_title"]]
    if missing:
        print(f"[Translate] {len(missing)} item(s) still untranslated -> Gemini batch")
        gemini_translate(missing)

    for it in items:
        if not it["ta_title"]:
            it["ta_title"] = translate_with(_mymemory, it["title"])
            time.sleep(0.5)

    done = sum(1 for it in items if it["ta_title"])
    print(f"[Translate] {done}/{len(items)} translated")


def _clean_text(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))).strip()


def _meta_description(page: str) -> str:
    pats = (
        r'<meta[^>]+property=["\']og:description["\'][^>]*content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*property=["\']og:description["\']',
        r'<meta[^>]+name=["\']description["\'][^>]*content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*name=["\']description["\']',
    )
    for pat in pats:
        m = re.search(pat, page, re.I)
        if m:
            return _clean_text(m.group(1))
    return ""


_JUNK_PARA = re.compile(r"subscribe|sign in|log in|also read|read more|follow us|advertisement|cookie", re.I)


def extract_body(page: str, official: bool = False) -> str:
    """Clean article text: meta description + real sentences from <p> tags.
    Menu / 'related headlines' blocks are ignored."""
    desc = _meta_description(page)
    stripped = re.sub(r"(?is)<(script|style|noscript|header|footer|nav|aside|form)[^>]*>.*?</\1>", " ", page)
    paras = []
    for raw in re.findall(r"(?is)<p[^>]*>(.*?)</p>", stripped):
        t = _clean_text(raw)
        if len(t) >= 70 and re.search(r"[.!?]", t) and not _JUNK_PARA.search(t):
            paras.append(t)
    text = " ".join(paras)
    if not text and official:
        # RBI / SEBI pages are plain tables: use long lines
        spaced = re.sub(r"(?i)<(br|/p|/div|/li|/tr|/td|/h\d)[^>]*>", "\n", stripped)
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in _clean_text_keep_lines(spaced)]
        text = " ".join(ln for ln in lines if len(ln) >= 60)
    if desc and desc[:60].lower() not in text.lower():
        text = f"{desc} {text}"
    return text.strip()[:1500]


def _clean_text_keep_lines(raw: str) -> list[str]:
    return html.unescape(re.sub(r"<[^>]+>", " ", raw)).split("\n")


def fetch_body(item: dict[str, Any]) -> str:
    """Download the article / press-release page and keep the main text (best effort)."""
    link = (item.get("link") or "").strip()
    if not link or item["source"].startswith("Google News"):
        return ""
    try:
        req = urllib.request.Request(link, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read(600_000).decode("utf-8", "ignore")
        return extract_body(raw, official=bool(item.get("official")))
    except Exception as exc:  # noqa: BLE001
        print(f"[Body] {item['source']}: {str(exc)[:80]}")
        return ""


def explain_with_gemini(items: list[dict[str, Any]]) -> None:
    """ONE Gemini call for all new items: Tamil explanation + impact + importance."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key or not items:
        return
    model = resolve_gemini_model(key)
    payload = [
        {"source": it["source"], "title": it["title"], "text": (it.get("body") or it["summary"])[:1200]}
        for it in items
    ]
    prompt = (
        "You are a news editor for an Indian stock-market trader. For EACH item below write a clear "
        "explanation in simple spoken Tamil. Use ONLY the information in 'title' and 'text'. "
        "NEVER invent numbers, dates, names or causes. If the text does not say enough, say that briefly.\n"
        "Keep in English: company names, Nifty, Sensex, Bank Nifty, IPO, dividend, bonus, split, record date, "
        "crude oil, Brent, RBI, SEBI, NSE, BSE, FII, FPI, DII, F&O, repo rate, CRR, SLR, bps.\n"
        "Return ONLY a JSON array with the same number of objects in the same order. Each object:\n"
        '{"title_ta": "short Tamil headline", '
        '"what": "2-3 simple Tamil sentences: what exactly happened, with the key numbers and dates that are in the '
        'text (for example old rate -> new rate)", '
        '"impact": "1-2 Tamil sentences: who is affected and how, ONLY if the text supports it, otherwise empty string", '
        '"positive": ["sectors or companies likely to benefit, only if clearly supported, otherwise empty list"], '
        '"negative": ["sectors or companies likely to be hurt, only if clearly supported, otherwise empty list"], '
        '"importance": "high | medium | low"}\n'
        "importance: high = can move the market or many investors (rates, SEBI/RBI rules for markets, big company "
        "results, war or oil shocks); low = routine or administrative, or about one small entity.\n\n"
        + json.dumps(payload, ensure_ascii=False)
    )
    try:
        out = gemini_json(prompt)
        if out is None:
            return
        if not isinstance(out, list) or len(out) != len(items):
            print("[Gemini] unexpected response shape")
            return
        for it, o in zip(items, out):
            if not isinstance(o, dict) or not (o.get("what") or "").strip():
                continue
            it["ai"] = {
                "what": o["what"].strip(),
                "impact": (o.get("impact") or "").strip(),
                "positive": [str(x) for x in (o.get("positive") or []) if str(x).strip()],
                "negative": [str(x) for x in (o.get("negative") or []) if str(x).strip()],
                "importance": str(o.get("importance") or "").strip().lower(),
            }
            it["ta_title"] = (o.get("title_ta") or "").strip() or None
        print(f"[Gemini] explained {sum(1 for it in items if it.get('ai'))}/{len(items)} items")
    except Exception as exc:  # noqa: BLE001
        print(f"[Gemini] explain failed ({model}): {str(exc)[:150]}")


_NUM_RE = re.compile(r"(\d|%|₹|\brs\.?\s?\d|\bbps\b|per cent|crore|billion|million)", re.I)
_VERB_RE = re.compile(
    r"\b(rais\w*|cut\w*|hike\w*|lower\w*|approv\w*|announc\w*|ban\w*|fine\w*|penal\w*|order\w*|target|"
    r"upside|surg\w*|fall\w*|fell|drop\w*|jump\w*|ris\w*|rose|gain\w*|loss\w*|profit|revenue|dividend|"
    r"bonus|split|ipo|launch\w*|merg\w*|acqui\w*|stake|deal|impose\w*|restrict\w*)\b",
    re.I,
)


def key_sentences(title: str, summary: str, body: str, n: int = 2, max_chars: int = 380) -> list[str]:
    """Pick the most informative 1-2 sentences (numbers + action words). No AI."""
    text = " ".join(x for x in (summary, body) if x)
    sents = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9₹\"'])", text)
    t_low = title.lower()
    seen: set[str] = set()
    cands = []
    for i, sent in enumerate(sents):
        sent = sent.strip()
        low = sent.lower()
        if not (40 <= len(sent) <= 300) or low in seen:
            continue
        if low[:50] in t_low or t_low[:50] in low:  # only repeats the headline
            continue
        seen.add(low)
        score = (2 if _NUM_RE.search(sent) else 0) + (1 if _VERB_RE.search(sent) else 0) - i * 0.1
        cands.append((score, i, sent))
    cands.sort(key=lambda x: (-x[0], x[1]))
    chosen = sorted(cands[:n], key=lambda x: x[1])
    out, total = [], 0
    for _, _, sent in chosen:
        if total + len(sent) > max_chars:
            break
        out.append(sent)
        total += len(sent)
    return out


def translate_any(text: str) -> str | None:
    return translate_with(_gt, text) or translate_with(_mymemory, text)


def prepare_points(items: list[dict[str, Any]]) -> None:
    for it in items:
        if it.get("ai"):
            continue
        it["points_en"] = key_sentences(it["title"], it["summary"], it.get("body", ""))
        it["points_ta"] = [translate_any(x) for x in it["points_en"]]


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
        "trigger": r"\bgold\b",
        "up": r"\b(surge|surges|jump|jumps|rise|rises|rally|rallies|record|gain|gains|soar|soars)\b",
        "down": r"\b(fall|falls|drop|drops|slump|slumps|decline|declines|slide|slides|tumble|tumbles)\b",
        "up_pos": "Gold finance (Muthoot Finance, Manappuram Finance)",
        "down_neg": "Gold finance (Muthoot Finance, Manappuram Finance)",
    },
    {
        "trigger": r"\btariffs?\b",
        "up": r"\b(impose|imposes|imposed|hike|hikes|raise|raises|threat|threatens|slaps)\b",
        "down": r"\b(cut|cuts|ease|eases|removes|scraps|trade deal)\b",
        "up_neg": "Export-oriented sectors (Textiles, Auto components, Pharma)",
        "down_pos": "Export-oriented sectors (Textiles, Auto components, Pharma)",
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
    ta_title = item.get("ta_title")
    ai = item.get("ai") or {}

    lines = ["🚨 <b>Kairalz Market News</b>", f"📌 <b>Category:</b> {esc(get_category(item))}"]
    if ai.get("importance") in ("high", "medium"):
        lines[-1] += "  |  " + ("🔴 High" if ai["importance"] == "high" else "🟡 Medium")
    lines.append("")
    lines.append(f"📰 <b>{esc(ta_title)}</b>" if ta_title else "📰 (தமிழாக்கம் கிடைக்கவில்லை)")

    if ai:
        lines.append("")
        lines.append(esc(ai["what"]))
        if ai.get("impact"):
            lines.append("")
            lines.append(f"💡 <b>தாக்கம்:</b> {esc(ai['impact'])}")
    else:
        en, ta = item.get("points_en") or [], item.get("points_ta") or []
        if en:
            lines.append("")
            lines.append("📌 <b>முக்கிய தகவல்:</b>")
            for i, sent in enumerate(en):
                t = ta[i] if i < len(ta) else None
                lines.append(f"• {esc(t)}" if t else f"• <i>{esc(sent)}</i>")

    lines.append("")
    lines.append(f"🇬🇧 <i>{esc(title)}</i>")

    pos, neg = ai.get("positive", []), ai.get("negative", [])
    basis = "AI"
    if not pos and not neg:
        pos, neg = get_sectors(item)
        basis = "keyword"
    lines.append("")
    if pos or neg:
        if pos:
            lines.append(f"✅ <b>Positive:</b> {esc(' | '.join(pos))}")
        if neg:
            lines.append(f"⚠️ <b>Negative:</b> {esc(' | '.join(neg))}")
        lines.append(f"<i>({basis} அடிப்படையிலான கணிப்பு, முதலீட்டு ஆலோசனை அல்ல)</i>")
    else:
        lines.append("📊 <b>Sector impact:</b> இந்த செய்தியில் தெளிவான sector தாக்கம் இல்லை.")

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

    for it in new_items:
        it["body"] = fetch_body(it)
    explain_with_gemini(new_items)

    if os.environ.get("SKIP_LOW_IMPORTANCE", "1") == "1":
        keep = []
        for it in new_items:
            if (it.get("ai") or {}).get("importance") == "low":
                print(f"[Skip-low] {it['title']}")
                if not dry:
                    seen_ids.append(it["id"])
                    seen_set.add(it["id"])
                continue
            keep.append(it)
        if not dry and len(keep) != len(new_items):
            save_state(seen_ids)
        new_items = keep

    prepare_translations([it for it in new_items if not it.get("ta_title")])
    prepare_points(new_items)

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
  
