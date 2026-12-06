"""
Kairalz Morning Calendar
------------------------
Daily 8:15 AM IST message: holiday status, global cues, GIFT Nifty,
dividend / IPO / board-meeting headlines.

- Only Python standard library (no pip install needed)
- Gemini is OPTIONAL (free API key, 1 call per day, no search grounding)

Env vars:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   -> needed to send
  GEMINI_API_KEY                         -> optional (Tamil summary)
  GEMINI_MODEL                           -> optional (default below)
  DATE_OVERRIDE=YYYY-MM-DD               -> optional, test a different day
  DRY_RUN=1                              -> print only, do not send
"""
import gzip
import html
import http.cookiejar
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

IST = timezone(timedelta(hours=5, minutes=30))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# NSE/BSE weekday trading holidays. Weekends are handled automatically.
# Only Christmas is left for 2026. NSE publishes the 2027 list around
# December 2026 -> add those dates here from the NSE circular.
HOLIDAYS = {
    "2026-12-25": "Christmas",
}

TAMIL_DAYS = ["திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"]
TAMIL_MONTHS = [
    "ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்",
    "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்",
]

# (label, Yahoo Finance symbol)
QUOTES = [
    ("Nasdaq", "^IXIC"),
    ("Dow Jones", "^DJI"),
    ("S&P 500", "^GSPC"),
    ("Crude Oil (WTI)", "CL=F"),
    ("Brent Crude", "BZ=F"),
    ("Gold", "GC=F"),
    ("Dollar Index", "DX-Y.NYB"),
    ("USD/INR", "INR=X"),
    ("Nikkei 225", "^N225"),
    ("Hang Seng", "^HSI"),
]

# Indian indices: previous session close (Yahoo Finance)
INDIA_QUOTES = [
    ("Nifty 50", "^NSEI"),
    ("Bank Nifty", "^NSEBANK"),
    ("Sensex", "^BSESN"),
    ("India VIX", "^INDIAVIX"),
]

# foreign-market stories are not useful for an Indian trader
FOREIGN_RE = re.compile(
    r"\((?:NYSE|NASDAQ|LON|TSE|TSX|ASX|NYSEARCA|NYSEAMERICAN)\s*:|simply wall st|"
    r"\b(?:nasdaq|nyse|wall street|u\.?s\.? ipo|hong kong|london|saudi|tadawul|kospi|singapore|sec filing)\b",
    re.I,
)
NEAR_TERM_RE = re.compile(
    r"\b(today|tomorrow|next week|this week|record dates?|dec(?:ember)?\.?\s*\d{1,2}|"
    r"jan(?:uary)?\.?\s*\d{1,2})\b",
    re.I,
)

CORP_QUERIES = [
    "dividend record date India stock",
    "IPO India opens subscription listing date",
    "board meeting results date India company",
    "bonus split buyback record date India",
]

CORP_CATEGORIES = [
    ("💰 Dividend / Bonus / Split", (
        "dividend", "bonus", "stock split", "record date", "ex-date", "buyback",
    )),
    ("🆕 IPO / Listing", (
        "ipo", "listing", "lists on", "gmp", "allotment", "subscription", "anchor",
    )),
    ("📋 Board Meeting / Results", (
        "board meeting", "q1 results", "q2 results", "q3 results", "q4 results",
        "earnings date",
    )),
]
MAX_PER_CATEGORY = 5

NIFTY_MIN, NIFTY_MAX = 15000, 40000  # sanity range for a Nifty level


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def http_get(url: str, timeout: int = 20, attempts: int = 2) -> bytes:
    last_exc = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if i < attempts - 1:
                time.sleep(1.5)
    raise last_exc  # type: ignore[misc]


def now_ist() -> datetime:
    override = os.environ.get("DATE_OVERRIDE", "").strip()
    if override:
        d = datetime.strptime(override, "%Y-%m-%d")
        return d.replace(hour=8, minute=15, tzinfo=IST)
    return datetime.now(IST)


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def next_trading_day(d: date) -> date:
    n = d + timedelta(days=1)
    while not is_trading_day(n):
        n += timedelta(days=1)
    return n


def closure_streak(start: date):
    """Consecutive non-trading days from `start`; returns ([(date, reason)], next_trading_day)."""
    days = []
    d = start
    while not is_trading_day(d):
        reason = HOLIDAYS.get(d.isoformat()) or "வார இறுதி"
        days.append((d, reason))
        d += timedelta(days=1)
    return days, d


def tamil_date(d: date) -> str:
    return f"{TAMIL_DAYS[d.weekday()]}, {d.day} {TAMIL_MONTHS[d.month - 1]} {d.year}"


# --------------------------------------------------------------------------
# global cues (Yahoo Finance, free)
# --------------------------------------------------------------------------
def fetch_quote(symbol: str):
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol)}?range=5d&interval=1d"
    )
    try:
        data = json.loads(http_get(url))
        res = data["chart"]["result"][0]
        closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
        if len(closes) < 2:
            return None
        last, prev = closes[-1], closes[-2]
        return last, (last - prev) / prev * 100
    except Exception as exc:  # noqa: BLE001
        print(f"[Yahoo] {symbol} failed: {exc}")
        return None


def build_global_lines(quotes=None) -> list[str]:
    lines = []
    for label, symbol in (quotes or QUOTES):
        q = fetch_quote(symbol)
        if not q:
            continue
        price, pct = q
        icon = "🟢" if pct >= 0 else "🔴"
        lines.append(f"{icon} {label}: {price:,.2f} ({pct:+.2f}%)")
    return lines


# --------------------------------------------------------------------------
# Google News RSS helper
# --------------------------------------------------------------------------
def google_news(query: str, when: str = "2d") -> list[dict]:
    url = (
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote(f"{query} when:{when}")
        + "&hl=en-IN&gl=IN&ceid=IN:en"
    )
    try:
        root = ET.fromstring(http_get(url))
    except Exception as exc:  # noqa: BLE001
        print(f"[GNews] '{query}' failed: {exc}")
        return []

    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        if not title:
            continue
        pub = None
        raw_pub = it.findtext("pubDate")
        if raw_pub:
            try:
                pub = parsedate_to_datetime(raw_pub)
            except Exception:  # noqa: BLE001
                pub = None
        items.append({"title": title, "link": (it.findtext("link") or "").strip(), "pub": pub})
    items.sort(key=lambda x: x["pub"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return items


# --------------------------------------------------------------------------
# GIFT Nifty: try 1) NSE IX site, 2) news headline
# --------------------------------------------------------------------------
def parse_level(text: str):
    for m in re.finditer(r"(\d{1,2},\d{3}(?:\.\d+)?|\d{5}(?:\.\d+)?)", text):
        v = float(m.group(1).replace(",", ""))
        if NIFTY_MIN <= v <= NIFTY_MAX:
            return v
    return None


def gift_from_nseix():
    try:
        page = http_get("https://www.nseix.com/", timeout=15, attempts=1).decode("utf-8", "ignore")
    except Exception as exc:  # noqa: BLE001
        print(f"[GIFT/NSEIX] fetch failed: {exc}")
        return None
    print(f"[GIFT/NSEIX] page fetched, {len(page)} chars")
    m = re.search(r"gift\s*nifty(.{0,400})", page, re.I | re.S)
    if not m:
        print("[GIFT/NSEIX] 'GIFT Nifty' text not found (page probably JavaScript-loaded)")
        return None
    level = parse_level(re.sub(r"<[^>]+>", " ", m.group(1)))
    if level is None:
        print("[GIFT/NSEIX] no level found near 'GIFT Nifty'")
        return None
    return {"level": level, "source": "NSE IX", "headline": None}


def gift_from_news():
    items = google_news('"GIFT Nifty"', when="1d")
    print(f"[GIFT/News] {len(items)} headlines")
    now_utc = datetime.now(timezone.utc)
    for it in items:
        if it["pub"] and now_utc - it["pub"] > timedelta(hours=20):
            continue
        m = re.search(r"gift\s*nifty(.{0,90})", it["title"], re.I)
        if not m:
            continue
        level = parse_level(m.group(1))
        if level:
            return {"level": level, "source": "news headline", "headline": it["title"]}
    return None


def get_gift_nifty():
    for fn in (gift_from_nseix, gift_from_news):
        res = fn()
        if res:
            print(f"[GIFT] using {res['source']}: {res['level']}")
            return res
    print("[GIFT] not available")
    return None


# --------------------------------------------------------------------------
# dividend / IPO / board meeting headlines
# --------------------------------------------------------------------------
def collect_corporate() -> dict[str, list[str]]:
    buckets: dict[str, list[str]] = {label: [] for label, _ in CORP_CATEGORIES}
    seen: set[str] = set()
    for q in CORP_QUERIES:
        for it in google_news(q, when="2d"):
            title = it["title"]
            key = re.sub(r"\W+", "", title.lower())[:80]
            if key in seen:
                continue
            seen.add(key)
            if FOREIGN_RE.search(title):
                continue
            low = title.lower()
            for label, kws in CORP_CATEGORIES:
                if any(k in low for k in kws):
                    if len(buckets[label]) < MAX_PER_CATEGORY:
                        buckets[label].append(title)
                    break
    for label in buckets:
        buckets[label].sort(key=lambda t: 0 if NEAR_TERM_RE.search(t) else 1)  # stable sort
    return {k: v for k, v in buckets.items() if v}


# --------------------------------------------------------------------------
# optional Gemini (1 call): Tamil summary, English finance terms kept
# --------------------------------------------------------------------------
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


def gemini_summarize(corp: dict[str, list[str]]) -> str | None:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key or not corp:
        return None
    model = resolve_gemini_model(key)

    lines = []
    for label, titles in corp.items():
        lines.append(f"[{label}]")
        lines.extend(f"- {t}" for t in titles)
    prompt = (
        "You help an Indian stock-market trader. Below are news headlines about "
        "upcoming dividends, IPOs and board meetings.\n"
        "Write a short summary in simple spoken Tamil. Keep these in English: "
        "company names, Nifty, Sensex, IPO, dividend, bonus, split, record date, "
        "listing, board meeting, results, RBI, SEBI, NSE, BSE.\n"
        "Rules: use ONLY the facts in the headlines. Do NOT invent dates, amounts or "
        "companies. If a date is not in the headline, do not mention one. "
        "Keep the same category titles. Plain text only, no markdown, no asterisks. "
        "One short line per headline starting with '•'.\n\n" + "\n".join(lines)
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = json.dumps(
        {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.2}}
    ).encode("utf-8")
    try:
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
        )
        with urllib.request.urlopen(req, timeout=40) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"] if not p.get("thought")).strip()
        return text or None
    except Exception as exc:  # noqa: BLE001
        print(f"[Gemini] failed ({model}): {exc}")
        return None


# --------------------------------------------------------------------------
# NSE official corporate actions: dividend / split / bonus with real dates
# (may be blocked on GitHub servers -> then we fall back to news headlines)
# --------------------------------------------------------------------------
def _nse_opener():
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = [
        ("User-Agent", UA),
        ("Accept", "application/json, text/plain, */*"),
        ("Accept-Language", "en-US,en;q=0.9"),
        ("Referer", "https://www.nseindia.com/"),
    ]
    try:
        op.open("https://www.nseindia.com/", timeout=15).read(1000)
    except Exception as exc:  # noqa: BLE001
        print(f"[NSE] cookie warm-up failed: {str(exc)[:100]}")
        return None
    return op


def _nse_date(v):
    v = (v or "").strip()
    if not v or v == "-":
        return None
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.strptime(v[:10], "%Y-%m-%d").date()  # 2026-12-10T00:00:00
    except ValueError:
        return None


def _money(x: str) -> str:
    if "." in x:
        x = x.rstrip("0").rstrip(".")
    return f"₹{x}"


def classify_action(subject: str):
    low = subject.lower()
    if "dividend" in low:
        m = re.search(r"(?:rs\.?|re\.?|₹)[\s\-\.]*(\d+(?:\.\d+)?)", subject, re.I)
        kind = re.search(r"\b(interim|final|special)\b", low)
        label = (kind.group(1).capitalize() + " dividend") if kind else "Dividend"
        return "dividend", (f"{label} {_money(m.group(1))}/share" if m else subject)
    if re.search(r"split|sub-?\s?division", low):
        m = re.search(r"from\s*(?:rs\.?|re\.?|₹)\s*([\d.]+)\D+?to\s*(?:rs\.?|re\.?|₹)\s*([\d.]+)", subject, re.I)
        return "split", (f"Face value {_money(m.group(1))} → {_money(m.group(2))}" if m else subject)
    if "bonus" in low:
        m = re.search(r"(\d+)\s*:\s*(\d+)", subject)
        return "bonus", (f"Bonus {m.group(1)}:{m.group(2)}" if m else subject)
    if "rights" in low:
        m = re.search(r"(\d+)\s*:\s*(\d+)", subject)
        pr = re.search(r"premium[^\d]{0,12}(\d+(?:\.\d+)?)", subject, re.I)
        txt = "Rights" + (f" {m.group(1)}:{m.group(2)}" if m else "")
        return "rights", txt + (f", premium {_money(pr.group(1))}" if pr else "")
    if re.search(r"buy\s?-?back", low):
        return "buyback", subject
    if re.search(r"demerger|de-merger|amalgamation|merger|scheme of arrangement|spin", low):
        return "merger", subject
    if re.search(r"annual general meeting|\bagm\b|\begm\b|extra.?ordinary general", low):
        return "agm", subject
    return None, ""


def fetch_nse_actions(today: date, days_ahead: int = 7):
    """Dividend / split / bonus with ex-date and record date. Returns None if NSE is not reachable."""
    op = _nse_opener()
    if op is None:
        return None
    end = today + timedelta(days=days_ahead)
    url = (
        "https://www.nseindia.com/api/corporates-corporateActions?index=equities"
        f"&from_date={today.strftime('%d-%m-%Y')}&to_date={end.strftime('%d-%m-%Y')}"
    )
    try:
        raw = op.open(url, timeout=25).read()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8", "ignore"))
    except Exception as exc:  # noqa: BLE001
        print(f"[NSE] corporate actions failed: {str(exc)[:120]}")
        return None
    if not isinstance(data, list):
        print(f"[NSE] unexpected response type: {type(data).__name__}")
        return None
    print(f"[NSE] {len(data)} raw corporate action rows")

    out, seen, unclassified = [], set(), set()
    for r in data:
        if not isinstance(r, dict):
            continue
        subject = str(r.get("subject") or r.get("purpose") or "")
        kind, detail = classify_action(subject)
        if not kind:
            if subject:
                unclassified.add(subject[:60])
            continue
        ex = _nse_date(r.get("exDate"))
        rec = _nse_date(r.get("recDate") or r.get("recordDate"))
        anchor = ex or rec
        if not anchor or not (today <= anchor <= end):
            continue
        sym = str(r.get("symbol") or "").strip()
        comp = str(r.get("comp") or r.get("companyName") or r.get("company") or sym).strip()
        key = (sym, kind, detail, ex)
        if key in seen:
            continue
        seen.add(key)
        out.append({"symbol": sym, "company": comp, "type": kind, "detail": detail, "ex": ex, "rec": rec})
    if unclassified:
        print(f"[NSE] not shown (other types), e.g.: {sorted(unclassified)[:8]}")
    if data and not out:
        first = data[0] if isinstance(data[0], dict) else {}
        print(f"[NSE] 0 usable rows. Field names seen: {list(first.keys())[:15]}")
        print(f"[NSE] sample subject: {str(first.get('subject') or first.get('purpose'))[:100]} | exDate: {first.get('exDate')}")
    out.sort(key=lambda a: (a["ex"] or a["rec"], a["company"]))
    return out


def _bse_get(url: str):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://www.bseindia.com/",
            "Origin": "https://www.bseindia.com",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8", "ignore"))


def _pick(r: dict, *names: str) -> str:
    low = {str(k).lower(): v for k, v in r.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, ""):
            return str(v).strip()
    return ""


def fetch_bse_actions(today: date, days_ahead: int = 7):
    """BSE corporate actions (dividend amount, ex-date, record date). None if BSE is not reachable.
    Endpoint / field names are tried in a tolerant way and logged, because BSE changes them often."""
    end = today + timedelta(days=days_ahead)
    f, t = today.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    urls = [
        "https://api.bseindia.com/BseIndiaAPI/api/DefaultData/w?"
        f"Fdate={f}&Purposecode=&TDate={t}&ddlcategorys=E&ddlindustrys=&scripcode=&segment=0&strSearch=S",
        "https://api.bseindia.com/BseIndiaAPI/api/CorpAction/w?"
        f"strCat=-1&strPrevDate={f}&strScrip=&strSearch=P&strToDate={t}&strType=C",
    ]
    rows = None
    for i, u in enumerate(urls, 1):
        try:
            d = _bse_get(u)
        except Exception as exc:  # noqa: BLE001
            print(f"[BSE] endpoint {i} failed: {str(exc)[:100]}")
            continue
        cand = d if isinstance(d, list) else (d.get("Table") if isinstance(d, dict) else None)
        if isinstance(cand, list) and cand:
            rows = cand
            print(f"[BSE] endpoint {i} OK, {len(rows)} raw rows")
            break
        print(f"[BSE] endpoint {i}: no rows. Response start: {str(d)[:120]}")
    if not rows:
        return None

    out, seen, unclassified = [], set(), set()
    for r in rows:
        if not isinstance(r, dict):
            continue
        subject = _pick(r, "Purpose", "purpose_name", "subject", "purpose")
        kind, detail = classify_action(subject)
        if not kind:
            if subject:
                unclassified.add(subject[:60])
            continue
        ex = _nse_date(_pick(r, "Ex_date", "ExDate", "ex_date", "exdate"))
        rec = _nse_date(_pick(r, "RD_Date", "Record_Date", "recDate", "rd_date"))
        anchor = ex or rec
        if not anchor or not (today <= anchor <= end):
            continue
        comp = _pick(r, "long_name", "short_name", "company", "scrip_name", "SLONGNAME")
        sym = _pick(r, "scrip_code", "scripcode", "short_name")
        key = (comp, kind, detail, ex)
        if not comp or key in seen:
            continue
        seen.add(key)
        out.append({"symbol": sym, "company": comp, "type": kind, "detail": detail, "ex": ex, "rec": rec})
    if unclassified:
        print(f"[BSE] not shown (other types), e.g.: {sorted(unclassified)[:8]}")
    if rows and not out:
        first = rows[0] if isinstance(rows[0], dict) else {}
        print(f"[BSE] 0 usable rows. Field names seen: {list(first.keys())[:20]}")
        print(f"[BSE] sample: {str(first)[:300]}")
    out.sort(key=lambda a: (a["ex"] or a["rec"], a["company"]))
    return out


def format_actions(actions: list[dict], today: date) -> list[str]:
    esc = html.escape

    def d(x):
        if not x:
            return "—"
        return x.strftime("%d %b") + (" (இன்று)" if x == today else "")

    groups = [
        ("dividend", "💰 <b>Dividend (Ex-date வரிசை)</b>", 15),
        ("split", "✂️ <b>Stock Split</b>", 8),
        ("bonus", "🎁 <b>Bonus</b>", 8),
        ("rights", "📑 <b>Rights Issue</b>", 8),
        ("buyback", "🔁 <b>Buyback</b>", 8),
        ("merger", "🔀 <b>Merger / Demerger</b>", 8),
        ("agm", "🗓 <b>AGM / EGM</b>", 6),
    ]
    parts = []
    for kind, title, limit in groups:
        rows = [a for a in actions if a["type"] == kind]
        if not rows:
            continue
        lines = [
            f"• {esc(a['company'])} ({esc(a['symbol'])}) – {esc(a['detail'])}\n"
            f"   Ex-date: {d(a['ex'])} | Record date: {d(a['rec'])}"
            for a in rows[:limit]
        ]
        if len(rows) > limit:
            lines.append(f"… +{len(rows) - limit} மேலும்")
        parts.append(title + "\n" + "\n".join(lines))
    return parts


# --------------------------------------------------------------------------
# clean section layout: one company per line, date underneath
# --------------------------------------------------------------------------
SECTION_ORDER = [
    ("dividend", "💰 DIVIDEND"),
    ("split", "✂️ STOCK SPLIT"),
    ("bonus", "🎁 BONUS"),
    ("rights", "📑 RIGHTS ISSUE"),
    ("buyback", "🔁 BUYBACK"),
    ("merger", "🔀 MERGER / DEMERGER"),
    ("ipo", "🆕 IPO"),
    ("board_meeting", "📋 BOARD MEETING"),
    ("agm", "🗓 AGM / EGM"),
]


def nse_to_rows(actions: list[dict]) -> list[dict]:
    def f(x):
        return x.strftime("%d.%m.%Y") if x else "—"

    return [
        {
            "category": a["type"],
            "company": a["company"],
            "detail": a["detail"],
            "when": f"Ex-date: {f(a['ex'])}  |  Record date: {f(a['rec'])}",
        }
        for a in actions
    ]


def gemini_extract_rows(corp: dict[str, list[str]], today: date):
    """ONE Gemini call: headlines -> structured rows (company, event, date). Facts only from the headline."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    titles = [t for ts in corp.values() for t in ts]
    if not key or not titles:
        return None
    model = resolve_gemini_model(key)
    prompt = (
        f"Today is {today.strftime('%d.%m.%Y')} (India). Below are news headlines about Indian stock-market "
        "corporate events. Extract one row per Indian listed company or IPO. Use ONLY facts written in the "
        "headline. NEVER invent amounts, dates or companies.\n"
        "Return ONLY a JSON array. Each object has:\n"
        '- "category": one of dividend, split, bonus, ipo, board_meeting, other\n'
        '- "company": company name as written\n'
        '- "detail": short factual text, e.g. "Dividend ₹5 per share", "Stock split record date", '
        '"IPO opens", "Board meeting to consider equity share split". Put an amount only if it is written.\n'
        '- "when": the date in the headline as DD.MM.YYYY when day and month are written (assume the current '
        'year). A range stays a range (07.12.2026 - 11.12.2026). If the headline only says words like '
        '"next week", copy those words. If no date at all, use an empty string.\n'
        "Rules: a headline naming several companies becomes one row per company with the same date text. "
        "Skip foreign companies, generic lists, opinion pieces and yield rankings, and headlines without a "
        "specific company. If unsure, skip the headline.\n\nHeadlines:\n"
        + "\n".join(f"- {t}" for t in titles)
    )
    try:
        out = gemini_json(prompt)
        if out is None:
            return
        valid = {c for c, _ in SECTION_ORDER}
        rows = []
        for o in out if isinstance(out, list) else []:
            if not isinstance(o, dict):
                continue
            cat = str(o.get("category") or "").strip().lower()
            company = str(o.get("company") or "").strip()
            if cat not in valid or not company:
                continue
            rows.append(
                {
                    "category": cat,
                    "company": company,
                    "detail": str(o.get("detail") or "").strip(),
                    "when": str(o.get("when") or "").strip(),
                }
            )
        print(f"[Gemini] extracted {len(rows)} rows from {len(titles)} headlines")
        return rows
    except Exception as exc:  # noqa: BLE001
        print(f"[Gemini] extract failed ({model}): {str(exc)[:150]}")
        return None


def render_sections(rows: list[dict], limit: int = 10) -> list[str]:
    esc = html.escape
    seen: set = set()
    parts = []
    for cat, title in SECTION_ORDER:
        items = []
        for r in rows:
            if r["category"] != cat:
                continue
            k = (cat, r["company"].lower())
            if k in seen:
                continue
            seen.add(k)
            items.append(r)
        if not items:
            continue
        lines = []
        for r in items[:limit]:
            detail = f" – {esc(r['detail'])}" if r.get("detail") else ""
            when = esc(r["when"]) if r.get("when") else "தேதி செய்தியில் இல்லை"
            lines.append(f"• <b>{esc(r['company'])}</b>{detail}\n   📅 {when}")
        if len(items) > limit:
            lines.append(f"… +{len(items) - limit} மேலும்")
        parts.append(f"<b>{title}</b>\n" + "\n".join(lines))
    return parts


# --------------------------------------------------------------------------
# message
# --------------------------------------------------------------------------
def build_message(now: datetime) -> str:
    today = now.date()
    esc = html.escape
    parts = [f"📅 <b>Kairalz Morning Calendar</b>\n{tamil_date(today)}"]

    # holiday status
    if today.weekday() >= 5:
        reason = "வார இறுதி"
        closed = True
    elif today.isoformat() in HOLIDAYS:
        reason = HOLIDAYS[today.isoformat()]
        closed = True
    else:
        reason, closed = "", False

    if closed:
        nxt = next_trading_day(today)
        parts.append(
            f"🔴 <b>இன்று NSE/BSE விடுமுறை</b> ({esc(reason)})\n"
            f"அடுத்த trading day: {tamil_date(nxt)}"
        )
    else:
        parts.append("🟢 <b>இன்று சந்தை திறந்திருக்கும்</b> (9:15 AM – 3:30 PM)")
        tomorrow = today + timedelta(days=1)
        if not is_trading_day(tomorrow):
            days, nxt = closure_streak(tomorrow)
            lines = [f"• {tamil_date(d)} – {esc(r)}" for d, r in days]
            head = (
                f"⏰ <b>முன்னறிவிப்பு: நாளை சந்தை விடுமுறை</b> ({esc(days[0][1])})"
                if len(days) == 1
                else f"⏰ <b>முன்னறிவிப்பு: நாளை முதல் {len(days)} நாள் தொடர் விடுமுறை</b>"
            )
            parts.append(head + "\n" + "\n".join(lines) + f"\nஅடுத்த trading day: {tamil_date(nxt)}")

    # upcoming weekday holidays in next 7 days
    upcoming = []
    for i in range(1, 8):
        d = today + timedelta(days=i)
        if d.isoformat() in HOLIDAYS:
            upcoming.append(f"• {tamil_date(d)} – {esc(HOLIDAYS[d.isoformat()])}")
    if upcoming:
        parts.append("⏳ <b>வரும் விடுமுறை</b>\n" + "\n".join(upcoming))

    if not any(k.startswith(str(today.year)) for k in HOLIDAYS):
        parts.append(f"⚠️ {today.year} holiday list கோடில் சேர்க்கப்படவில்லை.")

    if closed:
        return "\n\n".join(parts)

    # India (previous close) + GIFT Nifty
    india = build_global_lines(INDIA_QUOTES)
    gift = get_gift_nifty()
    if gift and gift.get("level"):
        india.insert(0, f"🇮🇳 GIFT Nifty: ~{gift['level']:,.0f} ({gift['source']})")
    else:
        india.insert(0, "🇮🇳 GIFT Nifty: தானியங்கி தகவல் கிடைக்கவில்லை")
    parts.append("🇮🇳 <b>இந்தியா (நேற்றைய close)</b>\n" + "\n".join(esc(x) for x in india))

    # global cues
    gl = build_global_lines()
    if gl:
        parts.append("🌍 <b>Global Cues</b>\n" + "\n".join(esc(x) for x in gl))
    else:
        parts.append("🌍 Global Cues: இன்று டேட்டா கிடைக்கவில்லை.")

    # corporate events: NSE official data (if reachable) + headlines -> clean sections
    src = "BSE"
    actions = fetch_bse_actions(today, days_ahead=7)
    if actions is None:
        src = "NSE"
        actions = fetch_nse_actions(today, days_ahead=7)
    rows: list[dict] = nse_to_rows(actions) if actions else []

    corp = collect_corporate()
    if actions is not None:
        corp.pop("💰 Dividend / Bonus / Split", None)
    else:
        parts.append("⚠️ BSE / NSE official data கிடைக்கவில்லை. Dividend / Split கீழே செய்தித் தலைப்புகளில் இருந்து மட்டும்; amount இல்லாமல் இருக்கலாம்.")

    ai_rows = gemini_extract_rows(corp, today) if corp else None
    if ai_rows is not None:
        rows += ai_rows
        blocks = render_sections(rows)
        if blocks:
            parts.append("\n\n".join(blocks))
        else:
            parts.append("📰 குறிப்பிட்ட நிறுவன நிகழ்வுகள் எதுவும் கிடைக்கவில்லை.")
        parts.append("ℹ️ " + (f"{src} + " if actions else "") + "செய்தித் தலைப்புகள் அடிப்படை. தேதி / amount-ஐ NSE/BSE-ல் உறுதிப்படுத்திக்கோங்க.")
    else:
        if rows:
            parts.append("\n\n".join(render_sections(rows)))
        key = "💰 Dividend / Bonus / Split"
        if key in corp:  # keep only headlines that carry a date / amount; drop generic lists
            useful = [
                t for t in corp[key]
                if (NEAR_TERM_RE.search(t) or re.search(r"₹|\brs\.?\s?\d|\d+\s?%|\d+\s?:\s?\d+", t, re.I))
                and not re.search(r"\b(top|best|highest)\b|dividend yield", t, re.I)
            ]
            if useful:
                corp[key] = useful
            else:
                corp.pop(key)
        if corp:  # no Gemini: plain headlines
            blocks = []
            for label, titles in corp.items():
                blocks.append(f"<b>{esc(label)}</b>\n" + "\n".join(f"• {esc(t)}" for t in titles))
            parts.append("\n\n".join(blocks))
            parts.append("ℹ️ இவை செய்தித் தலைப்புகள் மட்டுமே. தேதிகளை NSE/BSE-ல் உறுதிப்படுத்திக்கோங்க.")

    return "\n\n".join(parts)


def split_message(text: str, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    return chunks


def send_telegram(token: str, chat_id: str, text: str) -> bool:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    ok_all = True
    for chunk in split_message(text):
        payload = urllib.parse.urlencode(
            {
                "chat_id": chat_id,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            }
        ).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=payload, method="POST")
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            if not body.get("ok"):
                print(f"[Telegram] ok=false: {body}")
                ok_all = False
        except Exception as exc:  # noqa: BLE001
            print(f"[Telegram] error: {exc}")
            ok_all = False
        time.sleep(1)
    return ok_all


def main() -> None:
    now = now_ist()
    message = build_message(now)
    print("-" * 60)
    print(message)
    print("-" * 60)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if os.environ.get("DRY_RUN") == "1" or not token or not chat_id:
        print("[Info] DRY_RUN or missing Telegram vars -> not sending.")
        return
    if not send_telegram(token, chat_id, message):
        raise SystemExit(1)
    print("[Sent] Morning calendar delivered.")


if __name__ == "__main__":
    main()
