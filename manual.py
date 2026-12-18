#!/usr/bin/env python3
"""Add numbers that cannot be fetched automatically (Chrome Web Store, Google Play, ...).

Examples:
    python3 manual.py add "<Project> (Android)" installs <number>
    python3 manual.py list
    python3 manual.py remove "<Project> (Android)"
    python3 manual.py remove --all

A value called "Name (Source)" joins the project "Name" in the "Per project" table.
"""
import argparse
import datetime as dt
import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
from collect import Store, load_config  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", default=os.environ.get(
        "STATS_HUB_CONFIG", os.path.join(here, "config.json")))
    sub = ap.add_subparsers(dest="cmd", required=True)

    add = sub.add_parser("add", help="store one value")
    add.add_argument("item", help='name shown in the dashboard, e.g. "Fullscreen Fill (Chrome)"')
    add.add_argument("metric", help="what it measures, e.g. users, installs, rating")
    add.add_argument("value", type=float)
    add.add_argument("--date", default=dt.date.today().isoformat(), help="YYYY-MM-DD (default: today)")
    add.add_argument("--no-build", action="store_true")

    sub.add_parser("list", help="show stored manual values")

    rm = sub.add_parser("remove", help="delete manual values")
    rm.add_argument("item", nargs="?", help="item name to delete")
    rm.add_argument("--all", action="store_true", help="delete every manual value")
    rm.add_argument("--no-build", action="store_true")

    args = ap.parse_args()
    cfg = load_config(args.config)
    store = Store(cfg["db_path"])

    if args.cmd == "add":
        try:
            dt.date.fromisoformat(args.date)
        except ValueError:
            sys.exit("--date must look like 2026-12-17")
        store.item("manual", args.item, args.item)
        store.put(args.date, "manual", args.item, args.metric, args.value)
        store.commit()
        store.close()
        print(f"Saved: {args.item} / {args.metric} = {args.value:g} on {args.date}")
        if not args.no_build:
            import build_dashboard
            build_dashboard.build(cfg)
            print(f"Dashboard rebuilt: {cfg['output_path']}")
    elif args.cmd == "remove":
        if not args.item and not args.all:
            sys.exit('give an item name or use --all')
        where, params = ("source='manual'", ()) if args.all else ("source='manual' AND item=?", (args.item,))
        n = store.conn.execute(f"DELETE FROM metrics WHERE {where}", params).rowcount
        store.conn.execute(f"DELETE FROM items WHERE {where}", params)
        store.commit()
        store.close()
        print(f"Removed {n} value(s).")
        if not args.no_build:
            import build_dashboard
            build_dashboard.build(cfg)
            print(f"Dashboard rebuilt: {cfg['output_path']}")
    else:
        rows = store.conn.execute(
            "SELECT date,item,metric,value FROM metrics WHERE source='manual' "
            "ORDER BY item,metric,date").fetchall()
        store.close()
        for date, item, metric, value in rows:
            print(f"{date}  {item}  {metric}  {value:g}")
        if not rows:
            print("No manual values yet.")


if __name__ == "__main__":
    main()
