import json
import os
import random
import time
from typing import Any
from google import genai
from google.genai import types

# உங்க account-ல available இருக்குற models-ஐ மட்டும் போடுங்க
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

BATCH_SIZE = 5
MAX_AI_ATTEMPTS = 3
INTER_BATCH_SLEEP_SEC = 1.5


def create_gemini_client(api_key: str) -> genai.Client:
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=45_000),  # 45 வினாடி timeout
    )


def call_gemini_with_retry(
    client: genai.Client,
    prompt: str,
    max_attempts: int = MAX_AI_ATTEMPTS,
) -> str:
    """503 / timeout போன்ற தற்காலிக எரர்களுக்கு retry + fallback model பயன்படுத்தும்."""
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
