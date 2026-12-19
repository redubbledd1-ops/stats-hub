#!/usr/bin/env python3
"""Tiny localhost-only HTTP service that lets the dashboard trigger a fresh
measurement the moment someone opens the page, instead of waiting for the
next cron tick.

The dashboard page (template.html) calls POST /refresh on load. This service:
  - skips the request if a run was started in the last MIN_INTERVAL seconds,
    or one is already in progress (so many visitors in a row cause one run,
    not a pile-up of collect.py processes hitting the GitHub/Firefox/Chrome/
    Cloudflare APIs);
  - otherwise starts collect.py and waits (up to a cap) for it to finish,
    so the browser's fetch() resolves only once the page would actually
    show something new, and can then reload itself.

Stdlib only, same as the rest of Stats Hub. Runs as its own systemd service;
see README.md for the unit file and the nginx location that proxies to it.
"""
import http.server
import json
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE, "data", "last_trigger")
LOCK_FILE = os.path.join(BASE, "data", "collect.lock")
MIN_INTERVAL = 5 * 60    # don't start a new run within 5 minutes of the last one
WAIT_CAP = 45            # seconds to wait for collect.py before answering anyway
HOST, PORT = "127.0.0.1", 8098


def recently_triggered():
    try:
        return time.time() - os.path.getmtime(STATE_FILE) < MIN_INTERVAL
    except FileNotFoundError:
        return False


def is_running():
    try:
        with open(LOCK_FILE) as f:
            pid = int(f.read().strip())
        os.kill(pid, 0)   # raises if that pid is gone
        return True
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        return False


def start_collect():
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        f.write(str(time.time()))
    collect = os.path.join(BASE, "collect.py")
    # Run collect.py, then remove the lock file -- shells out once so the lock
    # is always cleaned up, even though we only wait up to WAIT_CAP seconds here.
    proc = subprocess.Popen(
        ["/bin/sh", "-c", f'"{sys.executable}" "{collect}" >>/var/log/stats-hub.log 2>&1; rm -f "{LOCK_FILE}"'],
        start_new_session=True)
    with open(LOCK_FILE, "w") as f:
        f.write(str(proc.pid))
    return proc


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # collect.py already logs its own runs to /var/log/stats-hub.log

    def _respond(self, status, body):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _handle(self):
        if self.path != "/refresh":
            self._respond(404, {"error": "not found"})
            return
        if recently_triggered() or is_running():
            self._respond(204, {"started": False})
            return
        proc = start_collect()
        try:
            proc.wait(timeout=WAIT_CAP)
            self._respond(202, {"started": True, "finished": True})
        except subprocess.TimeoutExpired:
            # Still running -- don't block the page forever; it'll finish on
            # its own, a later visit (or a manual reload) will see the result.
            self._respond(202, {"started": True, "finished": False})

    def do_POST(self):
        self._handle()

    def do_GET(self):
        self._handle()


if __name__ == "__main__":
    server = http.server.ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"refresh_server listening on {HOST}:{PORT}")
    server.serve_forever()
