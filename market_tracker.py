import json
import os
import time
from datetime import datetime, timezone, timedelta
import feedparser
import requests
from google import genai

SEEN_FILE = "seen_news.json"
IST = timezone(timedelta(hours=5, minutes=30))

RSS_FEEDS = [
    "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms",
    "https://www.livemint.com/rss/markets",
    "https://feeds.feedburner.com/ndtvprofit-latest",
]

MARKET_KEYWORDS = [
    "nifty", "sensex", "bank nifty", "f&o", "futures", "options",
    "rbi", "repo rate", "inflation", "cpi", "wpi", "gdp",
    "fii", "dii", "sebi", "ipo", "earnings", "quarterly results",
    "q1", "q2", "q3", "q4", "dividend", "buyback", "stock split",
    "bonus", "merger", "acquisition", "order win", "contract",
    "crude oil", "gold", "silver", "rupee", "inr", "us fed", "fed rate",
    "tariff", "budget", "fiscal", "monsoon", "auto sales", "pmi",
    "it sector", "pharma", "banking", "metal", "defence", "energy",
    "gift nifty", "holiday", "nasdaq", "dow",
]


def load_state() -> dict:
    if not os.path.exists(SEEN_FILE):
        return {"seen_ids": [], "last_morning_calendar_date": ""}
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return {
                "seen_ids": list(data.get("seen_ids", [])),
                "last_morning_calendar_date": str(data.get("last_morning_calendar_date", "")),
            }
    except Exception as e:
        print(f"Error loading {SEEN_FILE}: {e}")
        return {"seen_ids": [], "last_morning_calendar_date": ""}


def save_state(seen_ids: list, last_morning_calendar_date: str) -> None:
    trimmed = seen_ids[-500:]
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {
                "seen_ids": trimmed,
                "last_morning_calendar_date": last_morning_calendar_date,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )


def is_market_relevant(title: str, summary: str) -> bool:
    text = f"{title} {summary}".lower()
    return any(kw in text for kw in MARKET_KEYWORDS)


def fetch_recent_headlines(limit_per_feed: int = 15) -> list:
    items = []
    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:limit_per_feed]:
                title = (entry.get("title") or "").strip()
                link = (entry.get("link") or "").strip()
                summary = (entry.get("summary") or entry.get("description") or "").strip()
                item_id = entry.get("id") or link or title

                if not title or not item_id:
                    continue

                items.append({
                    "id": item_id,
                    "title": title,
                    "summary": summary,
                    "link": link,
                })
        except Exception as e:
            print(f"Error fetching feed {url}: {e}")
    return items


def analyze_with_gemini(client: genai.Client, item: dict) -> str:
    prompt = f"""
You are a financial market analyst for **Kairalz Markets**.
Analyze the following stock market / macroeconomic news and write a crisp, actionable briefing in **Tamil script**, while keeping standard financial & market terms in **English** (such as Nifty, Bank Nifty, Sensex, F&O, RBI, Repo Rate, FII, DII, IPO, Earnings, Breakout, Support, Resistance, Bullish, Bearish, Volatility, Large Cap, Mid Cap, Sectoral).

Strictly follow this exact output format:

📌 **Category:** <Markets / Macro & RBI / Institutional Flows / Corporate & Earnings / Global & Commodities>

📰 **News:** <2–3 clear lines in Tamil explaining what happened and key numbers if any>

📈 **Positive Sectors:** <Benefiting sectors/indices in English/Tamil, or None if not applicable>

📉 **Negative Sectors:** <Negatively impacted sectors/indices in English/Tamil, or None if not applicable>

📊 **How It Will Affect Traders:** <2–3 practical lines in Tamil explaining potential market bias, volatility, or trader watchpoints — no buy/sell investment advice>

News Title: {item["title"]}
News Summary: {item["summary"]}
"""
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=prompt,
    )
    return (response.text or "").strip()


def should_send_morning_calendar(now_ist: datetime, last_date_str: str) -> bool:
    today_str = now_ist.strftime("%Y-%m-%d")
    if last_date_str == today_str:
        return False
    # Pre-market morning window: 08:25 AM to 09:10 AM IST (before 9:15 AM open)
    current_minutes = now_ist.hour * 60 + now_ist.minute
    start_minutes = 8 * 60 + 25   # 08:25 AM IST
    end_minutes = 9 * 60 + 10     # 09:10 AM IST
    return start_minutes <= current_minutes <= end_minutes


def build_morning_calendar(client: genai.Client, now_ist: datetime, headlines: list) -> str:
    formatted_date = now_ist.strftime("%d %B %Y (%A)")
    snippets = "\n".join(
        f"- {h['title']}: {h['summary'][:180]}" for h in headlines[:25]
    )

    prompt = f"""
You are the pre-market desk analyst for **Kairalz Markets**.
Today is **{formatted_date}** (IST). Prepare the **Morning Market Calendar** briefing before the 9:15 AM IST market open using ONLY the provided morning feed headlines and general market calendar facts that are explicitly verified; if specific GIFT Nifty points, exact holiday status, or exact earnings names are not explicitly stated in the headlines, clearly write "Feed-ல் தகவல் இல்லை" instead of guessing numbers or dates.

Write the descriptive explanations in **Tamil script** with standard financial terms in **English** (Nifty, Bank Nifty, GIFT Nifty, Nasdaq, Dow Jones, F&O, Support, Resistance, Earnings, Holiday).

Strictly follow this exact structure:

🌅 **KAIRALZ MARKETS | MORNING MARKET CALENDAR**
📅 **{formatted_date}**

🚀 **GIFT Nifty Status:**
- **GIFT Nifty / Pre-Market Cue:** <Status from headlines or "Feed-ல் தகவல் இல்லை">
- **Opening Signal:** <Brief opening outlook in Tamil based on available cues>

🏛️ **Market Status:**
- **Today (NSE/BSE):** <Open / Holiday / Weekend status; if unconfirmed in feed, state clearly>
- **Next Holiday / Watch:** <Only if mentioned in headlines or clearly known; otherwise "Feed-ல் தகவல் இல்லை">

📊 **Today's Key Economic & Corporate Events:**
- **Earnings & Corporate:** <Companies/results mentioned in headlines, or "Feed-ல் தகவல் இல்லை">
- **Macro & Events:** <Economic data/RBI/global triggers mentioned in headlines, or "Feed-ல் தகவல் இல்லை">

🌍 **Global & Overnight Cues:**
- **US Markets (Nasdaq / Dow):** <Overnight US market cues from headlines, or "Feed-ல் தகவல் இல்லை">
- **Key Levels / Watchpoints:** <Mention only if present in headlines; otherwise "Feed-ல் தகவல் இல்லை">

Morning Feed Headlines:
{snippets}
"""
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=prompt,
    )
    return (response.text or "").strip()


def send_telegram_message(bot_token: str, chat_id: str, text: str) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "Markdown",
        "disable_web_page_preview": True,
    }
    resp = requests.post(url, json=payload, timeout=20)
    if resp.status_code != 200:
        payload.pop("parse_mode", None)
        resp = requests.post(url, json=payload, timeout=20)
    if resp.status_code == 200:
        return True
    print(f"Telegram API error ({resp.status_code}): {resp.text}")
    return False


def main() -> None:
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not gemini_key or not bot_token or not chat_id:
        raise RuntimeError(
            "Missing one or more required environment variables: GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID"
        )

    client = genai.Client(api_key=gemini_key)
    state = load_state()
    seen_ids = state["seen_ids"]
    seen_set = set(seen_ids)
    last_morning_date = state["last_morning_calendar_date"]

    now_ist = datetime.now(IST)
    recent_headlines = fetch_recent_headlines(limit_per_feed=15)

    # 1. Morning Market Calendar (once daily around 8:25 AM - 9:10 AM IST, before 9:15 AM)
    if should_send_morning_calendar(now_ist, last_morning_date):
        try:
            calendar_msg = build_morning_calendar(client, now_ist, recent_headlines)
            if send_telegram_message(bot_token, chat_id, calendar_msg):
                last_morning_date = now_ist.strftime("%Y-%m-%d")
                save_state(seen_ids, last_morning_date)
                print(f"Sent Morning Market Calendar for {last_morning_date}")
                time.sleep(1.5)
        except Exception as e:
            print(f"Failed sending Morning Market Calendar: {e}")

    # 2. Regular 5-minute market news alerts
    new_items = [
        item for item in recent_headlines
        if item["id"] not in seen_set and is_market_relevant(item["title"], item["summary"])
    ]

    print(f"Found {len(new_items)} new market-relevant items.")

    for item in new_items[:5]:
        try:
            analysis = analyze_with_gemini(client, item)
            link_line = f"\n🔗 [Source]({item['link']})" if item.get("link") else ""
            message = f"🚨 *Kairalz Market News Alert*\n\n{analysis}{link_line}"

            if send_telegram_message(bot_token, chat_id, message):
                seen_ids.append(item["id"])
                seen_set.add(item["id"])
                save_state(seen_ids, last_morning_date)
                print(f"Sent alert for: {item['title']}")
                time.sleep(1.5)
        except Exception as e:
            print(f"Failed processing item '{item['title']}': {e}")


if __name__ == "__main__":
    main()
