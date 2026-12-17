# weanlog

An unofficial, **read-only** export tool for Solid Starts: a CLI to export your baby's food log from the
[Solid Starts](https://solidstarts.com/) app as JSON or CSV, or to mirror it into SQLite or
PostgreSQL.

> **This is a reverse-engineering project.** It talks to the private backend the official app
> uses (see [How it works](#how-it-works)). It is not affiliated with, endorsed by, or supported
> by Solid Starts, and the API may change or stop working at any time. Use it only with your
> own account, at your own risk, and in line with the service's terms.
>
> **Use at your own risk.** The [Solid Starts terms of use](https://solidstarts.com/terms-of-use/)
> restrict automated data gathering, and Solid Starts may suspend or close accounts that break
> them. You are responsible for deciding whether your use is acceptable. The authors accept no
> liability for lost access, lost data or any other consequence of using this tool.

Solid Starts lets you export the tracker as a spreadsheet by hand, but offers no API. This tool
signs in to your own account and pulls every logged food: when it was eaten, allergens,
reactions, notes and the "try again" flag, plus logged meals.

**It never changes your account.** The client can only call read-only queries (and sign-in).
It has no code path for adding, editing or deleting anything, and the tests check that.

**It is deliberately gentle.** Requests are spaced at least one second apart (this floor cannot be
lowered), and `sync --days N` re-reads only recent days. Please don't run it more than about once
an hour.

## Install

Not on PyPI yet; install from GitHub with [pipx](https://pipx.pypa.io/) or
[uv](https://docs.astral.sh/uv/):

```bash
pipx install "git+https://github.com/iniTwakkie/weanlog"            # export + SQLite
pipx install "git+https://github.com/iniTwakkie/weanlog[postgres]"  # + PostgreSQL
```

Python 3.10+. The core has no dependencies beyond the standard library.

## Sign-in

The CLI signs in with **email and password**. If you normally use "Sign in with Google" or
Apple, first add a password to your Solid Starts account in the app (account settings); your
usual sign-in keeps working.

```bash
weanlog login          # prompts for email and password, checks them, saves a session
```

The password is not stored. `login` saves a session (`~/.config/weanlog/session.json`,
owner-only) that later runs refresh automatically. For unattended jobs, set
`WEANLOG_EMAIL` and `WEANLOG_PASSWORD` so the CLI can sign in again if the session ever
lapses. `WEANLOG_CONFIG_DIR` moves the session file.

## Usage

```bash
weanlog babies                         # baby profiles (JSON)
weanlog fetch                          # every logged food, as a table
weanlog fetch -o foods.csv             # CSV (format from the suffix)
weanlog fetch --format json --days 7   # last week as JSON
weanlog fetch --raw -f jsonl           # include the full API record per food
weanlog foods                          # one row per food: first/last tried, count,
                                                # allergens, any reaction
weanlog foods --baby Sam -f csv -o tried.csv
```

`--since` / `--until` (YYYY-MM-DD) limit the window; the default is from the baby's date of
birth to today.

## Sync to a database

```bash
weanlog sync solids.db                                  # SQLite
weanlog sync postgresql://user@localhost/mydb           # PostgreSQL, schema "solids"
weanlog sync solids.db --days 3                         # fast incremental run
```

Tables: `babies`, `food_logs` (one row per logged food), `day_entries` (logged meals and day
notes, with the full record in `raw`). Each day that is read is mirrored exactly, so edits and
deletions made in the app are applied. A full sync walks every month since birth; `--days N`
re-reads only the last N days (good for an hourly cron job, with a full sync once a day).

## Output for scripts and agents

Data goes to stdout (or `-o`). Errors print one JSON object to stderr, for example
`{"ok": false, "error": "no valid session", "next": "run weanlog login ..."}`.

| Exit code | Meaning |
|---|---|
| 0 | OK |
| 2 | Usage error (bad date, unknown baby) |
| 3 | Authentication failed or no session |
| 4 | Service or network error (or the API changed) |

## How it works

The app is built with Expo/React Native on a [Convex](https://convex.dev/) backend at
`jupiter.solidstarts.com`. Convex exposes server functions over HTTPS, so the client needs no
websocket or app internals:

- **Sign-in** (Convex Auth): `POST /api/action` with `auth:signIn` and the `email-signin`
  provider returns a short-lived JWT and a rotating refresh token. Calling `auth:signIn` with
  the refresh token returns a new pair.
- **Data** (read-only queries, `POST /api/query`, bearer JWT):
  - `venus/v1/babies:listBabies`
  - `venus/v1/tracker:getTrackerMonthlySummary` (`babyId`, `yearMonth`): which days have
    foods, meals, notes or reactions
  - `venus/v1/tracker:getTrackerFeed` (`babyId`, `date`): that day's `foodLogs`, `mealLogs`
    and `notes`

Every call also sends a `clientId` (a random UUID per install, kept in the session file) and a
`locale`. Foods logged together as a meal share a `logId`; each food still has its own record
ID.

These details were worked out by watching the official app's traffic on a phone we own and by
reading the public solidstarts.com login page. If the service changes, please open an issue.

## Development

```bash
uv sync --all-extras
uv run ruff check .
uv run pytest -q          # offline tests with synthetic data
```

## License

MIT. weanlog is an independent project. "Solid Starts" is a trademark of its owner, used here only
to describe compatibility; no affiliation or endorsement is implied.
