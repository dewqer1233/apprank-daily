"""One addressable NIP-23 article per edition, verified by public relay subscription."""

import json
import hashlib
import os
import time
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor

RELAYS = ("wss://relay.primal.net", "wss://relay.damus.io")


def signed(keys, kind, tags, content, timestamp):
    from nostr_sdk import UnsignedEvent
    payload = {"pubkey": keys.public_key().to_hex(), "kind": kind, "created_at": timestamp,
               "tags": tags, "content": content}
    event = keys.sign_event(UnsignedEvent.from_json(json.dumps(payload, ensure_ascii=False)))
    if not event.verify():
        raise ValueError("Invalid local event signature")
    return json.loads(event.as_json())


def relay_copy(url, article, profile):
    import websocket
    from nostr_sdk import Event
    def send(ws, payload):
        ws.send(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    def read_existing(ws, candidate):
        filt = {"kinds": [candidate["kind"]], "authors": [candidate["pubkey"]], "limit": 1}
        if candidate["kind"] == 30023:
            filt["#d"] = [candidate["tags"][0][1]]
        sub = "apprank-" + str(candidate["kind"])
        send(ws, ["REQ", sub, filt])
        found = None
        for _ in range(30):
            msg = json.loads(ws.recv())
            if msg[:2] == ["EVENT", sub] and Event.from_json(json.dumps(msg[2])).verify():
                v = msg[2]
                if (v["kind"] == candidate["kind"] and v["pubkey"] == candidate["pubkey"]
                        and (not filt.get("#d") or candidate["tags"][0] in v["tags"])):
                    found = v
            if msg[:2] == ["EOSE", sub]:
                send(ws, ["CLOSE", sub])
                return found
            if msg[:2] == ["CLOSED", sub]:
                raise RuntimeError(str(msg[-1])[:150])
        raise RuntimeError("Incomplete relay subscription")

    try:
        with closing(websocket.create_connection(url, timeout=12, suppress_origin=True)) as ws:
            for candidate in (profile, article):
                existing = read_existing(ws, candidate)
                same = existing and existing["content"] == candidate["content"] and existing["tags"] == candidate["tags"]
                if same:
                    continue
                send(ws, ["EVENT", candidate])
                for _ in range(20):
                    msg = json.loads(ws.recv())
                    if msg[:2] == ["OK", candidate["id"]]:
                        if not msg[2]:
                            raise RuntimeError(str(msg[3])[:160])
                        break
                else:
                    raise RuntimeError("No publishing acknowledgement")
            # Check the article through a new subscription, including the stored signature.
            found = read_existing(ws, article)
            if not found or found["content"] != article["content"] or found["tags"] != article["tags"]:
                raise ValueError("Published article could not be read back")
            return (url, found, None)
    except Exception as exc:
        return (url, None, f"{type(exc).__name__}: {str(exc)[:200]}")


def publish_nostr(day, rows, charts, prior, content):
    from nostr_sdk import Coordinate, Keys, Kind, Nip19Coordinate, RelayUrl
    keys = Keys.parse(os.environ["NOSTR_PUBLISHER_KEY"])
    pk = keys.public_key()
    slug = f"worldwide-app-rankings-{day}"
    if prior and prior.get("public_key") != pk.to_hex():
        raise ValueError("Publisher key changed")
    now = int(time.time())
    first_published = prior["published_at"] if prior else now
    title = f"{day} · App Store market brief from apprank.day"
    # A fixed date identifier makes retries and updates replace the same article.
    tags = [["d", slug], ["title", title], ["published_at", str(first_published)], ["t", "appstore"],
            ["summary", f"{rows[0]['app_name']} led the seven-day average download estimates. "
             + ("Includes developer rankings and global search terms." if str(day) < "2026-12-15" else "Includes worldwide developer rankings.")]]
    digest = hashlib.sha256(json.dumps([tags, content], ensure_ascii=False).encode()).hexdigest()
    previous_time = (prior or {}).get("event_created_at", 0)
    same_version = prior and prior.get("content_sha256") == digest
    created_at = previous_time if same_version else max(now, previous_time + 1)
    full = signed(keys, 30023, tags, content, created_at)
    profile = signed(keys, 0, [], json.dumps({"name": "apprankday", "display_name": "apprank.day",
        "about": "Independent daily App Store charts, estimated downloads and search trends. Automated data publication.",
        "website": "https://www.apprank.day/"}, ensure_ascii=False, separators=(",", ":")), now)
    with ThreadPoolExecutor(max_workers=len(RELAYS)) as pool:
        copies = list(pool.map(lambda url: relay_copy(url, full, profile), RELAYS))
    success = [(url, ev) for url, ev, _ in copies if ev]
    if not success:
        raise RuntimeError(" / ".join(f"{url}: {err}" for url, _, err in copies))
    address = Nip19Coordinate(Coordinate(Kind(30023), pk, slug),
                              [RelayUrl.parse(url) for url in RELAYS]).to_bech32()
    canonical = min((event for _, event in success), key=lambda e: (-e["created_at"], e["id"]))
    verified = {url for url, event in success if event["id"] == canonical["id"]}
    if prior and prior["event_id"] == canonical["id"]:
        verified.update(prior["relays"])
    return {"url": "https://njump.me/" + address, "identifier": slug, "public_key": pk.to_hex(),
            "published_at": first_published, "event_id": canonical["id"], "event_created_at": canonical["created_at"],
            "content_sha256": digest, "relays": sorted(verified)}
