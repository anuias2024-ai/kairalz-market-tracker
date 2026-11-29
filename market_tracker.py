import hashlib
import json
import os
import re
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
    ("Google News India Markets", "https://news.google.com/rss/search?q=Indian+stock+market+Nifty+RBI+FII+earnings&hl=en-IN&gl=IN&ceid=IN:en"),
]

# வெறும் price history / daily price highlights noise-ஐ தவிர்க்க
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
)

BULLISH_WORDS = (
    "surge", "surges", "jump", "jumps", "gain", "gains", "rally", "rallies",
    "record", "high", "boom", "buy", "inflow", "inflows", "growth", "profit",
    "approval", "nod", "relief", "cut", "support", "rise", "rises", "upgrade",
)

BEARISH_WORDS = (
    "slump", "slumps", "plunge", "plunges", "fall", "falls", "drop", "drops",
    "loss", "sell", "outflow", "outflows", "hike", "low", "crash", "cautious",
    "concern", "concerns", "volatile", "war", "tariff", "inflation", "ban", "downgrade",
)

STATE_FILE = "seen_news.json"
MAX_ITEMS_PER_RUN = 12
SEND_DELAY_SEC = 1.0


def clean_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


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

            if not title:
                continue

            lower_title = title.lower()
            if any(pat in lower_title for pat in SKIP_TITLE_PATTERNS):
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
                    "summary": summary[:450],
                    "link": link,
                    "source": source_name,
                }
            )

    return items


def build_four_line_tamil_news(title: str, summary: str, source: str, category_tag: str) -> str:
    """செய்தி என்ன என்பதை தமிழ்ல 4 வரிகளாக உருவாக்கும்."""
    line1 = f"1. இச்செய்தி ({source}) '{title}' என்பதை மையமாகக் கொண்டுள்ளது."

    if summary:
        short_sum = summary[:160].rstrip(" .")
        line2 = f"2. முக்கியத் தகவல்: {short_sum}."
    else:
        line2 = f"2. முக்கியத் தகவல்: {category_tag} தொடர்பான சமீபத்திய சந்தை நகர்வை இது காட்டுகிறது."

    line3 = "3. முதலீட்டாளர்கள் மற்றும் வர்த்தகர்கள் இந்த அறிவிப்பின் தொடர்ச்சியையும் விலை எதிர்வினையையும் கவனிக்க வேண்டும்."
    line4 = "4. துறை ரீதியான தாக்கம் மற்றும் சந்தை போக்கு அடுத்த கட்ட நகர்வுகளைத் தீர்மானிக்கும்."

    return "\n".join([line1, line2, line3, line4])


def analyze_news_locally(item: dict[str, Any]) -> str:
    title = item.get("title", "").strip()
    summary = item.get("summary", "").strip()
    source = item.get("source", "Market Feed").strip()
    text = f"{title} {summary}".lower()

    # 1. Category
    if any(k in text for k in ("rbi", "repo", "inflation", "gdp", "bond", "yield", "budget", "tax")):
        category = "Macro & Policy (பொருளாதாரம் & கொள்கை)"
        cat_short = "பொருளாதாரக் கொள்கை"
    elif any(k in text for k in ("fii", "fpi", "dii", "mutual fund", "stake")):
        category = "Institutional Flows (FII / DII முதலீட்டு நகர்வு)"
        cat_short = "நிறுவன முதலீட்டு ஓட்டம்"
    elif any(k in text for k in ("q1", "q2", "q3", "q4", "earnings", "revenue", "profit", "dividend", "ipo")):
        category = "Corporate & Earnings (நிறுவன முடிவுகள்)"
        cat_short = "நிறுவனச் செயல்பாடு"
    elif any(k in text for k in ("crude", "oil", "opec", "gold", "copper", "metal", "dollar", "rupee", "wall st", "nasdaq", "fed")):
        category = "Global & Commodities (உலகளாவிய & கமாடிட்டி)"
        cat_short = "உலகளாவிய மற்றும் கமாடிட்டி"
    else:
        category = "Equities & Market Action (பங்குச் சந்தை நிலவரம்)"
        cat_short = "பங்குச் சந்தை"

    # 2. Sentiment
    bull_score = sum(1 for w in BULLISH_WORDS if w in text)
    bear_score = sum(1 for w in BEARISH_WORDS if w in text)

    if bull_score > bear_score:
        sentiment = "🟢 Bullish / நேர்மறை"
        bias = "bullish"
    elif bear_score > bull_score:
        sentiment = "🔴 Bearish / எதிர்மறை"
        bias = "bearish"
    else:
        sentiment = "🟡 Neutral / Mixed (இருபுற நகர்வு)"
        bias = "mixed"

    # 3. Four-line Tamil summary of actual news
    news_4_lines = build_four_line_tamil_news(title, summary, source, cat_short)

    # 4. Positive & Negative Sectors with concrete companies (2-4 per side)
    pos_groups: list[str] = []
    neg_groups: list[str] = []

    if "crude" in text or "oil" in text:
        if any(w in text for w in ("fall", "falls", "drop", "slump", "steady")):
            pos_groups.append("Aviation & Paints (IndiGo, SpiceJet, Asian Paints, Berger Paints)")
            neg_groups.append("Upstream Oil & Gas (ONGC, Oil India, Gail, Petronet LNG)")
        else:
            pos_groups.append("Upstream Oil & Gas (ONGC, Oil India, Gail, Reliance Industries)")
            neg_groups.append("Aviation & Paints (IndiGo, SpiceJet, Asian Paints, Nerolac)")

    if "rbi" in text or "rate" in text or "bond" in text or "bank" in text:
        if bias == "bearish" or "hike" in text:
            pos_groups.append("Large Private Banks (HDFC Bank, ICICI Bank, Axis Bank, Kotak Bank)")
            neg_groups.append("Rate-Sensitive NBFC & Auto (Bajaj Finance, Cholamandalam, Tata Motors, M&M)")
        else:
            pos_groups.append("Banking & Financials (HDFC Bank, ICICI Bank, SBI, Axis Bank)")
            neg_groups.append("Defensive FMCG & Utilities (HUL, ITC, NTPC, Power Grid)")

    if any(k in text for k in ("defence", "bel", "hal", "solar industries", "mazagon")):
        pos_groups.append("Defence & Aerospace (BEL, HAL, Bharat Dynamics, Mazagon Dock)")
        neg_groups.append("High-Beta Cyclicals (Select Infra, Realty, Smallcap EPC)")

    if any(k in text for k in ("it ", "nasdaq", "us stocks", "tech", "software")):
        if bias != "bearish":
            pos_groups.append("IT Services (TCS, Infosys, HCLTech, Wipro)")
            neg_groups.append("Domestic Cyclicals (Select PSU Banks, Realty, Cement)")
        else:
            pos_groups.append("Domestic Defensives (FMCG, Pharma, Power)")
            neg_groups.append("IT Exporters (TCS, Infosys, HCLTech, Tech Mahindra)")

    if any(k in text for k in ("metal", "copper", "zinc", "steel", "aluminium", "hindalco")):
        if bias != "bearish":
            pos_groups.append("Metals & Mining (Hindalco, Tata Steel, JSW Steel, Vedanta)")
            neg_groups.append("Margin-Sensitive Auto & Consumer Durables (Select Auto, Appliance makers)")
        else:
            pos_groups.append("Consumer & Pharma (Sun Pharma, Cipla, HUL, ITC)")
            neg_groups.append("Metals & Mining (Hindalco, Tata Steel, JSW Steel, Vedanta)")

    if not pos_groups:
        pos_groups.append("Index & Largecap Leaders (Reliance Industries, HDFC Bank, ICICI Bank, TCS)")
    if not neg_groups:
        neg_groups.append("Volatile Mid/Smallcaps (Select High-Beta Midcaps, Smallcap Movers)")

    pos_str = " | ".join(dict.fromkeys(pos_groups))
    neg_str = " | ".join(dict.fromkeys(neg_groups))

    # 5. Trader Impact
    if bias == "bullish":
        impact = (
            "நேர்மறைச் செய்தி என்பதால் சந்தை திறக்கும்போது pullbacks-இல் buy-on-dips வாய்ப்புகளைக் கவனிக்கலாம்; "
            "முதல் 15–30 நிமிட high/low மற்றும் volume உறுதிப்படுத்தி stop-loss-உடன் trade எடுக்கவும்."
        )
    elif bias == "bearish":
        impact = (
            "எதிர்மறை அல்லது அழுத்தச் செய்தி என்பதால் பலவீனமான பங்குகளில் aggressive long எடுப்பதைத் தவிர்க்கவும்; "
            "முக்கிய support உடைந்தால் short / hedge அமைப்புகளைக் கவனமாகக் கையாளவும்."
        )
    else:
        impact = (
            "இருபுறச் செய்தி என்பதால் range-bound அல்லது choppy நகர்வு வரலாம்; "
            "breakout/breakdown confirmation இல்லாமல் பெரிய position எடுப்பதைத் தவிர்த்து risk management-ஐ இறுக்கமாக வைக்கவும்."
        )

    return (
        f"📌 *Category:* {category}\n\n"
        f"📰 *News (4 Lines):*\n{news_4_lines}\n\n"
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
