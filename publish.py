"""Publish the dated apprank.day chart. All public files live in this repository."""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib import error, parse, request

from lxml import html
import extra_charts


ROOT = Path(__file__).resolve().parent
SITE = "https://www.xusass.cn"
REPO = "https://github.com/dewqer1233/apprank-daily"
METHOD = SITE + "/zh-CN/methodology.html"
TZ = timezone(timedelta(hours=8))
FIELDS = (
    "report_date", "window_start", "window_end", "rank", "app_store_id",
    "app_name", "developer", "category_zh", "observed_markets", "observed_days",
    "estimated_avg_daily_downloads", "source_url", "app_url",
)


def chart_url(day):
    return f"{SITE}/zh-CN/rankings/global/free/36/{day}/page/1.html"


def fetch(url, body=None):
    data = None if body is None else parse.urlencode(body).encode()
    req = request.Request(url, data=data, headers={"User-Agent": "apprank.day daily rankings/1.0"})
    with request.urlopen(req, timeout=45) as response:
        payload = response.read(4_000_001)
        if len(payload) > 4_000_000:
            raise ValueError("Unexpectedly large response")
        return payload


def validate(rows, day):
    if len(rows) != 50 or [int(r["rank"]) for r in rows] != list(range(1, 51)):
        raise ValueError("Expected 50 consecutive positions")
    if len({r["app_store_id"] for r in rows}) != 50:
        raise ValueError("Duplicate app identifiers")
    previous = None
    for r in rows:
        value = int(r["estimated_avg_daily_downloads"])
        if value <= 0 or (previous is not None and value > previous):
            raise ValueError("Invalid download order")
        previous = value
        if (r["report_date"] != str(day) or r["window_start"] != str(day - timedelta(days=7))
                or r["window_end"] != str(day - timedelta(days=1)) or r["source_url"] != chart_url(day)
                or not re.fullmatch(r"[0-9]+", r["app_store_id"])
                or r["app_url"] != f"{SITE}/zh-CN/apps/{r['app_store_id']}.html"
                or not r["app_name"].strip() or not 1 <= int(r["observed_days"]) <= 7
                or not 1 <= int(r["observed_markets"]) <= 250):
            raise ValueError("Invalid date, app identification or coverage")


def parse_chart(raw, day):
    doc = html.fromstring(raw.decode("utf-8-sig"))
    canonical = doc.xpath("string(//link[@rel='canonical']/@href)")
    start, end = day - timedelta(days=7), day - timedelta(days=1)
    dates = doc.xpath("//time/@datetime")
    if canonical != chart_url(day) or not {str(start), str(end), str(day)}.issubset(dates):
        raise ValueError("Source date, window or canonical URL did not match")
    rows = []
    for row in doc.xpath("//tr[td[@class='position'] and td[@class='downloads-column']]"):
        def value(expr):
            return row.xpath(f"string({expr})").strip()
        rel = value(".//a[@class='app-name']/@href")
        app = re.fullmatch(r"/zh-CN/apps/([0-9]+)\.html", rel)
        days = re.fullmatch(r"(\d+)\s*/\s*7\s*天", value(".//small[@class='subline']"))
        if not app or not days:
            raise ValueError("Unknown app link or coverage format")
        values = (
            str(day), str(start), str(end), value("td[@class='position']"), app[1],
            value(".//a[@class='app-name']"), value(".//div[@class='app-meta']/small"),
            value(".//a[@class='category']"), value("td[@class='coverage-column']"), days[1],
            value(".//*[@data-estimated-downloads]/@data-estimated-downloads"), chart_url(day), SITE + rel,
        )
        rows.append(dict(zip(FIELDS, values)))
    validate(rows, day)
    return rows


def atomic_write(path, data):
    if path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            Path(tmp.name).unlink()
            raise
    os.replace(tmp.name, path)


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError("Unexpected CSV schema")
        return list(reader)


def edition(day):
    csv_path = ROOT / "data" / f"{day}.csv"
    if csv_path.exists():
        rows = read_csv(csv_path)
        validate(rows, day)
    else:
        rows = parse_chart(fetch(chart_url(day)), day)
        out = io.StringIO(newline="")
        writer = csv.DictWriter(out, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        atomic_write(csv_path, out.getvalue().encode("utf-8-sig"))
    return rows


def title(day):
    return f"{day} 全球免费 App 榜前 50 名 · apprank.day"


def prose(rows, day):
    first, second = rows[:2]
    amount = lambda row: int(row["estimated_avg_daily_downloads"])
    lead = (f"{first['app_name']} 在本期排第 1，覆盖 {first['observed_markets']} 个市场，"
            f"估算日均下载 {amount(first):,} 次。第 2 名 {second['app_name']} 为 "
            f"{amount(second):,} 次，两者相差 {amount(first) - amount(second):,} 次。")
    broad = max(rows, key=lambda row: int(row["observed_markets"]))
    scope = (f"本期前 50 名中，覆盖范围最广的应用之一是 {broad['app_name']}，"
             f"在 {broad['observed_markets']} 个市场有记录，按估算日均下载量排第 {broad['rank']}。")
    prev = ROOT / "data" / f"{day - timedelta(days=1)}.csv"
    if prev.exists():
        old = read_csv(prev)
        validate(old, day - timedelta(days=1))
        ranks = {r["app_store_id"]: int(r["rank"]) for r in old}
        movers = [(ranks[r["app_store_id"]] - int(r["rank"]), r) for r in rows if r["app_store_id"] in ranks]
        if movers:
            places, app = max(movers, key=lambda pair: pair[0])
            if places > 0:
                scope += (f" 对比昨天仍在前 50 名的应用，{app['app_name']} 上升 {places} 位，"
                          f"由第 {ranks[app['app_store_id']]} 升至第 {app['rank']}。")
    return lead, scope


def md(value):
    return re.sub(r"([\\`*_\[\]<>|!])", r"\\\1", " ".join(str(value).split()))


def report(rows, day):
    extra = extra_charts.load(ROOT, day)
    parts = [
        "# " + title(day), "", f"统计期为 {rows[0]['window_start']} 至 {rows[0]['window_end']}。",
        "", *[para + "\n" for para in prose(rows, day)],
        "每个市场按有观测的天数计算日均下载估值，再对各市场求和。数值为 apprank.day 的独立估算。",
        f"[日期榜单]({chart_url(day)}) · [估算方法]({METHOD}) · [下载完整 CSV](../data/{day}.csv)", "",
        "| 排名 | 应用 | 开发者 | 覆盖市场 | 有记录天数 | 预计日均下载 |",
        "| ---: | --- | --- | ---: | ---: | ---: |",
    ]
    for r in rows:
        parts.append(f"| {r['rank']} | [{md(r['app_name'])}]({r['app_url']}) | {md(r['developer'])} | "
                     f"{r['observed_markets']} | {r['observed_days']}/7 | {int(r['estimated_avg_daily_downloads']):,} |")
    if "developers" in extra:
        chart = extra["developers"]
        parts.extend(["", "## 全球开发者榜前十", "", "按所选七天的下载量估算排序，保留源站显示精度。",
                      f"[开发者日期榜单]({chart['source']})", "",
                      "| 排名 | 开发者 | 已发现应用 | 覆盖市场 | 七天下载量估算 |", "| ---: | --- | ---: | ---: | ---: |"])
        for r in chart["top10"]:
            parts.append(f"| {r['rank']} | [{md(r['name'])}]({r['url']}) | {r['apps']} | {r['observed_markets']} | {r['estimated_period_downloads_display']} |")
    if "keywords" in extra:
        chart = extra["keywords"]
        parts.extend(["", "## 全球搜索词榜前十", "", "潜在覆盖分综合各市场的人口和词的流行度。实际搜索次数需要单独观测。",
                      f"[关键词日期榜单]({chart['source']})", "",
                      "| 排名 | 关键词 | 潜在覆盖分 | 已观测市场 | 搜索结果首位应用 |", "| ---: | --- | ---: | ---: | --- |"])
        for r in chart["top10"]:
            parts.append(f"| {r['rank']} | [{md(r['name'])}]({r['url']}) | {r['potential_reach_score_display']} | {r['observed_markets']} | {md(r['leading_app'])} |")
    article = ROOT / "articles" / f"{day}.json"
    if article.exists():
        parts.extend(["", f"[阅读本期 Telegraph 图文日报]({json.loads(article.read_text(encoding='utf-8'))['url']})"])
    return "\n".join(parts) + "\n"


def readme(day, rows):
    lines = [
        "# apprank.day · 全球免费 App 榜", "",
        "Daily snapshots of the top 50 worldwide free App Store apps, ranked by estimated average daily "
        "downloads over the preceding seven days. Each dated CSV preserves the public chart as observed.", "",
        "The daily report also covers the top 10 developers by estimated downloads over seven days and "
        "the top 10 global search terms by potential reach. [Developer and keyword snapshots](supplements/)", "",
        "[English market brief](https://paper.wf/apprankday/) · [Subscribe via RSS](https://paper.wf/apprankday/feed/) · "
        "[NewsBlur](https://apprankday.newsblur.com/) · [Dated publication links, including Nostr](distribution/)", "",
        f"### [{day} 日报](reports/{day}.md)", "",
        f"统计期为 {rows[0]['window_start']} 至 {rows[0]['window_end']}。", "",
        "| 排名 | 应用 | 预计日均下载 | 覆盖市场 |", "| ---: | --- | ---: | ---: |",
    ]
    for r in rows[:5]:
        lines.append(f"| {r['rank']} | {md(r['app_name'])} | {int(r['estimated_avg_daily_downloads']):,} | {r['observed_markets']} |")
    article = ROOT / "articles" / f"{day}.json"
    article_link = ""
    if article.exists():
        article_link = " · [本期 Telegraph 日报](" + json.loads(article.read_text(encoding="utf-8"))["url"] + ")"
    lines.extend([
        "", f"[本期 CSV](data/{day}.csv){article_link} · [历期日报](reports/) · [历期 CSV](data/)", "",
        "### 如何使用", "",
        "每行记录日期、统计期、榜单位置、App Store ID、应用名、开发者、分类、有记录的市场数和天数、"
        "预计日均下载量，以及原榜与详情链接。以日期和 App Store ID 识别一条记录。", "",
        "apprank.day averages estimated downloads across observed days for each market, then sums "
        "the market averages. Missing data can affect both coverage and rank. Figures are independent "
        "estimates. Apple does not supply these download counts.", "",
        f"[apprank.day](https://www.apprank.day/) · [数据来源]({chart_url(day)}) · [估算方法]({METHOD})", "",
    ])
    return "\n".join(lines)


def capture(day, collect_supplements=True):
    rows = edition(day)
    if collect_supplements:
        extra_charts.capture(ROOT, day, fetch, atomic_write)
    atomic_write(ROOT / "reports" / f"{day}.md", report(rows, day).encode())
    latest = max((ROOT / "data").glob("????-??-??.csv")).stem
    latest_rows = rows if latest == str(day) else read_csv(ROOT / "data" / f"{latest}.csv")
    atomic_write(ROOT / "README.md", readme(latest, latest_rows).encode())
    return rows


def telegraph(method, fields):
    response = json.loads(fetch("https://api.telegra.ph/" + method, fields))
    if not response.get("ok"):
        raise RuntimeError(f"Telegraph {method} returned {str(response.get('error','unknown error'))[:120]}")
    return response["result"]


def find_article(token, day):
    offset = 0
    while True:
        result = telegraph("getPageList", {"access_token": token, "offset": offset, "limit": 200})
        pages = result["pages"]
        for page in pages:
            if page["title"] == title(day):
                return page
        offset += len(pages)
        if offset >= result["total_count"]:
            return None
        if not pages:
            raise ValueError("Telegraph returned an incomplete article list")


def node(tag, *children, **attrs):
    result = {"tag": tag, "children": list(children)}
    if attrs:
        result["attrs"] = attrs
    return result


def article_content(day, rows):
    first = rows[0]
    entries = [
        node("li", f"{r['app_name']} · 估算日均 {int(r['estimated_avg_daily_downloads']):,} 次"
                   f" · 覆盖 {r['observed_markets']} 个市场") for r in rows[:10]
    ]
    content = [
        node("p", f"统计期为 {first['window_start']} 至 {first['window_end']}。本期观察全球免费 App 榜前 50 名，以下列出前十。"),
        *[node("p", paragraph) for paragraph in prose(rows, day)],
        node("h3", "全球前十"), node("ol", *entries), node("h3", "如何读这个榜单"),
        node("p", "apprank.day 根据 App Store 榜单观测独立估算下载量。先按各市场有记录的天数计算日均值，"
                  "再将各市场估值相加。覆盖范围因应用而异。"),
        node("p", node("a", "全球前 50 名与开发者明细", href=f"{REPO}/blob/main/reports/{day}.md"), " · ",
             node("a", "原始日期榜单", href=chart_url(day)), " · ", node("a", "估算方法", href=METHOD)),
    ]
    extra = extra_charts.load(ROOT, day)
    if "developers" in extra:
        chart = extra["developers"]
        content.extend([node("h3", "七天下载量估算居前的开发者"), node("ol", *[
            node("li", f"{r['name']} · 七天估算 {r['estimated_period_downloads_display']} 次 · 覆盖 {r['observed_markets']} 个市场")
            for r in chart["top10"][:3]]), node("p", node("a", "开发者日期榜单", href=chart["source"]))])
    if "keywords" in extra:
        chart = extra["keywords"]
        content.extend([node("h3", "潜在覆盖分居前的搜索词"), node("ol", *[
            node("li", f"{r['name']} · 在 {r['observed_markets']} 个市场有记录 · 搜索结果首位为 {r['leading_app'] or '暂无记录'}")
            for r in chart["top10"][:3]]), node("p", "按市场人口与流行度计算潜在覆盖分。",
            node("a", "关键词日期榜单", href=chart["source"]))])
    return content


class IncompleteArticle(ValueError):
    pass


def article_payload(day, rows):
    content = json.dumps(article_content(day, rows), ensure_ascii=False)
    return content, hashlib.sha256(content.encode("utf-8")).hexdigest()


def archived_complete(day):
    receipt = ROOT / "articles" / f"{day}.json"
    if not receipt.is_file() or set(extra_charts.load(ROOT, day)) != set(extra_charts.KINDS):
        return False
    rows = read_csv(ROOT / "data" / f"{day}.csv")
    _, expected = article_payload(day, rows)
    return json.loads(receipt.read_text(encoding="utf-8")).get("content_sha256") == expected


def publish_article(day, rows):
    receipt = ROOT / "articles" / f"{day}.json"
    content, fingerprint = article_payload(day, rows)
    page = None
    if receipt.exists():
        record = json.loads(receipt.read_text(encoding="utf-8"))
        if record.get("content_sha256") == fingerprint:
            try:
                verify_article(day, record, extra_charts.load(ROOT, day))
                return record["url"]
            except IncompleteArticle:
                pass
        else:
            verify_article(day, record)
        page = record
    token = os.environ.get("TELEGRAPH_TOKEN")
    if not token:
        raise RuntimeError("Telegraph publishing credential unavailable")
    if page is None:
        page = find_article(token, day)
    fields = {"access_token": token, "title": title(day), "author_name": "apprank.day",
              "author_url": "https://www.apprank.day/", "content": content}
    if page is None:
        page = telegraph("createPage", fields)
    else:
        page = telegraph("editPage", dict(fields, path=page["path"]))
    record = {"date": str(day), "url": page["url"], "path": page["path"], "content_sha256": fingerprint}
    verify_article(day, record, extra_charts.load(ROOT, day))
    atomic_write(receipt, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode())
    return record["url"]


def verify_article(day, record, supplements=None):
    path = record["path"]
    if (record["date"] != str(day) or not re.fullmatch(r"[\w%.-]+", path)
            or record["url"] != "https://telegra.ph/" + path):
        raise ValueError("Invalid article receipt")
    page = telegraph("getPage", {"path": path, "return_content": "true"})
    content = json.dumps(page["content"], ensure_ascii=False)
    if page["title"] != title(day) or page.get("author_name") != "apprank.day" or chart_url(day) not in content:
        raise ValueError("Public article does not match the edition")
    if supplements and any(chart["source"] not in content for chart in supplements.values()):
        raise IncompleteArticle("Public article is missing a published chart")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def commit_paths(paths, message):
    git("add", "--", *paths)
    changed = git("diff", "--cached", "--name-only", "--", *paths).strip()
    if changed:
        git("commit", "-m", message, "--", *paths)
        git("push", "origin", "HEAD:main")


def publish_day(day, push):
    rows = capture(day)
    supplement = extra_charts.load(ROOT, day)
    if push:
        paths = [f"data/{day}.csv", f"reports/{day}.md", "README.md"]
        if supplement:
            paths.append(f"supplements/{day}.json")
        commit_paths(paths, f"Publish worldwide rankings for {day}")
    url = publish_article(day, rows)
    # The archive can be published even when the article platform is unavailable.
    capture(day, collect_supplements=False)
    if push:
        commit_paths([f"articles/{day}.json", f"reports/{day}.md", "README.md"], f"Link published article for {day}")
    if set(supplement) != set(extra_charts.KINDS):
        raise RuntimeError("Primary chart published; supplementary ranking pending")
    print(f"Published and verified {day}: 50 apps, 10 developers, 10 keywords, {url}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["capture", "publish", "verify", "daily"])
    parser.add_argument("--date", default="")
    parser.add_argument("--push", action="store_true", help="Commit only the public files produced by this command.")
    parser.add_argument("--check-source", action="store_true", help="Also fetch and validate the live dated chart on verification.")
    args = parser.parse_args()
    today = datetime.now(TZ).date()
    day = date.fromisoformat(args.date) if args.date else today
    if day > today:
        raise ValueError("Future edition")
    if args.action == "daily":
        # Catch up recent missing editions after a delayed runner or a temporary outage.
        failures = []
        for offset in range(6, -1, -1):
            candidate = day - timedelta(days=offset)
            if candidate < date(2026, 12, 7):
                continue
            try:
                if candidate < day and archived_complete(candidate):
                    continue
                publish_day(candidate, args.push)
            except (ValueError, OSError, RuntimeError, KeyError, subprocess.CalledProcessError) as exc:
                failures.append(f"{candidate}: {exc}")
        if failures:
            raise RuntimeError(" | ".join(failures))
        return
    if args.action == "publish":
        publish_day(day, args.push)
        return
    if args.action == "verify":
        validate(read_csv(ROOT / "data" / f"{day}.csv"), day)
        record = json.loads((ROOT / "articles" / f"{day}.json").read_text(encoding="utf-8"))
        supplements = extra_charts.load(ROOT, day)
        for kind in extra_charts.KINDS:
            extra_charts.check(kind, supplements[kind], day)
        verify_article(day, record, supplements)
        if args.check_source:
            live = parse_chart(fetch(chart_url(day)), day)
            print(f"Live dated source returned {len(live)} ranked apps")
        print(f"Verified {day}: 50 apps, {record['url']}")
        return
    rows = capture(day)
    if args.push:
        commit_paths([f"data/{day}.csv", f"reports/{day}.md", "README.md"], f"Publish worldwide top 50 for {day}")
    print(f"{day}: 50 validated apps")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, KeyError, subprocess.CalledProcessError, error.URLError) as exc:
        sys.exit(f"Publication failed: {exc}")
