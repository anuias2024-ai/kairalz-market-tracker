import json
import os
import time
import feedparser
import requests
from google import genai

SEEN_FILE = "seen_news.json"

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
]


def load_seen_news() -> set:
    if not os.path.exists(SEEN_FILE):
        return set()
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return set(data.get("seen_ids", []))
    except Exception as e:
        print(f"Error loading {SEEN_FILE}: {e}")
        return set()


def save_seen_news(seen_ids: set) -> None:
    trimmed = list(seen_ids)[-500:]
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump({"seen_ids": trimmed}, f, ensure_ascii=False, indent=2)


def is_market_relevant(title: str, summary: str) -> bool:
    text = f"{title} {summary}".lower()
    return any(kw in text for kw in MARKET_KEYWORDS)


def fetch_news(seen_ids: set) -> list:
    new_items = []
    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:15]:
                title = (entry.get("title") or "").strip()
                link = (entry.get("link") or "").strip()
                summary = (entry.get("summary") or entry.get("description") or "").strip()
                item_id = entry.get("id") or link or title

                if not title or not item_id:
                    continue
                if item_id in seen_ids:
                    continue
                if not is_market_relevant(title, summary):
                    continue

                new_items.append({
                    "id": item_id,
                    "title": title,
                    "summary": summary,
                    "link": link,
                })
        except Exception as e:
            print(f"Error fetching feed {url}: {e}")
    return new_items


def analyze_with_gemini(client: genai.Client, item: dict) -> str:
    prompt = f"""
You are a financial market analyst for **Kairalz Markets**.
Analyze the following stock market / macroeconomic news and write a crisp, actionable briefing in **Tamil script**, while keeping standard financial & market terms in **English** (such as Nifty, Bank Nifty, Sensex, F&O, RBI, Repo Rate, FII, DII, IPO, Earnings, Breakout, Support, Resistance, Bullish, Bearish, Volatility, Large Cap, Mid Cap, Sectoral).

Strictly follow this exact output format:

📌 **Category:** <Markets / Macro & RBI / Institutional Flows / Corporate & Earnings / Global & Commodities>

📰 **News:** <2–3 clear lines in Tamil explaining what happened and key numbers if any>

🏭 **Affected Sectors:** <Relevant sectors/indices in English/Tamil, e.g., Banking, IT, Auto, Nifty 50>

📊 **How It Will Affect Traders:** <2–3 practical lines in Tamil explaining potential market bias, volatility, or trader watchpoints — no buy/sell investment advice>

News Title: {item["title"]}
News Summary: {item["summary"]}
"""
    response = client.models.generate_content(
        model="gemini-2.5-flash",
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
        # Fallback without Markdown parse_mode if special characters cause formatting error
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
        raise RuntimeError("Missing one or more required environment variables: GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID")

    client = genai.Client(api_key=gemini_key)
    seen_ids = load_seen_news()
    new_items = fetch_news(seen_ids)

    print(f"Found {len(new_items)} new market-relevant items.")

    # Cap alerts per single 5-minute run to avoid spam on first run
    for item in new_items[:5]:
        try:
            analysis = analyze_with_gemini(client, item)
            link_line = f"\n🔗 [Source]({item['link']})" if item.get("link") else ""
            message = f"🚨 *Kairalz Market News Alert*\n\n{analysis}{link_line}"

            if send_telegram_message(bot_token, chat_id, message):
                seen_ids.add(item["id"])
                save_seen_news(seen_ids)
                print(f"Sent alert for: {item['title']}")
                time.sleep(1.5)
        except Exception as e:
            print(f"Failed processing item '{item['title']}': {e}")


if __name__ == "__main__":
    main()
