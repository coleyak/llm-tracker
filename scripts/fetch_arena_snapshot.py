#!/usr/bin/env python3
"""
Pulls the current Arena (formerly LMArena) Text leaderboard from a community-run
JSON mirror, compares it against the most recent snapshot stored in
data/arena_history.db, and writes a new row ONLY when something changed: a model
newly appears in the tracked leaderboard, or an existing model's Elo score moves.

Same diff-based approach as fetch_snapshot.py, for the same reason: a daily full
dump would bury real changes in a sea of identical unchanged rows.

DATA SOURCE CAVEAT (read this before trusting the pipeline unattended):
Arena (arena.ai) does not publish an official public API. This script pulls from
a third-party community mirror (api.wulong.dev, backed by the GitHub repo
oolong-tea-2026/arena-ai-leaderboards) that scrapes arena.ai daily and republishes
it as JSON. That means two extra failure modes beyond the usual API-shape drift:
  1. The mirror itself could go down, change its schema, or stop updating —
     this is a much less durable dependency than OpenRouter's own official API.
  2. The mirror currently only returns the top ~30 models on the Text leaderboard
     (no pagination parameter has been found to work as of 2026-08-12) — most
     models in models.yaml will legitimately never appear here, which is normal,
     not a bug.
Re-run with --dry-run periodically and eyeball the output before trusting it blindly.

Usage:
    python scripts/fetch_arena_snapshot.py             # normal run, writes changes to DB
    python scripts/fetch_arena_snapshot.py --dry-run    # fetch + diff, print only, no writes
    python scripts/fetch_arena_snapshot.py --board code # pull a different Arena board (default: text)
"""

import argparse
import datetime
import sqlite3
import sys
from pathlib import Path

import requests

ARENA_MIRROR_URL = "https://api.wulong.dev/arena-ai-leaderboards/v1/leaderboard"
DB_PATH = Path(__file__).parent.parent / "data" / "arena_history.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS elo_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    board TEXT NOT NULL,            -- e.g. 'text', 'code' — Arena tracks several boards
    model_id TEXT NOT NULL,         -- Arena's own model string, e.g. 'gpt-5.6-sol-xhigh'
    vendor TEXT,
    checked_date TEXT NOT NULL,
    rank INTEGER,
    score REAL,
    ci REAL,
    votes INTEGER,
    change_type TEXT NOT NULL,      -- 'new' or 'score_change'
    source_last_updated TEXT        -- the "as of" date the mirror itself reports, e.g. 'Aug 12, 2026'
);
CREATE INDEX IF NOT EXISTS idx_elo_history_model_date
    ON elo_history (board, model_id, checked_date);
"""


def fetch_leaderboard(board):
    resp = requests.get(ARENA_MIRROR_URL, params={"name": board}, timeout=30)
    resp.raise_for_status()
    payload = resp.json()

    # NOTE: verify this against a live response the first time you run this for a
    # new board — the mirror's documented shape is {"meta": {...}, "models": [...]}
    # but this is an unofficial third-party scraper, so schema drift is more likely
    # here than for OpenRouter.
    return payload["meta"], payload["models"]


def get_latest_scores(conn, board):
    """Returns {model_id: (rank, score)} from the most recent row per model on this board."""
    rows = conn.execute("""
        SELECT model_id, rank, score
        FROM elo_history
        WHERE board = ? AND (model_id, checked_date) IN (
            SELECT model_id, MAX(checked_date)
            FROM elo_history
            WHERE board = ?
            GROUP BY model_id
        )
    """, (board, board)).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="fetch and diff, but don't write to the DB")
    parser.add_argument("--board", default="text", help="Arena board to pull (default: text)")
    args = parser.parse_args()

    today = datetime.date.today().isoformat()

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)

    try:
        meta, models = fetch_leaderboard(args.board)
    except requests.RequestException as e:
        print(f"Failed to fetch Arena '{args.board}' board: {e}", file=sys.stderr)
        sys.exit(1)
    except (KeyError, ValueError) as e:
        print(f"Unexpected response shape from the mirror — schema may have drifted: {e}", file=sys.stderr)
        sys.exit(1)

    latest = get_latest_scores(conn, args.board)

    new_entries, score_changes, unchanged = [], [], 0
    to_insert = []

    for m in models:
        model_id = m.get("model")
        if not model_id:
            continue

        rank = m.get("rank")
        score = m.get("score")
        ci = m.get("ci")
        votes = m.get("votes")
        vendor = m.get("vendor")

        prior = latest.get(model_id)

        if prior is None:
            change_type = "new"
            new_entries.append((model_id, rank, score))
        elif prior[1] != score:
            change_type = "score_change"
            score_changes.append((model_id, prior, (rank, score)))
        else:
            unchanged += 1
            continue

        to_insert.append((
            args.board, model_id, vendor, today, rank, score, ci, votes,
            change_type, meta.get("last_updated"),
        ))

    print(f"Checked {len(models)} models on Arena's '{args.board}' board "
          f"(mirror reports 'as of {meta.get('last_updated')}')")
    print(f"  {len(new_entries)} new, {len(score_changes)} score change(s), {unchanged} unchanged\n")

    if new_entries:
        print("New entries:")
        for mid, rank, score in new_entries:
            print(f"  + #{rank} {mid}: {score}")
        print()

    if score_changes:
        print("Score changes:")
        for mid, before, after in score_changes:
            print(f"  ~ {mid}: rank {before[0]} / {before[1]} -> rank {after[0]} / {after[1]}")
        print()

    if args.dry_run:
        print("(--dry-run: no rows written)")
        conn.close()
        return

    conn.executemany("""
        INSERT INTO elo_history
            (board, model_id, vendor, checked_date, rank, score, ci, votes,
             change_type, source_last_updated)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, to_insert)
    conn.commit()
    conn.close()

    print(f"Wrote {len(to_insert)} row(s) to {DB_PATH}")


if __name__ == "__main__":
    main()