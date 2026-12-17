"""weanlog command line.

Built to be driven by scripts and AI agents as well as people: data goes to stdout (or
``-o``), and failures print one JSON object to stderr with ``error`` and ``next`` keys.

Exit codes: 0 ok, 2 usage, 3 authentication, 4 service/network error.
"""

from __future__ import annotations

import argparse
import csv
import getpass
import io
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import __version__, config
from .api import AuthError, Client, ServiceError, new_client_id
from .fetch import Baby, FoodLog, foods_tried, parse_baby, walk
from .store import open_store

EXIT_USAGE, EXIT_AUTH, EXIT_SERVICE = 2, 3, 4

FOOD_COLUMNS = ["date", "logged_at", "food", "allergens", "reactions", "notes", "try_again",
                "is_allergy_report", "is_favorite", "log_id", "id", "food_id", "slug", "baby_id"]
TRIED_COLUMNS = ["food", "first_logged_at", "last_logged_at", "times_logged", "allergens",
                 "any_reaction", "any_allergy_report", "slug", "baby_id"]


class CliError(Exception):
    def __init__(self, message: str, code: int, next_step: str) -> None:
        super().__init__(message)
        self.code = code
        self.next_step = next_step


# -- session ---------------------------------------------------------------------------

def signed_in_client() -> Client:
    """Refresh the saved session, or sign in from WEANLOG_EMAIL/WEANLOG_PASSWORD."""
    session = config.load_session()
    client = Client(session.get("client_id") or new_client_id())
    refresh = session.get("refresh_token")
    if refresh:
        try:
            tokens = client.refresh(refresh)
            config.save_session({**session, "client_id": client.client_id,
                                 "refresh_token": tokens.refresh_token,
                                 "refreshed_at": datetime.now(timezone.utc).isoformat()})
            return client
        except AuthError:
            pass  # fall through to a password sign-in if one is configured
    email = os.environ.get("WEANLOG_EMAIL") or session.get("email")
    password = os.environ.get("WEANLOG_PASSWORD")
    if email and password:
        tokens = client.sign_in(email, password)
        config.save_session({"client_id": client.client_id, "email": email,
                             "refresh_token": tokens.refresh_token,
                             "refreshed_at": datetime.now(timezone.utc).isoformat()})
        return client
    raise CliError("no valid session", EXIT_AUTH,
                   "run `weanlog login` (or set WEANLOG_EMAIL and WEANLOG_PASSWORD)")


def pick_babies(client: Client, name: str | None) -> tuple[list[Baby], dict[str, dict[str, Any]]]:
    raws = client.babies()
    babies = [parse_baby(r) for r in raws]
    if name:
        babies = [b for b in babies if (b.name or "").lower() == name.lower()]
        if not babies:
            raise CliError(f"no baby named {name!r}", EXIT_USAGE, "run `weanlog babies`")
    return babies, {r["babyId"]: r for r in raws}


def parse_day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CliError(f"bad date {value!r}", EXIT_USAGE, "use YYYY-MM-DD") from exc


# -- output ----------------------------------------------------------------------------

def render(rows: list[dict[str, Any]], columns: list[str], fmt: str) -> str:
    if fmt == "json":
        return json.dumps(rows, indent=2, ensure_ascii=False) + "\n"
    if fmt == "jsonl":
        return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    flat = [{c: (", ".join(map(str, v)) if isinstance(v, list) and c == "allergens"
                 else json.dumps(v) if isinstance(v, (list, dict))
                 else v) for c, v in ((c, r.get(c)) for c in columns)} for r in rows]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=columns)
        w.writeheader()
        w.writerows(flat)
        return buf.getvalue()
    # table: a compact view of the first few columns
    shown = columns[:6]
    widths = {c: min(28, max([len(c)] + [len(str(r[c] or "")) for r in flat])) for c in shown}
    lines = ["  ".join(c.ljust(widths[c]) for c in shown)]
    for r in flat:
        lines.append("  ".join(str(r[c] or "")[:widths[c]].ljust(widths[c]) for c in shown))
    return "\n".join(lines) + "\n"


def write_out(text: str, out: str | None) -> None:
    if out:
        Path(out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def guess_format(fmt: str | None, out: str | None, default: str) -> str:
    if fmt:
        return fmt
    if out:
        suffix = Path(out).suffix.lower().lstrip(".")
        if suffix in ("json", "jsonl", "csv"):
            return suffix
    return default


# -- commands --------------------------------------------------------------------------

def cmd_login(args: argparse.Namespace) -> dict[str, Any]:
    email = args.email or os.environ.get("WEANLOG_EMAIL") or input("Solid Starts email: ").strip()
    password = os.environ.get("WEANLOG_PASSWORD") or getpass.getpass("Password: ")
    session = config.load_session()
    client = Client(session.get("client_id") or new_client_id())
    tokens = client.sign_in(email, password)
    path = config.save_session({"client_id": client.client_id, "email": email,
                                "refresh_token": tokens.refresh_token,
                                "refreshed_at": datetime.now(timezone.utc).isoformat()})
    babies = [parse_baby(b).name for b in client.babies()]
    return {"ok": True, "session": str(path), "babies": babies}


def cmd_logout(_: argparse.Namespace) -> dict[str, Any]:
    return {"ok": True, "removed": config.clear_session()}


def cmd_babies(_: argparse.Namespace) -> list[dict[str, Any]]:
    client = signed_in_client()
    return [vars(parse_baby(b)) for b in client.babies()]


def _collect(args: argparse.Namespace) -> list[FoodLog]:
    client = signed_in_client()
    babies, _ = pick_babies(client, args.baby)
    start, end = parse_day(args.since), parse_day(args.until)
    if args.days:
        start = datetime.now(timezone.utc).date() - timedelta(days=args.days - 1)
    foods: list[FoodLog] = []
    for day in walk(client, babies, start, end):
        foods.extend(day.foods)
    return foods


def cmd_fetch(args: argparse.Namespace) -> None:
    foods = _collect(args)
    fmt = guess_format(args.format, args.output, "table")
    rows = [f.as_dict(include_raw=args.raw) for f in sorted(foods, key=lambda f: f.logged_at or "")]
    write_out(render(rows, FOOD_COLUMNS + (["raw"] if args.raw else []), fmt), args.output)


def cmd_foods(args: argparse.Namespace) -> None:
    fmt = guess_format(args.format, args.output, "table")
    write_out(render(foods_tried(_collect(args)), TRIED_COLUMNS, fmt), args.output)


def cmd_sync(args: argparse.Namespace) -> dict[str, Any]:
    client = signed_in_client()
    babies, raws = pick_babies(client, args.baby)
    store = open_store(args.target, args.schema)
    try:
        start = parse_day(args.since)
        if args.days:
            start = datetime.now(timezone.utc).date() - timedelta(days=args.days - 1)
        for b in babies:
            store.upsert_baby(b, raws[b.baby_id])
        counts = store.mirror(walk(client, babies, start, None, extra_days=store.known_days))
    finally:
        store.close()
    return {"ok": True, "babies": [b.name for b in babies], **counts}


# -- entry point -----------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="weanlog", description=(
        "Unofficial, read-only exporter for the Solid Starts baby food tracker."))
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("login", help="sign in with email and password; saves a session")
    s.add_argument("--email")
    s.set_defaults(func=cmd_login)
    sub.add_parser("logout", help="delete the saved session").set_defaults(func=cmd_logout)
    sub.add_parser("babies", help="list baby profiles (JSON)").set_defaults(func=cmd_babies)

    def add_window(s: argparse.ArgumentParser) -> None:
        s.add_argument("--baby", help="baby name (default: all)")
        s.add_argument("--since", help="first day, YYYY-MM-DD (default: date of birth)")
        s.add_argument("--until", help="last day, YYYY-MM-DD (default: today)")
        s.add_argument("--days", type=int, help="only the last N days")

    for name, func, help_ in (("fetch", cmd_fetch, "every logged food"),
                              ("foods", cmd_foods, "one row per food: first/last tried, count, "
                                                    "allergens, reactions")):
        s = sub.add_parser(name, help=help_)
        add_window(s)
        s.add_argument("--format", "-f", choices=["table", "json", "jsonl", "csv"])
        s.add_argument("--output", "-o", help="write to a file (format from its suffix)")
        if name == "fetch":
            s.add_argument("--raw", action="store_true", help="include the full API record")
        s.set_defaults(func=func)

    s = sub.add_parser("sync", help="mirror into SQLite (path) or PostgreSQL (postgresql://...)")
    s.add_argument("target", help="e.g. solids.db or postgresql://user@host/db")
    s.add_argument("--schema", default="solids", help="PostgreSQL schema (default: solids)")
    s.add_argument("--baby")
    s.add_argument("--since", help="first day to re-read, YYYY-MM-DD (default: date of birth)")
    s.add_argument("--days", type=int, help="only re-read the last N days (fast incremental run)")
    s.set_defaults(func=cmd_sync)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.func(args)
    except CliError as exc:
        err = {"ok": False, "error": str(exc), "next": exc.next_step}
        code = exc.code
    except AuthError as exc:
        err = {"ok": False, "error": str(exc), "next": "check the email and password, then run "
               "`weanlog login` (the account needs a password set in the app)"}
        code = EXIT_AUTH
    except ServiceError as exc:
        err = {"ok": False, "error": str(exc), "next": "retry later; if it persists the "
               "unofficial API may have changed"}
        code = EXIT_SERVICE
    except KeyboardInterrupt:
        return 130
    else:
        if result is not None:
            sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        return 0
    sys.stderr.write(json.dumps(err) + "\n")
    return code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
