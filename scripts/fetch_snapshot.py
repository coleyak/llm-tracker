"""
Pulls current model pricing from the OpenRouter API, compares it against the most
recent snapshot stored in data/pricing.db, and writes a new row ONLY when something
changed: a brand-new model appeared, or an existing model's price moved.

This is intentionally diff-based rather than "write a full snapshot every day" —
otherwise the database fills up with hundreds of identical rows for models whose
price hasn't moved, and the price-history table stops being useful for finding
"when did X actually change" without post-hoc filtering.

Usage:
    python scripts/fetch_snapshot.py            # normal run, writes changes to DB
    python scripts/fetch_snapshot.py --dry-run   # fetch + diff, print only, no writes

Env:
    OPENROUTER_API_KEY   optional — the /models list endpoint is public and doesn't
                          require a key as of this writing, but pass one via this env
                          var if OpenRouter starts requiring auth for it later.
"""

import argparse
import datetime
import os
import sqlite3
import sys
from pathlib import Path

import requests

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
DB_PATH = Path(__file__).parent.parent / "data" / "pricing.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id TEXT NOT NULL,
    display_name TEXT,
    checked_date TEXT NOT NULL,
    input_price_per_million REAL,
    output_price_per_million REAL,
    context_length INTEGER,
    change_type TEXT NOT NULL,      -- 'new' or 'price_change'
    raw_prompt_price TEXT,          -- original per-token string from OpenRouter, kept for audit
    raw_completion_price TEXT
);
CREATE INDEX IF NOT EXISTS idx_price_history_model_date
    ON price_history (model_id, checked_date);
"""


def is_duplicate_variant(model_id):
    """
    OpenRouter's model list includes entries that aren't distinct models:
      - "provider/model:batch"  -- same model at a discounted batch rate
      - "~provider/model-latest" -- a floating alias that just points at
        whatever model is currently newest

    Both would create a second data point for a model that's already tracked
    under its own id, so they're skipped entirely rather than stored.
    """
    return model_id.startswith("~") or model_id.endswith(":batch")


def fetch_models():
    headers = {}
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    resp = requests.get(OPENROUTER_MODELS_URL, headers=headers, timeout=30)
    resp.raise_for_status()
    payload = resp.json()

    # NOTE: verify this against a live response the first time you run this —
    # OpenRouter's documented shape is {"data": [ {...model...}, ... ]} but
    # third-party API shapes drift, so don't trust this blindly on first run.
    return payload["data"]


def to_per_million(per_token_str):
    """OpenRouter prices are per-token strings like "0.000003". Convert to per-1M USD."""
    if per_token_str in (None, ""):
        return None
    try:
        return round(float(per_token_str) * 1_000_000, 6)
    except (TypeError, ValueError):
        return None


def get_latest_prices(conn):
    """Returns {model_id: (input_price, output_price)} from the most recent row per model."""
    rows = conn.execute("""
        SELECT model_id, input_price_per_million, output_price_per_million
        FROM price_history
        WHERE (model_id, checked_date) IN (
            SELECT model_id, MAX(checked_date)
            FROM price_history
            GROUP BY model_id
        )
    """).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="fetch and diff, but don't write to the DB")
    args = parser.parse_args()

    today = datetime.date.today().isoformat()

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)

    try:
        models = fetch_models()
    except requests.RequestException as e:
        print(f"Failed to fetch from OpenRouter: {e}", file=sys.stderr)
        sys.exit(1)

    latest = get_latest_prices(conn)

    new_models, price_changes, unchanged, skipped = [], [], 0, 0
    to_insert = []

    for m in models:
        model_id = m.get("id")
        if not model_id:
            continue

        if is_duplicate_variant(model_id):
            skipped += 1
            continue

        pricing = m.get("pricing", {})
        raw_input = pricing.get("prompt")
        raw_output = pricing.get("completion")
        input_price = to_per_million(raw_input)
        output_price = to_per_million(raw_output)
        context_length = m.get("context_length")
        display_name = m.get("name")

        prior = latest.get(model_id)

        if prior is None:
            change_type = "new"
            new_models.append(model_id)
        elif prior != (input_price, output_price):
            change_type = "price_change"
            price_changes.append((model_id, prior, (input_price, output_price)))
        else:
            unchanged += 1
            continue  # nothing to write

        to_insert.append((
            model_id, display_name, today, input_price, output_price,
            context_length, change_type, raw_input, raw_output,
        ))

    print(f"Checked {len(models)} models from OpenRouter on {today}")
    print(f"  {len(new_models)} new, {len(price_changes)} price change(s), "
          f"{unchanged} unchanged, {skipped} skipped (batch/alias variants)\n")

    if new_models:
        print("New models:")
        for mid in new_models:
            print(f"  + {mid}")
        print()

    if price_changes:
        print("Price changes:")
        for mid, before, after in price_changes:
            print(f"  ~ {mid}: {before} -> {after}")
        print()

    if args.dry_run:
        print("(--dry-run: no rows written)")
        conn.close()
        return

    conn.executemany("""
        INSERT INTO price_history
            (model_id, display_name, checked_date, input_price_per_million,
             output_price_per_million, context_length, change_type,
             raw_prompt_price, raw_completion_price)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, to_insert)
    conn.commit()
    conn.close()

    print(f"Wrote {len(to_insert)} row(s) to {DB_PATH}")


if __name__ == "__main__":
    main()