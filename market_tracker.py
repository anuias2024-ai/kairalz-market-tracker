import hashlib
import json
import os
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

RSS_FEEDS = [
    ("Economic Times Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Economic Times Stocks", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms"),
    ("Hindu BusinessLine Markets", "https://www.thehindubusinessline.com/markets/feeder/default.rss"),
    ("Financial Express Market", "https://www.financialexpress.com/market/feed/"),
    ("Google News India Markets", "https://news.google.com/rss/search?q=Indian+stock+market+Nifty+RBI+FII&hl=en-IN&gl=IN&ceid=IN:en"),
]

MARKET_KEYWORDS = (
    "nifty", "sensex", "bank nifty", "rbi", "repo", "fii", "fpi", "dii",
    "ipo", "earnings", "q1", "q2", "q3", "q4", "dividend", "sebi",
    "stock", "stocks", "equity", "futures", "options", "f&o",
    "crude", "oil", "rupee", "inflation", "gdp", "budget",
    "defence", "pharma", "auto", "metal", "banking", "bank", "market",
)

BULLISH_WORDS = (
    "surge", "surges", "jump", "jumps", "gain", "gains", "rally", "rallies",
    "record", "high", "boom", "buy", "inflow", "inflows", "growth", "profit",
    "approval", "nod", "relief", "cut", "support", "up ", "rise", "rises",
)

BEARISH_WORDS = (
    "slump", "slumps", "plunge", "plunges", "fall", "falls", "drop", "drops",
    "loss", "sell", "outflow", "outflows", "hike", "low", "crash", "cautious",
    "concern", "concerns", "volatile", "war", "tariff", "inflation", "ban",
)

STATE_FILE = "seen_news.json"
MAX_ITEMS_PER_RUN = 15
SEND_DELAY_SEC = 1.0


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
            raw_ids = data.get("seen_ids", [])
            ids = [str(x) for x in raw_ids if isinstance(x, (str, int))]
            return ids, set(ids)
    except Exception as exc:
        print(f"[State] Warning reading {STATE_FILE}: {exc}")
    return [], set()


def save_state(seen_ids: list[str]) -> None:
    trimmed = seen_ids[-2000:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"seen_ids": trimmed}, f, ensure_ascii=False, indent=2)


def fetch_rss_items() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_in_run: set[str] = set()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    }

    for source_name, feed_url in RSS_FEEDS:
        try:
            req = urllib.request.Request(feed_url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                xml_data = resp.read()
            root = ET.fromstring(xml_data)
        except Exception as exc:
            print(f"[RSS] Failed fetching {source_name}: {exc}")
            continue

        for elem in root.iter():
            tag = elem.tag.split("}")[-1].lower()
            if tag not in ("item", "entry"):
                continue

            title = ""
            link = ""
            summary = ""
            guid = ""

            for child in elem:
                ctag = child.tag.split("}")[-1].lower()
                text = (child.text or "").strip()
                if ctag == "title" and not title:
                    title = text
                elif ctag == "link":
                    if text:
                        link = text
                    elif child.attrib.get("href"):
                        link = child.attrib["href"].strip()
                elif ctag in ("description", "summary") and not summary:
                    summary = text
                elif ctag in ("guid", "id") and not guid:
                    guid = text

            if not title:
                continue

            combined_text = f"{title} {summary}".lower()
            if not any(kw in combined_text for kw in MARKET_KEYWORDS):
                continue

            unique_basis = guid or link or title
            item_id = hashlib.sha256(unique_basis.encode("utf-8")).hexdigest()[:16]
            if item_id in seen_in_run:
                continue
            seen_in_run.add(item_id)

            items.append(
                {
                    "id": item_id,
                    "title": title,
                    "summary": summary[:350],
                    "link": link,
                    "source": source_name,
                }
            )

    return items


def analyze_news_locally(item: dict[str, Any]) -> str:
    """100% Python rule-based market & sector analyzer in Tamil (no external AI API)."""
    title = item.get("title", "").strip()
    summary = item.get("summary", "").strip()
    source = item.get("source", "Market Feed").strip()
    text = f"{title} {summary}".lower()

    # 1. Category detection
    if any(k in text for k in ("rbi", "repo", "inflation", "gdp", "bond", "yield", "budget", "tax")):
        category = "Macro & Policy (பொருளாதாரம் & கொள்கை)"
    elif any(k in text for k in ("fii", "fpi", "dii", "mutual fund", "stake")):
        category = "Institutional Flows (FII / DII முதலீட்டு நகர்வு)"
    elif any(k in text for k in ("q1", "q2", "q3", "q4", "earnings", "revenue", "profit", "dividend", "ipo")):
        category = "Corporate & Earnings (நிறுவன முடிவுகள்)"
    elif any(k in text for k in ("crude", "oil", "opec", "gold", "copper", "metal", "dollar", "rupee", "wall st", "nasdaq", "fed")):
        category = "Global & Commodities (உலகளாவிய & கமாடிட்டி)"
    else:
        category = "Equities & Market Action (பங்குச் சந்தை நிலவரம்)"

    # 2. Sentiment scoring
    bull_score = sum(1 for w in BULLISH_WORDS if w in text)
    bear_score = sum(1 for w in BEARISH_WORDS if w in text)

    if bull_score > bear_score:
        sentiment = "🟢 Bullish / நேர்மறை"
    elif bear_score > bull_score:
        sentiment = "🔴 Bearish / எச்சரிக்கை"
    else:
        sentiment = "🟡 Neutral / Mixed (இருபுற நகர்வு)"

    # 3. Sector mapping
    pos_sectors: list[str] = []
    neg_sectors: list[str] = []

    if "crude" in text or "oil" in text:
        if any(w in text for w in ("fall", "falls", "drop", "slump", "steady")):
            pos_sectors.extend(["Aviation", "Paints", "Tyres", "OMCs"])
            neg_sectors.append("Upstream Oil (ONGC, Oil India)")
        elif any(w in text for w in ("spike", "rise", "surge", "jump", "war")):
            pos_sectors.append("Upstream Oil (ONGC, Oil India)")
            neg_sectors.extend(["Aviation", "Paints", "Tyres", "OMCs"])

    if "rbi" in text or "rate" in text or "bond" in text:
        if any(w in text for w in ("hike", "slump", "inflation")):
            neg_sectors.extend(["Banking", "NBFCs", "Auto", "Realty"])
        elif "cut" in text:
            pos_sectors.extend(["Banking", "NBFCs", "Auto", "Realty"])

    if any(k in text for k in ("defence", "bel", "hal", "solar industries")):
        pos_sectors.append("Defence & Aerospace")

    if any(k in text for k in ("it ", "nasdaq", "us stocks", "tech")):
        if bull_score >= bear_score:
            pos_sectors.append("IT & Tech Exporters")
        else:
            neg_sectors.append("IT & Tech Exporters")

    if any(k in text for k in ("fii", "fpi", "nifty", "sensex")):
        if bull_score > bear_score:
            pos_sectors.extend(["Largecaps", "Private Banks"])
        elif bear_score > bull_score:
            neg_sectors.extend(["Index Heavyweights", "High-Beta Stocks"])

    if any(k in text for k in ("metal", "copper", "zinc", "steel")):
        if bull_score >= bear_score:
            pos_sectors.append("Metals & Mining")
        else:
            neg_sectors.append("Metals & Mining")

    if any(k in text for k in ("smallcap", "microcap")):
        if bull_score > bear_score:
            pos_sectors.append("Select Small/Microcaps")
        elif bear_score > bull_score:
            neg_sectors.append("High-Valuation Smallcaps")

    pos_str = ", ".join(dict.fromkeys(pos_sectors)) if pos_sectors else "செய்தியில் குறிப்பிட்ட பங்குகள் மட்டும்"
    neg_str = ", ".join(dict.fromkeys(neg_sectors)) if neg_sectors else "நேரடி எதிர்மறைத் துறை இல்லை"

    # 4. Trader impact guidance
    if "rbi" in text or "rate" in text:
        impact = "Bank Nifty மற்றும் வட்டி விகித உணர்திறன் (Rate-sensitive) பங்குகளில் volatility அதிகரிக்கலாம்; opening range breakout-க்குப் பிறகு trade எடுப்பது பாதுகாப்பானது."
    elif "fii" in text or "fpi" in text:
        impact = "Index heavyweights மற்றும் largecap பங்குகளில் institutional flow தொடர்ந்தால் trend வலுவாக இருக்கும்; FII/DII EOD டேட்டாவுடன் ஒப்பிட்டுப் பாருங்கள்."
    elif "crude" in text or "oil" in text:
        impact = "கச்சா எண்ணெய் விலையின் நகர்வு ரூபாய் மதிப்பு மற்றும் OMC / Paint பங்குகளில் உடனடி intraday நகர்வைத் தரும்."
    elif "options" in text or "nifty" in text or "sensex" in text:
        impact = "முக்கிய support/resistance நிலைகளுக்கு அருகில் option premium மாற்றம் வேகமாக இருக்கும்; strict stop-loss அவசியம்."
    else:
        impact = "சம்பந்தப்பட்ட பங்குகளில் ஆரம்ப volume மற்றும் price action உறுதிப்படுத்திய பிறகு intraday / swing வாய்ப்புகளைப் பார்க்கலாம்."

    return (
        f"📌 *Category:* {category}\n"
        f"📰 *News:* {title} _({source})_\n"
        f"📊 *Sentiment:* {sentiment}\n"
        f"✅ *Positive Sectors:* {pos_str}\n"
        f"⚠️ *Negative Sectors:* {neg_str}\n"
        f"🎯 *Trader Impact:* {impact}"
    )


def format_message(item: dict[str, Any], analysis: str) -> str:
    link = (item.get("link") or "").strip()
    link_line = f"\n🔗 [Source]({link})" if link else ""
    return f"🚨 *Kairalz Market News Alert*\n\n{analysis}{link_line}"


def send_telegram_message(bot_token: str, chat_id: str, text: str) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "Markdown",
        "disable_web_page_preview": False,
    }
    data = urllib.parse.urlencode(payload).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            if body.get("ok"):
                return True
            print(f"[Telegram] API returned ok=false: {body}")
            return False
    except Exception as exc:
        print(f"[Telegram] Error sending message: {exc}")
        return False


def main() -> None:
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not bot_token or not chat_id:
        raise RuntimeError("Missing required env vars: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")

    seen_ids, seen_set = load_state()
    fetched_items = fetch_rss_items()
    print(f"[Fetcher] Fetched {len(fetched_items)} market-relevant items.")

    new_items = [item for item in fetched_items if item["id"] not in seen_set][:MAX_ITEMS_PER_RUN]
    print(f"[Tracker] Found {len(new_items)} new items to process.")

    if not new_items:
        print("[Tracker] No new items found. Exiting cleanly.")
        return

    for item in new_items:
        item_id = item["id"]
        analysis = analyze_news_locally(item)
        msg = format_message(item, analysis)

        if send_telegram_message(bot_token, chat_id, msg):
            seen_ids.append(item_id)
            seen_set.add(item_id)
            save_state(seen_ids)
            print(f"[Sent] {item.get('title', item_id)}")
        time.sleep(SEND_DELAY_SEC)

    print("[Tracker] Run completed cleanly.")


if __name__ == "__main__":
    main()
