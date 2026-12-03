"""Publish downloaded quotes without rebasing a changing data.json.

The workflow may run for hours while other GitHub commits update the same
published data file. Re-fetch the latest main branch, then merge the newly
downloaded quote results by stock/exchange and push one commit.
"""
import csv
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_PATH = ROOT / "docs" / "data.json"
WATCHLIST_PATH = ROOT / "stocks.csv"


def git(*args, check=True):
    result = subprocess.run(
        ["git", *args], cwd=ROOT, text=True, capture_output=True
    )
    if check and result.returncode:
        raise RuntimeError(
            f"git {' '.join(args)} failed: {result.stdout} {result.stderr}"
        )
    return result


def read_csv(path):
    with path.open(newline="", encoding="utf-8-sig") as source:
        return list(csv.DictReader(source))


def key(item):
    return (item.get("symbol", "").upper(), item.get("exchange", "").upper())


def main():
    generated = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    if not isinstance(generated.get("stocks"), list):
        raise ValueError("Generated data.json has no stocks array")
    generated_by_key = {key(row): row for row in generated["stocks"]}
    downloaded_watchlist = read_csv(WATCHLIST_PATH)

    # The manual Add-stock action is the only workflow path that should
    # add new tickers. A scheduled run must not revive deleted stocks.
    added_symbol = os.environ.get("STOCK_SYMBOL", "").strip().upper()
    added_exchange = os.environ.get("STOCK_EXCHANGE", "").strip().upper()
    added_row = next(
        (r for r in downloaded_watchlist if key(r) == (added_symbol, added_exchange)),
        None,
    ) if added_symbol else None

    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")

    for attempt in range(1, 6):
        git("fetch", "origin", "main")
        # The new downloaded data is already held in memory. Start from the
        # most recent remote tree, preserving simultaneous dashboard edits.
        git("reset", "--hard", "origin/main")

        rows = read_csv(WATCHLIST_PATH)
        if added_row and not any(key(r) == key(added_row) for r in rows):
            rows.append(added_row)
            with WATCHLIST_PATH.open("w", newline="", encoding="utf-8") as target:
                writer = csv.DictWriter(
                    target, fieldnames=["symbol", "isin", "exchange", "name"]
                )
                writer.writeheader()
                writer.writerows(rows)

        latest = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        existing = {key(row): row for row in latest.get("stocks", [])}
        merged = []
        for stock in rows:
            stock_key = key(stock)
            fresh = generated_by_key.get(stock_key)
            older = existing.get(stock_key)
            if fresh and fresh.get("status") == "ok" and fresh.get("price") is not None:
                # Do not revert a quote that is more recent than our download.
                if older and str(older.get("price_date") or "") > str(fresh.get("price_date") or ""):
                    result = older
                else:
                    result = fresh
            elif older and older.get("price") is not None:
                result = dict(older)
                # Keep a usable last known close instead of replacing with null.
                if fresh and fresh.get("status") != "ok":
                    result["status"] = "stale"
                    result["error"] = fresh.get("error") or "Latest quote unavailable"
            elif fresh:
                result = fresh
            elif older:
                result = older
            else:
                result = {
                    **stock, "provider_symbol": None, "price": None,
                    "currency": None, "price_date": None,
                    "lows": {"1m": None, "3m": None, "6m": None, "1y": None},
                    "growth": {"consistent": None, "cagr_5y": None,
                               "up_years": None, "tested_years": 0},
                    "status": "pending", "error": "Awaiting price download",
                }
            merged.append({**result, **stock})

        latest["stocks"] = merged
        latest["total"] = len(merged)
        latest["success"] = sum(r.get("status") == "ok" for r in merged)
        latest["updated_at"] = generated.get("updated_at")
        DATA_PATH.write_text(json.dumps(latest, indent=1) + "\n", encoding="utf-8")

        git("add", "docs/data.json", "stocks.csv")
        if git("diff", "--cached", "--quiet", check=False).returncode == 0:
            print(f"No changes to publish ({len(merged)} stocks).", flush=True)
            return

        git("commit", "-m", "Refresh stock screener data")
        pushed = git("push", "origin", "HEAD:main", check=False)
        if pushed.returncode == 0:
            print(f"Published {len(merged)} rows, "
                  f"{latest['success']} updated prices on attempt {attempt}.",
                  flush=True)
            return
        print(f"Push attempt {attempt} failed: {pushed.stderr}", flush=True)
        time.sleep(2 * attempt)

    raise RuntimeError("Unable to publish after 5 attempts; main moved repeatedly")


if __name__ == "__main__":
    main()
