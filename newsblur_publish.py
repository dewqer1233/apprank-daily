"""Share our own RSS story to the brand's public NewsBlur blog."""

import json
import os
from http.cookiejar import CookieJar
from urllib import parse, request

from lxml import html

HOST = "https://www.newsblur.com"
BLOG = "https://apprankday.newsblur.com"
USER = 769103
FEED = 10379583
UA = "apprank.day daily publisher (https://www.apprank.day/)"


class FeedPending(Exception):
    """The reader has not yet ingested the source article."""


def api(path, fields=None, session=None):
    data = parse.urlencode(fields).encode() if fields is not None else None
    req = request.Request(HOST + path, data=data, headers={"User-Agent": UA, "Accept": "application/json"})
    with (session or request.build_opener()).open(req, timeout=25) as response:
        return json.load(response)


def public_page(url):
    if parse.urlsplit(url).netloc != "apprankday.newsblur.com":
        raise ValueError("Unexpected NewsBlur publication address")
    with request.urlopen(request.Request(url, headers={"User-Agent": UA}), timeout=25) as response:
        page = html.fromstring(response.read(), base_url=url)
    page.make_links_absolute()
    return page


def verify_story(url, source, day):
    page = public_page(url)
    if not any(str(day) in a.text_content() for a in page.xpath("//a[@href=$u]", u=source)):
        raise ValueError("NewsBlur page is missing its dated source article")


def publish_newsblur(day, rows, prior):
    source = f"https://paper.wf/apprankday/app-store-{day}"
    if prior:
        verify_story(prior["url"], source, day)
        return prior

    app = rows[0]
    note = (f"For {app['window_start']} to {app['window_end']}, {app['app_name']} averaged an estimated "
            f"{int(app['estimated_avg_daily_downloads']):,} daily downloads across {app['observed_markets']} "
            "markets. The brief also covers the leading developers and search terms.")
    session = request.build_opener(request.HTTPCookieProcessor(CookieJar()))
    account = api("/api/login", {"username": "apprankday", "password": os.environ["NEWSBLUR_PASSWORD"]}, session)
    if not account.get("authenticated") or account.get("user_id") != USER:
        raise ValueError("NewsBlur publisher login failed")
    stories = api(f"/reader/feed/{FEED}?order=newest&limit=100", session=session)["stories"]
    story = next((s for s in stories if s["story_permalink"] == source and str(day) in s["story_title"]), None)
    if not story:
        raise FeedPending(f"Awaiting NewsBlur RSS ingestion for {day}")
    shared = api(f"/social/stories/{USER}/apprankday")["stories"]
    existing = next((s for s in shared if s["story_hash"] == story["story_hash"] and s["user_id"] == USER), None)
    if not existing or existing.get("comments") != note:
        result = api("/social/share_story", {"feed_id": FEED, "story_id": story["id"], "comments": note}, session)
        if result.get("code") != 1:
            raise ValueError("NewsBlur did not accept the share")
    # NewsBlur chooses the permalink slug. Use the link actually exposed to readers.
    page = public_page(BLOG + "/")
    suffix = "/" + story["story_hash"]
    href = next((a.get("href") for a in page.xpath("//a[@href]") if a.get("href").startswith(BLOG + "/story/")
                 and a.get("href").rstrip("/").endswith(suffix)), None)
    if not href:
        raise FeedPending(f"Awaiting NewsBlur's public share link for {day}")
    verify_story(href, source, day)
    return {"url": href, "story_hash": story["story_hash"]}
