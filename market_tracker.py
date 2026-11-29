import hashlib
import json
import os
import random
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any
from google import genai
from google.genai import types

MODELS = ["gemini-3.8-flash", "gemini-2.5-flash-lite"]

TRANSIENT_ERRORS = (
    "503",
    "429",
    "500",
    "UNAVAILABLE",
    "disconnected",
    "timed out",
    "timeout",
    "RESOURCE_EXHAUSTED",
)

RSS_FEEDS = [
    ("Economic Times Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Economic Times Stocks", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms"),
    ("Moneycontrol Markets", "https://www.moneycontrol.com/rss/marketreports.xml"),
    ("Business Standard Markets", "https://www.business-standard.com/rss/markets-106.html"),
    ("Livemint Markets", "https://www.livemint.com/rss/markets"),
]

MARKET_KEYWORDS = (
    "nifty",
    "sensex",
    "bank nifty",
    "rbi",
    "repo",
    "fii",
    "fpi",
    "dii",
    "ipo",
    "earnings",
    "q1",
    "q2",
    "q3",
    "q4",
    "dividend",
    "sebi",
    "stock",
    "stocks",
    "equity",
    "futures",
    "options",
    "f&o",
    "crude",
    "rupee",
    "inflation",
    "gdp",
    "budget",
    "defence",
    "it ",
    "pharma",
    "auto",
    "metal",
    "market",
)

STATE_FILE = "seen_news.json"
BATCH_SIZE = 5
MAX_AI_ATTEMPTS = 3
INTER_BATCH_SLEEP_SEC = 1.5
MAX_ITEMS_PER_RUN = 25


def create_gemini_client(api_key: str) -> genai.Client:
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=45_000),
    )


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

    for source_name, feed_url in RSS_FEEDS:
        try:
            req = urllib.request.Request(
                feed_url,
                headers={"User-Agent": "Mozilla/5.0 (KairalzMarketsBot/1.0)"},
            )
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
                    "summary": summary[:400],
                    "link": link,
                    "source": source_name,
                }
            )

    return items


def call_gemini_with_retry(
    client: genai.Client,
    prompt: str,
    max_attempts: int = MAX_AI_ATTEMPTS,
) -> str:
    for model in MODELS:
        for attempt in range(max_attempts):
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=prompt,
                )
                text = (response.text or "").strip()
                if text:
                    return text
            except Exception as exc:
                err_str = str(exc)
                if not any(token in err_str for token in TRANSIENT_ERRORS):
                    raise
                wait_sec = (2 ** attempt) * 3 + random.uniform(0.2, 1.2)
                print(
                    f"[Gemini] {model} attempt {attempt + 1}/{max_attempts} failed "
                    f"({err_str[:120]}). Retrying in {wait_sec:.1f}s..."
                )
                time.sleep(wait_sec)
        print(f"[Gemini] Switching from '{model}' to next fallback model.")
    return ""


def build_batch_prompt(items: list[dict[str, Any]]) -> str:
    formatted_items = []
    for idx, item in enumerate(items, start=1):
        formatted_items.append(
            f"Item {idx}:\n"
            f"- Title: {item.get('title', '').strip()}\n"
            f"- Summary: {item.get('summary', '').strip()}\n"
            f"- Source: {item.get('source', '').strip()}"
        )
    joined = "\n\n".join(formatted_items)

    return (
        "You are a financial market analyst. Analyze each news item below in Tamil "
        "for Indian equity, derivatives, and macro traders.\n"
        "Return a valid JSON array with one object per item in the exact same order:\n"
        '[{"index": 1, "analysis": "Category: ...\\nNews: ...\\n'
        'Positive Sectors: ...\\nNegative Sectors: ...\\nHow It Will Affect Traders: ..."}]\n\n'
        f"{joined}"
    )


def parse_batch_response(raw_text: str, expected_count: int) -> dict[int, str]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(lines[1:-1] if lines[-1].startswith("```") else lines[1:]).strip()

    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return {}

    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return {}

    results: dict[int, str] = {}
    if isinstance(parsed, list):
        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            idx = entry.get("index")
            analysis = (entry.get("analysis") or "").strip()
            if isinstance(idx, int) and 1 <= idx <= expected_count and analysis:
                results[idx] = analysis
    return results


def format_fallback_message(item: dict[str, Any]) -> str:
    title = item.get("title", "Market Update").strip()
    link = (item.get("link") or "").strip()
    link_line = f"\n🔗 [Source]({link})" if link else ""
    return (
        f"🚨 *Kairalz Market News Alert*\n\n"
        f"📰 *Headline:* {title}\n"
        f"⚠️ _AI analysis தற்காலிகமாக கிடைக்கவில்லை._"
        f"{link_line}"
    )


def format_ai_message(item: dict[str, Any], analysis: str) -> str:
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


def process_news_batches(
    client: genai.Client,
    new_items: list[dict[str, Any]],
    seen_ids: list[str],
    seen_set: set[str],
    send_telegram_fn,
    save_state_fn,
) -> None:
    for batch_start in range(0, len(new_items), BATCH_SIZE):
        batch = new_items[batch_start : batch_start + BATCH_SIZE]
        prompt = build_batch_prompt(batch)

        analyses_by_idx: dict[int, str] = {}
        try:
            raw_response = call_gemini_with_retry(client, prompt, max_attempts=MAX_AI_ATTEMPTS)
            if raw_response:
                analyses_by_idx = parse_batch_response(raw_response, len(batch))
        except Exception as exc:
            print(f"[Batch] Non-transient Gemini error: {exc}. Falling back to headline + link.")

        for offset, item in enumerate(batch, start=1):
            item_id = item["id"]
            if item_id in seen_set:
                continue

            analysis = analyses_by_idx.get(offset)
            msg = format_ai_message(item, analysis) if analysis else format_fallback_message(item)

            if send_telegram_fn(msg):
                seen_ids.append(item_id)
                seen_set.add(item_id)
                save_state_fn()
                print(f"[Sent] {item.get('title', item_id)}")

        if batch_start + BATCH_SIZE < len(new_items):
            time.sleep(INTER_BATCH_SLEEP_SEC)


def main() -> None:
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not gemini_key or not bot_token or not chat_id:
        raise RuntimeError("Missing required env vars: GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, or TELEGRAM_CHAT_ID")

    seen_ids, seen_set = load_state()
    fetched_items = fetch_rss_items()
    print(f"[Fetcher] Fetched {len(fetched_items)} market-relevant items.")

    new_items = [item for item in fetched_items if item["id"] not in seen_set][:MAX_ITEMS_PER_RUN]
    print(f"[Tracker] Found {len(new_items)} new items to process.")

    if not new_items:
        print("[Tracker] No new items found. Exiting cleanly.")
        return

    client = create_gemini_client(gemini_key)
    process_news_batches(
        client=client,
        new_items=new_items,
        seen_ids=seen_ids,
        seen_set=seen_set,
        send_telegram_fn=lambda m: send_telegram_message(bot_token, chat_id, m),
        save_state_fn=lambda: save_state(seen_ids),
    )
    print("[Tracker] Run completed.")


if __name__ == "__main__":
    main()
