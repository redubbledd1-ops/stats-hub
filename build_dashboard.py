#!/usr/bin/env python3
"""Build the static Stats Hub dashboard (one self-contained HTML file).

Reads the SQLite database written by collect.py and renders template.html
with the data embedded as JSON. No external libraries, no network needed to
view the page.

Usage:
    python3 build_dashboard.py [--config /path/to/config.json]
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import sqlite3
import sys


def _norm(s):
    """'Fullscreen-Fill' and 'fullscreen fill' both become 'fullscreenfill'."""
    return re.sub(r"[^a-z0-9]", "", s.lower())


def build_projects(items, configured=None):
    """Group the tracked items per project.

    A project is one thing you built, which can live in several places: a GitHub
    repo, a Firefox add-on, a Chrome extension, an Android or iOS app, ...

    Without configuration the items are linked by name:
      * every GitHub repo is a project,
      * a Firefox add-on or Chrome extension joins the project with the same name
        (slug or title),
      * a manual item called "Name (Source)", e.g. "Fullscreen Fill (Chrome)" or
        "TimeGuess (Android)", joins the project "Name" and shows up in the
        column "Source". Without a match it becomes a project of its own.

    To override this, put a "projects" list in config.json (see README).
    """
    if configured:
        return configured

    projects = {}

    def get(name):
        return projects.setdefault(_norm(name), {"name": name, "parts": []})

    for it in items:
        if it["source"] == "github":
            get(it["label"])["parts"].append({
                "label": "GitHub", "source": "github", "id": it["id"], "metric": "downloads"})

    for it in items:
        if it["source"] in ("firefox", "chrome"):
            key = next((k for k in (_norm(it["id"]), _norm(it["label"])) if k in projects), None)
            proj = projects[key] if key else get(it["label"])
            proj["parts"].append({
                "label": it["source"].capitalize(), "source": it["source"],
                "id": it["id"], "metric": "users"})
        elif it["source"] == "cloudflare":
            # A website joins the project of the same name ("knotz.io" -> repo knotz.io,
            # "redubbledd.com" -> repo redubbledd). Sites without a project only show up
            # in the Websites section. Visits are not part of the total.
            bare = it["id"].rsplit(".", 1)[0]
            key = next((k for k in (_norm(it["id"]), _norm(bare), _norm(it["label"])) if k in projects), None)
            if key:
                projects[key]["parts"].append({
                    # "requests" is the Cloudflare metric that actually populates on
                    # Free/Pro plans; the dedicated "pageviews" field is Enterprise-only
                    # and always reads 0 otherwise.
                    "label": "Site-views", "source": "cloudflare", "id": it["id"],
                    "metric": "requests", "flow": True})
        elif it["source"] == "manual":
            m = re.match(r"^(.*?)\s*\((.+)\)\s*$", it["label"])
            name, label = (m.group(1), m.group(2)) if m else (it["label"], "Handmatig")
            metric = next((x for x in ("users", "installs") if x in it["metrics"]),
                          next(iter(it["metrics"]), None))
            if metric:
                get(name)["parts"].append({
                    "label": label, "source": "manual", "id": it["id"], "metric": metric})

    return sorted(projects.values(), key=lambda p: p["name"].lower())


def load_data(db_path):
    conn = sqlite3.connect(db_path)
    try:
        labels = {(s, i): l for s, i, l in conn.execute("SELECT source,item,label FROM items")}
        rows = conn.execute(
            "SELECT source,item,metric,date,value FROM metrics ORDER BY date").fetchall()
    except sqlite3.OperationalError:  # database exists but nothing collected yet
        labels, rows = {}, []
    # An item is registered (in `items`) as soon as collect.py sees it, even when
    # the source returned no metric rows yet (e.g. a Cloudflare zone with no traffic
    # in the window). Seed from `labels` first so those still show up, with no data.
    items = {key: {"source": key[0], "id": key[1], "label": label, "metrics": {}}
             for key, label in labels.items()}
    for source, item, metric, date, value in rows:
        key = (source, item)
        entry = items.setdefault(key, {
            "source": source,
            "id": item,
            "label": labels.get(key, item),
            "metrics": {},
        })
        entry["metrics"].setdefault(metric, []).append([date, value])
    conn.close()
    return sorted(items.values(), key=lambda e: (e["source"], e["label"].lower()))


def build(cfg):
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "template.html"), "r", encoding="utf-8") as f:
        template = f.read()

    items = load_data(cfg["db_path"])
    payload = {
        "generated": dt.datetime.now().isoformat(timespec="minutes"),
        "today": dt.date.today().isoformat(),
        "items": items,
        "projects": build_projects(items, cfg.get("projects")),
    }
    # '</' must not appear inside an inline <script>, whatever the data holds.
    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    page = (template
            .replace("__TITLE__", html.escape(cfg.get("title", "Stats Hub")))
            .replace("__DATA__", data_json))

    out = cfg["output_path"]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(page)
    os.replace(tmp, out)  # atomic: nginx never serves a half-written page


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    from collect import load_config
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.environ.get(
        "STATS_HUB_CONFIG", os.path.join(here, "config.json")))
    build(load_config(ap.parse_args().config))
