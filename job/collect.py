#!/usr/bin/env python3
"""Fetch all sources, print candidates (new since `since`) as JSON.
Usage: collect.py --since ISO [--out candidates.json] [--known digest.json]
The curation step (judgement) happens afterwards; this script only collects."""
import argparse, json, sys, time, urllib.request, urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from common import normalize_url, item_id, excerpt, clean_text

UA = "Mozilla/5.0 (compatible; ai-qa-digest/1.0; personal feed reader)"
# Some hosts (e.g. Substack) answer 403 to datacenter IPs with a bot-like UA; retry once with a browser-like UA.
UA_BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
# Effective lower bound for published_at is `since - LOOKBACK_DAYS`. arXiv items often show up in the feed a day or more
# after their published date (and weekends add a gap), so an item older than the last run can still be new to us.
# Known URLs are still dropped via --known; rejected items are therefore re-judged for up to 4 days, which is intended.
LOOKBACK_DAYS = 4
NS = {"a": "http://www.w3.org/2005/Atom", "c": "http://purl.org/rss/1.0/modules/content/",
      "dc": "http://purl.org/dc/elements/1.1/"}

def fetch(url, tries=3):
    last = None
    for i in range(tries):
        try:
            ua = UA_BROWSER if i > 0 and last == "HTTP 403" else UA
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "application/rss+xml,application/xml,text/xml,*/*", "Accept-Language": "en"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code == 429:
                time.sleep(5 * (i + 1)); continue
            if e.code in (404, 410) or (e.code == 403 and i > 0):
                break
        except Exception as e:
            last = type(e).__name__ + ": " + str(e)[:80]
            time.sleep(2)
    raise RuntimeError(last)

def parse_date(s):
    if not s: return None
    s = s.strip()
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try: d = parsedate_to_datetime(s)
        except Exception: return None
    if d.tzinfo is None: d = d.replace(tzinfo=timezone.utc)
    return d

def txt(el, path):
    x = el.find(path, NS)
    return (x.text or "").strip() if x is not None and x.text else ""

def parse_feed(data):
    root = ET.fromstring(data)
    out = []
    if root.tag.endswith("feed"):  # Atom
        for e in root.findall("a:entry", NS):
            link = ""
            for l in e.findall("a:link", NS):
                if l.get("rel", "alternate") == "alternate": link = l.get("href", ""); break
            body = txt(e, "a:summary") or txt(e, "a:content")
            out.append(dict(title=clean_text(txt(e, "a:title")), url=link,
                            date=parse_date(txt(e, "a:published") or txt(e, "a:updated")), body=body))
    else:  # RSS
        for e in root.iter("item"):
            body = txt(e, "description") or txt(e, "c:encoded")
            if len(clean_text(body)) < 40:
                body = txt(e, "c:encoded") or body
            out.append(dict(title=clean_text(txt(e, "title")), url=txt(e, "link"),
                            date=parse_date(txt(e, "pubDate") or txt(e, "dc:date")), body=body))
    return out

def _same_host(url, host):
    from urllib.parse import urlsplit
    return urlsplit(url).hostname == host

def fallback_items(fb, host):
    """Alternative routes for feeds that block the CI runner's IP (Substack answers GitHub's data-centre IPs with 403).
    Both routes only deliver the same public posts; items whose link is not on the publication's own host are dropped."""
    data = json.loads(fetch(fb["url"]))
    out = []
    if fb["type"] == "substack_archive":
        for p in data.get("posts", []):
            if p.get("audience") != "everyone" or not _same_host(p.get("canonical_url", ""), host): continue
            out.append(dict(title=clean_text(p.get("title", "")), url=p["canonical_url"], date=parse_date(p.get("post_date")),
                            body=p.get("description") or p.get("subtitle") or p.get("search_engine_description") or ""))
    elif fb["type"] == "rss2json":
        if data.get("status") != "ok": raise RuntimeError("rss2json: " + str(data.get("message", ""))[:60])
        for p in data.get("items", []):
            if not _same_host(p.get("link", ""), host): continue
            d = parse_date((p.get("pubDate") or "").replace(" ", "T") + "+00:00")
            out.append(dict(title=clean_text(p.get("title", "")), url=p["link"], date=d, body=p.get("description", "")))
    else:
        raise RuntimeError("unknown fallback " + fb["type"])
    return out

def get_items(s, since):
    """Direct route first, then fallbacks. Returns (items, route)."""
    if s.get("type") == "hn_algolia": return hn_items(s, since), "direct"
    try:
        return parse_feed(fetch(s["url"])), "direct"
    except Exception as e:
        err = str(e)
        from urllib.parse import urlsplit
        host = urlsplit(s.get("url", "")).hostname
        for fb in s.get("fallbacks", []):
            try:
                return fallback_items(fb, host), fb["type"]
            except Exception as e2:
                err += f"; {fb['type']}: {e2}"
        raise RuntimeError(err)

def hn_items(s, since):
    """Hacker News via the official Algolia API (hnrss.org search answered 502)."""
    import urllib.parse
    out, seen = [], set()
    for q in s["queries"]:
        url = "https://hn.algolia.com/api/v1/search_by_date?" + urllib.parse.urlencode(
            {"query": q, "tags": "story", "numericFilters": f"points>={s['min_points']},created_at_i>{int(since.timestamp())}"})
        for h in json.loads(fetch(url)).get("hits", []):
            if not h.get("url") or h["objectID"] in seen: continue
            seen.add(h["objectID"])
            out.append(dict(title=h["title"], url=h["url"], date=parse_date(h["created_at"]),
                            body=f"{h['points']} points on Hacker News: https://news.ycombinator.com/item?id={h['objectID']}"))
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True)
    ap.add_argument("--out", default="candidates.json")
    ap.add_argument("--known", default=None, help="existing digest.json (for dedup)")
    ap.add_argument("--sources", default=str(Path(__file__).with_name("sources.json")))
    a = ap.parse_args()
    since = parse_date(a.since)
    cutoff = since - timedelta(days=LOOKBACK_DAYS)
    known = set()
    if a.known and Path(a.known).exists():
        known = {i["id"] for i in json.loads(Path(a.known).read_text()).get("items", [])}
    report, cands, seen = [], [], set()
    for s in json.loads(Path(a.sources).read_text())["sources"]:
        try:
            items, route = get_items(s, cutoff)
            n_new = 0
            for it in items:
                if not it["url"] or not it["date"] or it["date"] < cutoff: continue
                iid = item_id(it["url"])
                if iid in known or iid in seen: continue
                seen.add(iid); n_new += 1
                cands.append(dict(id=iid, title=it["title"], url=normalize_url(it["url"]) if False else it["url"],
                                  source=s["name"], group=s["group"], published_at=it["date"].isoformat(),
                                  excerpt=excerpt(it["body"]),
                                  length=len(clean_text(it["body"]))))
            report.append(dict(source=s["name"], url=s.get("url", s.get("type")), ok=True, entries=len(items), new=n_new, route=route))
        except Exception as e:
            report.append(dict(source=s["name"], url=s.get("url", s.get("type")), ok=False, error=str(e)))
        time.sleep(1)
    cands.sort(key=lambda c: c["published_at"], reverse=True)
    Path(a.out).write_text(json.dumps(dict(since=since.isoformat(), report=report, candidates=cands), indent=1, ensure_ascii=False))
    for r in report:
        print(("OK  " if r["ok"] else "FAIL"), r["source"], r.get("entries", ""), r.get("new", ""), ("via " + r["route"]) if r.get("route", "direct") != "direct" else "", r.get("error", ""), file=sys.stderr)
    print(f"{len(cands)} candidates", file=sys.stderr)

if __name__ == "__main__":
    main()
