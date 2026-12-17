"""Export public article links and chart highlights for the two apprank.day sites."""

import argparse
import json
from datetime import date

import extra_charts
from publish import REPO, ROOT, atomic_write, commit_paths, read_csv, validate


def build_index():
    editions = []
    for path in sorted((ROOT / "reports").glob("????-??-??.md"), reverse=True):
        day = date.fromisoformat(path.stem)
        rows = read_csv(ROOT / "data" / f"{day}.csv")
        validate(rows, day)
        app = rows[0]
        item = {"date": str(day), "app": app["app_name"],
                "downloads": int(app["estimated_avg_daily_downloads"]), "markets": int(app["observed_markets"]),
                "links": {"github": f"{REPO}/blob/main/reports/{day}.md"}}
        for kind, chart in extra_charts.load(ROOT, day).items():
            if kind not in extra_charts.KINDS:
                continue
            extra_charts.check(kind, chart, day)
            item["developer"] = chart["top10"][0]["name"]
        telegraph = ROOT / "articles" / f"{day}.json"
        if telegraph.exists():
            item["links"]["telegraph"] = json.loads(telegraph.read_text(encoding="utf-8"))["url"]
        delivery = ROOT / "distribution" / f"{day}.json"
        if delivery.exists():
            record = json.loads(delivery.read_text(encoding="utf-8"))
            if record["date"] != str(day):
                raise ValueError(f"Publication date differs from the report for {day}")
            for name in ("paper", "newsblur", "nostr"):
                if name in record:
                    item["links"][name] = record[name]["url"]
        editions.append(item)
    if not editions:
        raise ValueError("No public editions")
    return {"version": 1, "editions": editions}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--push", action="store_true")
    options = parser.parse_args()
    path = ROOT / "site-index.json"
    index = build_index()
    atomic_write(path, (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode())
    if options.push:
        commit_paths([path.name], "Update published article links for apprank.day")
    print(f"Website article index: {len(index['editions'])} editions, latest {index['editions'][0]['date']}")
