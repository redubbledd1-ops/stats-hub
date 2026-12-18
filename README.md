# Stats Hub

A small, self-hosted tracker for the usage of my projects. A daily job collects
numbers into a SQLite file and rebuilds one static, dark-themed dashboard page.

Only the Python 3 standard library is used. No pip packages, no database server.

## What it tracks

| Source | Metrics | How |
|---|---|---|
| GitHub | Release downloads (cumulative), views, clones, stars per repo | GitHub REST API, automatic |
| Firefox (AMO) | Average daily users, weekly downloads, rating | Public AMO API, automatic |
| Chrome Web Store | Public user count | Store page, automatic |
| Websites | Page views and unique visitors per day | Cloudflare analytics API, automatic |
| Anything else | Google Play, App Store, ... | `manual.py add ...` (by hand) |

Notes:

- GitHub only keeps **14 days** of views and clones. Every run saves them, so history
  builds up from the first run (the first run also back-fills the last 14 days).
- `download_count` on GitHub is a lifetime counter and only covers files attached to a
  Release (not `git clone` or the "Source code" zips). The per-day numbers on the
  dashboard are the difference between two daily snapshots.
- Chrome Web Store has no statistics API; the public user count from the store page
  is used instead (see below).

## Projects (one row per project)

The dashboard has a **Per project** table that adds up all sources of one project,
for example a GitHub repo, the Firefox add-on, the Chrome extension and the Android
and iOS app. The columns are the sources, the last column is a total.

The total is an *indication*, not a number of people: GitHub counts downloads of
release files, Firefox and Chrome count users, Android and iOS count installs.

Everything is collected automatically. Items are linked by name, no configuration needed:

- every GitHub repo is a project,
- a Firefox add-on or Chrome extension joins the project with the same name
  (`fullscreen-fill` joins the repo `Fullscreen-Fill`; set `"name"` for a Chrome
  extension if the store title differs from the project name).

Chrome has no statistics API. The collector reads the public user count from the
store page (`https://chromewebstore.google.com/detail/<id>`). That is the number
shown to everyone, not the exact figure from the developer dashboard, and it is
rounded for large extensions. If Google changes the page and the number can no
longer be found, the run logs `Chrome: <id> failed` and keeps the other sources
working.

Android and iOS have no automatic source yet. For numbers that cannot be fetched
you can still add a value by hand with `manual.py`. A value called `Name (Source)`
joins the project `Name` in the column `Source`; it is not listed separately:

```bash
python3 /opt/stats-hub/manual.py add "<Project> (Android)" installs <number>
```

If the names do not match, list the projects yourself in `config.json`. When a
`projects` list is present, it is used instead of the automatic linking:

```json
"projects": [
  {
    "name": "Fullscreen Fill",
    "parts": [
      { "label": "GitHub",  "source": "github",  "id": "redubbledd1-ops/Fullscreen-Fill", "metric": "downloads" },
      { "label": "Firefox", "source": "firefox", "id": "fullscreen-fill", "metric": "users" },
      { "label": "Chrome",  "source": "chrome",  "id": "hlohbdllkhaihdodmghnhamllchllamj", "metric": "users" }
    ]
  }
]
```

## Websites (Cloudflare)

Page views and unique visitors per day come from Cloudflare's analytics, so the sites
themselves need no changes. The domains must be on Cloudflare and proxied (orange
cloud), otherwise Cloudflare has no numbers for them.

Create an API token (Cloudflare > My Profile > API Tokens > Create Token > Custom
token) with `Zone > Analytics > Read` and `Zone > Zone > Read`, then add it to
`config.json`:

```json
"cloudflare": {
  "api_token": "<token>",
  "sites": ["example.com", "example.org"],
  "days": 30
}
```

The last `days` days are fetched on every run, so gaps fill themselves. Counts include
bots, and "visitors" are unique IP addresses per day, added up over the period. A site
whose name matches a project (`knotz.io` or `redubbledd` for the repo `redubbledd`)
shows its page views as a column in the **Per project** table; page views are never
part of the total. Every site is listed in the **Websites** section.

## Files

```
collect.py          daily collector (GitHub + Firefox), rebuilds the dashboard
build_dashboard.py  SQLite -> index.html (uses template.html)
template.html       the dashboard (no external libraries)
manual.py           add or remove numbers by hand (Play Store, App Store, ...)
install.sh          installer for a Debian/Ubuntu container
config.json         your settings (created by install.sh, contains the token)
data/stats.db       the database (back this file up)
```

## Install (inside the container, as root)

```bash
tar xzf stats-hub.tar.gz
cd stats-hub
bash install.sh
```

The installer puts everything in `/opt/stats-hub`, serves the dashboard with nginx on
port 80 and adds a cron job that runs every day at 06:15 (container time).

## Configure

Edit `/opt/stats-hub/config.json`:

```json
{
  "title": "Stats Hub",
  "db_path": "data/stats.db",
  "output_path": "/var/www/stats-hub/index.html",
  "github": {
    "token": "PASTE_YOUR_GITHUB_TOKEN_HERE",
    "repos": "auto",
    "exclude": [],
    "include_forks": false,
    "include_private": true
  },
  "firefox": { "addons": ["fullscreen-fill"] },
  "chrome": { "extensions": [ { "id": "<extension id>", "name": "Fullscreen Fill" } ] }
}
```

- `repos`: `"auto"` tracks every repository you own, or give a list such as
  `["owner/repo-a", "owner/repo-b"]`.
- `exclude`: repo names (or `owner/name`) to skip.
- `firefox.addons`: the slug from the add-on URL
  (`addons.mozilla.org/.../addon/<slug>/`).
- `chrome.extensions`: the extension ID from the Web Store URL, with an optional
  `name` that is used to link it to the project.

### GitHub token

Create a fine-grained personal access token (GitHub > Settings > Developer settings):

- Repository access: all repositories (or the ones you want to track)
- Permissions: **Contents: read**, **Administration: read** (needed for views and
  clones), Metadata: read (added automatically)

Without Administration access the downloads still work, only views and clones are
skipped (the log says so). Keep the token out of chat and out of git; `config.json`
is `chmod 600`.

## Run

```bash
python3 /opt/stats-hub/collect.py            # collect + rebuild the dashboard now
python3 /opt/stats-hub/collect.py --no-build # collect only
tail /var/log/stats-hub.log                  # what the cron job did
```

## Add numbers by hand

```bash
python3 /opt/stats-hub/manual.py add "<Project> (<Source>)" installs <number>
python3 /opt/stats-hub/manual.py add "<Project> (<Source>)" installs <number> --date 2026-12-01
python3 /opt/stats-hub/manual.py list
```

## Backup

Copy `/opt/stats-hub/data/stats.db` (and `config.json`). Everything else can be
re-created from these two files.
