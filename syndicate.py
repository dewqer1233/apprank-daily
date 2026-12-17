"""Syndicate a verified edition to its publication channels and record read-backs."""

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from urllib import error, request

import extra_charts
from newsblur_publish import FeedPending, publish_newsblur
from publish import ROOT, REPO, METHOD, TZ, atomic_write, chart_url, commit_paths, md, read_csv, validate

PAPER = "https://paper.wf"
ALIAS = "apprankday"


def english_edition(day, rows, charts):
    app = rows[0]
    runner = rows[1]
    start, end = app["window_start"], app["window_end"]
    count = lambda r: int(r["estimated_avg_daily_downloads"])
    by_markets = max(rows, key=lambda r: int(r["observed_markets"]))
    lead = (f"{md(app['app_name'])} led the worldwide free app ranking with an estimated "
            f"{count(app):,} downloads a day over {start} to {end}. It appeared in "
            f"{app['observed_markets']} markets. Second-place {md(runner['app_name'])} averaged "
            f"{count(runner):,}, a gap of {count(app) - count(runner):,} per day.")
    sections = [lead, (f"Market coverage tells a different part of the story. "
                f"{md(by_markets['app_name'])} appeared in {by_markets['observed_markets']} markets "
                f"and ranked #{by_markets['rank']} by estimated downloads."), "## Five apps to watch"]
    sections.append("\n".join(
        f"{r['rank']}. {md(r['app_name'])} — {count(r):,} estimated downloads/day · "
        f"{r['observed_markets']} {'market' if int(r['observed_markets']) == 1 else 'markets'}" for r in rows[:5]))
    dev = charts["developers"]["top10"][:3]
    words = charts.get("keywords", {}).get("top10", [])[:3]  # Preserve already-published archives.
    sections.extend(["## Developers and search terms" if words else "## Developers",
        "The three leading developers by estimated downloads over seven days were "
        + ", ".join(f"{md(r['name'])} ({r['estimated_period_downloads_display']})" for r in dev) + ".",
        *(["The leading search terms by estimated potential reach were "
        + ", ".join(f"{md(r['name'])} ({r['observed_markets']} observed markets)" for r in words) + ". "
        "Reach combines market population and local popularity. Search counts are a separate measure."] if words else []),
        "AppRank estimates daily downloads in each market using the days with observations, then adds "
        "those market averages. These figures are independent estimates based on App Store chart observations.",
        f"[Dated source chart]({chart_url(day)}) · [Methodology]({METHOD}) · "
        f"[Full rankings and data]({REPO}/blob/main/reports/{day}.md)"])
    return "\n\n".join(sections)


def paper_request(path, fields=None, token=None):
    headers = {"User-Agent": "apprank.day daily publisher", "Accept": "application/json"}
    body = None
    if fields is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(fields, ensure_ascii=False).encode()
    if token:
        headers["Authorization"] = "Token " + token
    with request.urlopen(request.Request(PAPER + "/api/" + path, data=body, headers=headers), timeout=30) as res:
        result = json.load(res)
    if result.get("code") not in (200, 201):
        raise RuntimeError(f"WriteFreely returned {result.get('code')}")
    return result["data"]


def publish_paper(day, rows, charts):
    slug = "app-store-" + str(day)
    path = f"collections/{ALIAS}/posts"
    title = f"{day} | Worldwide App Store rankings and market coverage"
    body = english_edition(day, rows, charts)
    try:
        post = paper_request(path + "/" + slug)
    except error.HTTPError as exc:
        if exc.code != 404:
            raise
        post = None
    if post is None or post["title"] != title or post["body"].strip() != body.strip():
        fields = {"slug": slug, "title": title, "body": body, "lang": "en"}
        target = path if post is None else "posts/" + post["id"]
        paper_request(target, fields, os.environ["PAPER_TOKEN"])
        post = paper_request(path + "/" + slug)
    if post["title"] != title or post["slug"] != slug or post["body"].strip() != body.strip():
        raise ValueError("Public WriteFreely post differed from the archived edition")
    return {"url": f"{PAPER}/{ALIAS}/{slug}", "id": post["id"]}


def archive(day):
    rows = read_csv(ROOT / "data" / f"{day}.csv")
    validate(rows, day)
    charts = extra_charts.load(ROOT, day)
    for kind in extra_charts.KINDS:
        extra_charts.check(kind, charts[kind], day)
    return rows, charts


def deliver(day, channels, push):
    from nostr_publish import publish_nostr
    rows, charts = archive(day)
    path = ROOT / "distribution" / f"{day}.json"
    receipt = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"date": str(day)}
    failures = []
    for channel in channels:
        try:
            if channel == "paper":
                result = publish_paper(day, rows, charts)
            elif channel == "newsblur":
                result = publish_newsblur(day, rows, receipt.get("newsblur"))
            else:
                result = publish_nostr(day, rows, charts, receipt.get("nostr"), english_edition(day, rows, charts))
            receipt[channel] = result
            atomic_write(path, (json.dumps(receipt, ensure_ascii=False, indent=2) + "\n").encode())
            if push:
                commit_paths([path.relative_to(ROOT).as_posix()], f"Record {channel} publication for {day}")
            print(f"{channel} verified: {result['url']}", flush=True)
        except FeedPending as exc:
            print(str(exc), flush=True)
            if (datetime.now(TZ).date() - day).days >= 1:
                failures.append(str(exc))
        except Exception as exc:
            failures.append(f"{channel}: {type(exc).__name__}: {exc}")
    return failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--only", choices=["paper", "nostr", "newsblur"])
    parser.add_argument("--pending", action="store_true", help="Retry only missing deliveries for existing editions")
    args = parser.parse_args()
    today = datetime.now(TZ).date()
    end = date.fromisoformat(args.date) if args.date else today
    if end > today:
        raise ValueError("Future edition")
    channels = [args.only] if args.only else ["paper", "nostr", "newsblur"]
    failures = []
    dates = [end] if args.date else [end - timedelta(days=i) for i in range(6, -1, -1)]
    for day in dates:
        if day < date(2026, 12, 7):
            continue
        path = ROOT / "distribution" / f"{day}.json"
        if args.pending and not (ROOT / "data" / f"{day}.csv").exists():
            continue
        active = channels
        if (day < end or args.pending) and path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            active = [c for c in channels if c not in saved]
        if active:
            try:
                failures.extend(deliver(day, active, args.push))
            except (OSError, ValueError, KeyError) as exc:
                failures.append(f"{day}: {exc}")
    if failures:
        sys.exit(" | ".join(failures))


if __name__ == "__main__":
    main()
