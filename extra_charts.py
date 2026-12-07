"""Dated public developer and keyword Top 10 snapshots."""

import json
import re
import sys

from lxml import html


SITE = "https://www.xusass.cn"
KINDS = ("developers", "keywords")


def source(kind, day):
    if kind == "developers":
        return f"{SITE}/zh-CN/developers/global/all/all/downloads/7/{day}/page/1.html"
    return f"{SITE}/zh-CN/keywords/global/_/{day}/all/page/1.html"


def load(root, day):
    path = root / "supplements" / f"{day}.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def check(kind, snapshot, day):
    if snapshot["source"] != source(kind, day) or snapshot["date"] != str(day):
        raise ValueError(f"Wrong {kind} source or date")
    rows = snapshot["top10"]
    if [x["rank"] for x in rows] != list(range(1, 11)) or len({x["url"] for x in rows}) != 10:
        raise ValueError(f"Incomplete {kind} ranking")
    prefix = "/zh-CN/developer/app-store/" if kind == "developers" else "/zh-CN/keywords/"
    for r in rows:
        if not r["name"] or not r["url"].startswith(SITE + prefix) or not 1 <= r["observed_markets"] <= 250:
            raise ValueError(f"Invalid {kind} record")
        if kind == "developers":
            if r["apps"] < 1 or not re.fullmatch(r"[\d,.]+\s*[KMB万亿]?", r["estimated_period_downloads_display"]):
                raise ValueError("Invalid developer estimate or app count")
        elif not re.fullmatch(r"[\d,.]+\s*[KMB万亿]?", r["potential_reach_score_display"]):
            raise ValueError("Invalid keyword score")


def parse_chart(kind, raw, day):
    doc = html.fromstring(raw.decode("utf-8-sig"))
    url = source(kind, day)
    if doc.xpath("string(//link[@rel='canonical']/@href)") != url or str(day) not in doc.xpath("//time/@datetime"):
        raise ValueError(f"Wrong {kind} edition")
    rows = []
    if kind == "developers":
        for row in doc.xpath("//tbody/tr[td[@class='position']]")[:10]:
            link = row.xpath(".//a[@class='developer-name']")[0]
            rows.append({"rank": int(row.xpath("string(td[1])")), "name": link.text_content().strip(),
                         "url": SITE + link.get("href"), "apps": int(row.xpath("string(td[3]/text()[1])").strip().replace(",", "")),
                         "observed_markets": int(row.xpath("string(td[4])")),
                         "estimated_period_downloads_display": row.xpath("string(td[5]/b)").strip()})
    else:
        for rank, card in enumerate(doc.xpath("//article[@class='keyword-card']")[:10], 1):
            link = card.xpath("header/h3/a")[0]
            markets = card.xpath("string(header/span[contains(., '已观测市场')]/b)").strip()
            rows.append({"rank": rank, "name": link.text_content().strip(), "url": SITE + link.get("href"),
                         "observed_markets": int(markets),
                         "potential_reach_score_display": card.xpath("string(header/span[@class='kw-score']/b)").strip(),
                         "leading_app": card.xpath("string(ol/li[1]/a/@title)").strip()})
    out = {"source": url, "date": str(day), "top10": rows}
    check(kind, out, day)
    return out


def capture(root, day, fetch, write):
    data = load(root, day)
    for kind in KINDS:
        if kind in data:
            check(kind, data[kind], day)
            continue
        try:
            data[kind] = parse_chart(kind, fetch(source(kind, day)), day)
        except (OSError, ValueError, IndexError, KeyError) as exc:
            print(f"Pending {kind} for {day}: {exc}", file=sys.stderr)
    if data:
        payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()
        write(root / "supplements" / f"{day}.json", payload)
    return data
