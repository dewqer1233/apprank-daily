"""Check public deliveries; optionally request a missing edition from GitHub Actions."""

import argparse
import base64
import csv
import io
import json
import os
import subprocess
import sys
from datetime import date, datetime
from urllib import error, request

import extra_charts
from newsblur_publish import verify_story
from publish import FIELDS, TZ, IncompleteArticle, chart_url, fetch, validate, verify_article
from syndicate import english_edition, paper_request


OWNER = "dewqer1233"
API = "https://api.github.com/repos/" + OWNER + "/apprank-daily"


def github(path, payload=None, token=None):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "apprank.day public audit",
               "X-GitHub-Api-Version": "2022-11-28"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    with request.urlopen(request.Request(API + path, data=data, headers=headers), timeout=30) as response:
        body = response.read()
        return json.loads(body) if body else {}


def public_file(path, commit):
    result = github("/contents/" + path + "?ref=" + commit)
    return base64.b64decode(result["content"])


class MissingChart(Exception):
    pass


def audit(day):
    commit = github("/git/ref/heads/main")["object"]["sha"]
    dataset = public_file(f"data/{day}.csv", commit)
    reader = csv.DictReader(io.StringIO(dataset.decode("utf-8-sig")))
    if tuple(reader.fieldnames or ()) != FIELDS:
        raise ValueError("Unexpected public CSV schema")
    rows = list(reader)
    validate(rows, day)
    report = public_file(f"reports/{day}.md", commit).decode("utf-8")
    if chart_url(day) not in report:
        raise ValueError("Public report missing its dated source")
    supplements = json.loads(public_file(f"supplements/{day}.json", commit))
    for kind in extra_charts.KINDS:
        if kind not in supplements:
            raise MissingChart(kind)
        extra_charts.check(kind, supplements[kind], day)
        if supplements[kind]["source"] not in report:
            raise ValueError("Supplement source missing from public report")
    record = json.loads(public_file(f"articles/{day}.json", commit))
    verify_article(day, record, supplements)
    copies = json.loads(public_file(f"distribution/{day}.json", commit))
    missing = [name for name in ("paper", "nostr", "newsblur") if name not in copies]
    if missing:
        raise MissingChart("Missing publication: " + ", ".join(missing))
    slug = "app-store-" + str(day)
    paper = paper_request("collections/apprankday/posts/" + slug)
    if paper["id"] != copies["paper"]["id"] or paper["body"].strip() != english_edition(day, rows, supplements).strip():
        raise ValueError("Public Paper.wf article differed from the chart")
    verify_story(copies["newsblur"]["url"], f"https://paper.wf/apprankday/{slug}", day)
    nostr = copies["nostr"]
    if not nostr["url"].startswith("https://njump.me/naddr1") or not nostr.get("relays"):
        raise ValueError("Missing verified Nostr address")
    html = fetch(nostr["url"])
    if chart_url(day).encode() not in html or nostr["public_key"].encode() not in html:
        raise ValueError("Public Nostr page is missing its author or dated source")
    print(f"{day}: confirmed GitHub, Telegraph, Paper.wf, Nostr and NewsBlur; "
          f"{len(rows)} apps, 10 developers and 10 keywords in the source archive.")


def recovery_token():
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        return token
    credentials = subprocess.run(
        ["git", "-c", "credential.interactive=false", "credential", "fill"],
        input=f"protocol=https\nhost=github.com\nusername={OWNER}\n\n",
        capture_output=True, text=True, timeout=15, check=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
    )
    fields = dict(line.split("=", 1) for line in credentials.stdout.splitlines() if "=" in line)
    if fields.get("username", "").lower() != OWNER:
        raise ValueError("Unexpected GitHub identity for recovery")
    return fields["password"]


def recover(day):
    workflow = "/actions/workflows/publish.yml"
    runs = github(workflow + "/runs?branch=main&per_page=10")["workflow_runs"]
    for run in runs:
        if run["status"] != "completed":
            print("Publisher already active:", run["html_url"])
            return
    result = github(workflow + "/dispatches", {"ref": "main", "inputs": {"day": str(day)},
                    "return_run_details": True}, token=recovery_token())
    print("Requested missing edition:", result.get("html_url", API + workflow + "/runs"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default="")
    parser.add_argument("--recover", action="store_true")
    opts = parser.parse_args()
    today = datetime.now(TZ).date()
    edition = date.fromisoformat(opts.date) if opts.date else today
    if not date(2026, 12, 7) <= edition <= today:
        sys.exit("Date outside the publication period")
    try:
        audit(edition)
    except (error.HTTPError, MissingChart, IncompleteArticle) as exc:
        if not opts.recover or (isinstance(exc, error.HTTPError) and exc.code != 404):
            raise
        recover(edition)
