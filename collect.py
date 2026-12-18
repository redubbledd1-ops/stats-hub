#!/usr/bin/env python3
"""Stats Hub collector.

Collects daily usage numbers and stores them in a local SQLite database:

  * GitHub: release download counts (cumulative), traffic views/clones
    (GitHub only keeps 14 days, so we save them every run), stars.
  * Firefox (addons.mozilla.org): average daily users, weekly downloads, rating.

After collecting it rebuilds the static dashboard (build_dashboard.py).
Only the Python standard library is used.

Usage:
    python3 collect.py                  # collect + rebuild dashboard
    python3 collect.py --no-build       # collect only
    python3 collect.py --config /path/to/config.json
"""
import argparse
import datetime as dt
import json
import html as htmllib
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "stats-hub/1.0 (personal usage tracker)"
GITHUB_API = "https://api.github.com"
AMO_API = "https://addons.mozilla.org/api/v5"

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics (
    date   TEXT NOT NULL,
    source TEXT NOT NULL,
    item   TEXT NOT NULL,
    metric TEXT NOT NULL,
    value  REAL NOT NULL,
    PRIMARY KEY (date, source, item, metric)
);
CREATE TABLE IF NOT EXISTS items (
    source TEXT NOT NULL,
    item   TEXT NOT NULL,
    label  TEXT NOT NULL,
    PRIMARY KEY (source, item)
);
"""


def log(msg):
    print(f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


# ---------------------------------------------------------------- HTTP

def http_get_text(url, retries=3, timeout=30):
    """GET a URL and return the body as text. Retries on transient errors."""
    hdrs = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) stats-hub/1.0",
            "Accept": "text/html", "Accept-Language": "en-US,en;q=0.9"}
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
            transient = not isinstance(e, urllib.error.HTTPError) or e.code in (429, 500, 502, 503, 504)
            if transient and attempt < retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            raise


def http_get_json(url, headers=None, retries=3, timeout=30):
    """GET a URL and return parsed JSON. Retries on transient errors."""
    hdrs = {"User-Agent": UA, "Accept": "application/json"}
    hdrs.update(headers or {})
    last_err = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            raise
    raise last_err  # pragma: no cover


def gh_get(path, token, params=None):
    url = GITHUB_API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return http_get_json(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })


def gh_paginate(path, token, params=None):
    out, page = [], 1
    while True:
        p = dict(params or {})
        p.update(per_page=100, page=page)
        data = gh_get(path, token, p)
        if not isinstance(data, list):
            raise RuntimeError(f"Unexpected response for {path}: {type(data).__name__}")
        out.extend(data)
        if len(data) < 100:
            return out
        page += 1


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)

    def item(self, source, item, label):
        self.conn.execute(
            "INSERT INTO items(source,item,label) VALUES(?,?,?) "
            "ON CONFLICT(source,item) DO UPDATE SET label=excluded.label",
            (source, item, label))

    def put(self, date, source, item, metric, value):
        if value is None:
            return
        self.conn.execute(
            "INSERT OR REPLACE INTO metrics(date,source,item,metric,value) VALUES(?,?,?,?,?)",
            (date, source, item, metric, float(value)))

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()


# ---------------------------------------------------------------- GitHub

def github_repos(cfg, token):
    """Return a list of repo dicts (full_name, name, stargazers_count, ...)."""
    exclude = {x.lower() for x in cfg.get("exclude", [])}
    wanted = cfg.get("repos", "auto")
    repos = []
    if wanted == "auto":
        repos = gh_paginate("/user/repos", token,
                            {"affiliation": "owner", "sort": "full_name"})
        if not cfg.get("include_forks", False):
            repos = [r for r in repos if not r.get("fork")]
        if not cfg.get("include_private", True):
            repos = [r for r in repos if not r.get("private")]
    else:
        for full in wanted:
            repos.append(gh_get(f"/repos/{full}", token))
    return [r for r in repos
            if r["full_name"].lower() not in exclude and r["name"].lower() not in exclude]


def release_downloads(full_name, token):
    total = 0
    for rel in gh_paginate(f"/repos/{full_name}/releases", token):
        for asset in rel.get("assets", []):
            total += int(asset.get("download_count", 0))
    return total


def collect_github(cfg, store, today):
    token = cfg.get("token", "").strip()
    if not token:
        log("GitHub: no token configured, skipping")
        return 0, 0
    ok = fail = 0
    repos = github_repos(cfg, token)
    log(f"GitHub: {len(repos)} repositories")
    traffic_denied = False
    for r in repos:
        full = r["full_name"]
        try:
            store.item("github", full, r["name"])
            store.put(today, "github", full, "stars", r.get("stargazers_count", 0))
            store.put(today, "github", full, "downloads", release_downloads(full, token))

            if not traffic_denied:
                for kind in ("views", "clones"):
                    try:
                        data = gh_get(f"/repos/{full}/traffic/{kind}", token, {"per": "day"})
                    except urllib.error.HTTPError as e:
                        if e.code == 403:
                            # Token has no push access: traffic is unavailable for
                            # every repo, so say it once and stop asking.
                            log(f"GitHub: no access to traffic of {full} (HTTP 403); "
                                "the token needs push access to read traffic. "
                                "Skipping traffic for the other repos.")
                            traffic_denied = True
                            break
                        if e.code == 404:
                            log(f"GitHub: traffic of {full} not found (HTTP 404), skipping")
                            break
                        raise
                    for entry in data.get(kind, []):
                        day = entry["timestamp"][:10]
                        store.put(day, "github", full, kind, entry["count"])
                        store.put(day, "github", full, f"{kind}_unique", entry["uniques"])
            ok += 1
        except Exception as e:  # keep going with the other repos
            fail += 1
            log(f"GitHub: {full} failed: {e}")
    store.commit()
    return ok, fail


# ---------------------------------------------------------------- Firefox

def collect_firefox(cfg, store, today):
    slugs = cfg.get("addons", [])
    ok = fail = 0
    for slug in slugs:
        try:
            url = f"{AMO_API}/addons/addon/{urllib.parse.quote(slug)}/?lang=en-US"
            data = http_get_json(url)
            name = data.get("name")
            if isinstance(name, dict):
                name = next(iter(name.values()), slug)
            store.item("firefox", slug, name or slug)
            store.put(today, "firefox", slug, "users", data.get("average_daily_users"))
            store.put(today, "firefox", slug, "weekly_downloads", data.get("weekly_downloads"))
            ratings = data.get("ratings") or {}
            store.put(today, "firefox", slug, "rating", ratings.get("average"))
            store.put(today, "firefox", slug, "rating_count", ratings.get("count"))
            ok += 1
            log(f"Firefox: {slug}: {data.get('average_daily_users')} users")
        except Exception as e:
            fail += 1
            log(f"Firefox: {slug} failed: {e}")
    store.commit()
    return ok, fail


# ---------------------------------------------------------------- Chrome Web Store

CHROME_STORE = "https://chromewebstore.google.com/detail/"
_USERS_RE = re.compile(r"(\d[\d.,\u00a0]*)\s*([KkMm])?\+?\s*users?\b", re.I)


def parse_chrome_users(page):
    """Find the public user count on a Chrome Web Store page, e.g. '29users' or '1,000+ users'."""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S | re.I)
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", text))
    for source in (text,):
        m = _USERS_RE.search(source)
        if not m:
            continue
        num = m.group(1).replace("\u00a0", "").strip(".,")
        # "1,234" / "1.234" are thousands separators, a lone "12.5" with K/M is a decimal
        if m.group(2):
            value = float(num.replace(",", ".")) * (1000 if m.group(2).lower() == "k" else 1000000)
        else:
            value = float(re.sub(r"[.,]", "", num))
        return int(value)
    return None


def parse_chrome_name(page, fallback):
    m = re.search(r"<title>(.*?)</title>", page, flags=re.S | re.I)
    if m:
        title = htmllib.unescape(m.group(1)).strip()
        title = re.sub(r"\s*[-\u2013\u2014]\s*Chrome Web Store\s*$", "", title, flags=re.I)
        if title and title.lower() != "chrome web store":
            return title
    return fallback


def collect_chrome(cfg, store, today):
    """Chrome has no stats API, but the public store page shows the user count."""
    entries = cfg.get("extensions", [])
    ok = fail = 0
    for entry in entries:
        ext_id = entry["id"] if isinstance(entry, dict) else entry
        label = entry.get("name") if isinstance(entry, dict) else None
        try:
            page = http_get_text(CHROME_STORE + urllib.parse.quote(ext_id))
            users = parse_chrome_users(page)
            if users is None:
                raise ValueError("no user count found on the store page (layout changed?)")
            store.item("chrome", ext_id, label or parse_chrome_name(page, ext_id))
            store.put(today, "chrome", ext_id, "users", users)
            ok += 1
            log(f"Chrome: {ext_id}: {users} users")
        except Exception as e:
            fail += 1
            log(f"Chrome: {ext_id} failed: {e}")
    store.commit()
    return ok, fail


# ---------------------------------------------------------------- Cloudflare (website visits)

CF_API = "https://api.cloudflare.com/client/v4"
CF_QUERY = """query($zone: String!, $since: Date!, $until: Date!) {
  viewer { zones(filter: {zoneTag: $zone}) {
    httpRequests1dGroups(limit: 400, filter: {date_geq: $since, date_leq: $until}, orderBy: [date_ASC]) {
      dimensions { date }
      sum { requests pageViews }
      uniq { uniques }
    }
  } }
}"""


def cf_request(token, path, payload=None, retries=3):
    """Call the Cloudflare API (GET, or POST when a payload is given) and return parsed JSON."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json", "User-Agent": UA}
    for attempt in range(retries):
        req = urllib.request.Request(CF_API + path, data=data, headers=headers,
                                     method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            raise RuntimeError(f"Cloudflare HTTP {e.code}: {body}")
        except (urllib.error.URLError, TimeoutError):
            if attempt < retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            raise


def collect_cloudflare(cfg, store, today):
    """Daily page views and unique visitors per website, from Cloudflare's own analytics.

    Needs an API token with Zone > Analytics > Read and Zone > Zone > Read. The last
    `days` days are fetched on every run, so gaps fill themselves.
    """
    token = cfg.get("api_token")
    if not token:
        raise ValueError("cloudflare.api_token is missing in config.json")
    days = max(1, min(int(cfg.get("days", 30)), 365))
    since = (dt.date.fromisoformat(today) - dt.timedelta(days=days - 1)).isoformat()
    ok = fail = 0
    for entry in cfg.get("sites", []):
        site = entry if isinstance(entry, dict) else {"domain": entry}
        domain = site["domain"]
        try:
            zone = site.get("zone_id")
            if not zone:
                res = cf_request(token, "/zones?name=" + urllib.parse.quote(domain))
                found = res.get("result") or []
                if not found:
                    raise ValueError("domain not found in this Cloudflare account (or the token lacks Zone > Zone > Read)")
                zone = found[0]["id"]
            res = cf_request(token, "/graphql", {
                "query": CF_QUERY, "variables": {"zone": zone, "since": since, "until": today}})
            if res.get("errors"):
                raise RuntimeError("; ".join(str(e.get("message", e)) for e in res["errors"])[:300])
            zones = ((res.get("data") or {}).get("viewer") or {}).get("zones") or []
            groups = zones[0].get("httpRequests1dGroups", []) if zones else []
            store.item("cloudflare", domain, site.get("name") or domain)
            for g in groups:
                day = g["dimensions"]["date"]
                store.put(day, "cloudflare", domain, "pageviews", g["sum"]["pageViews"])
                store.put(day, "cloudflare", domain, "requests", g["sum"]["requests"])
                store.put(day, "cloudflare", domain, "visitors", g["uniq"]["uniques"])
            ok += 1
            log(f"Cloudflare: {domain}: {len(groups)} days, {sum(g['sum']['pageViews'] for g in groups)} page views")
        except Exception as e:
            fail += 1
            log(f"Cloudflare: {domain} failed: {e}")
    store.commit()
    return ok, fail


# ---------------------------------------------------------------- main

def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    base = os.path.dirname(os.path.abspath(path))
    cfg["_base"] = base
    cfg["db_path"] = os.path.join(base, cfg.get("db_path", "data/stats.db"))
    cfg["output_path"] = os.path.join(base, cfg.get("output_path", "public/index.html"))
    return cfg


def main(argv=None):
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", default=os.environ.get(
        "STATS_HUB_CONFIG", os.path.join(here, "config.json")))
    ap.add_argument("--no-build", action="store_true", help="do not rebuild the dashboard")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    today = dt.date.today().isoformat()
    store = Store(cfg["db_path"])
    total_ok = total_fail = 0
    try:
        for name, fn in (("github", collect_github), ("firefox", collect_firefox), ("chrome", collect_chrome),
                         ("cloudflare", collect_cloudflare)):
            section = cfg.get(name)
            if not section:
                continue
            try:
                ok, fail = fn(section, store, today)
            except Exception as e:
                log(f"{name}: failed: {e}")
                ok, fail = 0, 1
            total_ok += ok
            total_fail += fail
    finally:
        store.close()

    if not args.no_build:
        sys.path.insert(0, here)
        import build_dashboard
        build_dashboard.build(cfg)
        log(f"Dashboard written to {cfg['output_path']}")

    log(f"Done: {total_ok} ok, {total_fail} failed")
    return 0 if (total_ok or not total_fail) else 1


if __name__ == "__main__":
    sys.exit(main())
