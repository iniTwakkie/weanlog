"""Offline tests with synthetic data: no network, no real account."""

from __future__ import annotations

import json
import sqlite3

import pytest

from weanlog import api, cli
from weanlog.fetch import foods_tried, months_between, parse_feed
from weanlog.store import SQLiteStore

BABY = "baby123"


def food(_id, log_id, title, ts, allergens=(), reactions=(), notes=None, day="2026-01-10"):
    return {"_id": _id, "logId": log_id, "foodId": f"f-{title}", "title": title,
            "slug": title.lower(), "ts": ts, "calendarKey": day, "allergens": list(allergens),
            "reactions": list(reactions), "notes": notes, "tryAgain": False,
            "isAllergyReport": False, "isFavorite": False}


FEED = {
    "foodLogs": [
        food("a1", "L1", "Egg", 1768042800000.0, allergens=["Egg"], notes="  first egg "),
        food("a2", "L2", "Beef", 1768046400000.0),
        food("a3", "L2", "Onion", 1768046400000.0),  # same meal log, own record id
    ],
    "mealLogs": [{"_id": "m1", "logId": "L2", "title": "Bolognese", "ts": 1768046400000.0,
                  "calendarKey": "2026-01-10"}],
    "notes": [],
}


def test_parse_feed_flattens_and_keeps_shared_log_ids():
    day = parse_feed(BABY, "2026-01-10", FEED)
    assert [f.food for f in day.foods] == ["Egg", "Beef", "Onion"]
    assert day.foods[0].notes == "first egg"
    assert day.foods[0].logged_at.startswith("2026-01-10T11:00")
    assert {f.log_id for f in day.foods[1:]} == {"L2"}
    assert len({f.id for f in day.foods}) == 3
    assert day.entries[0].kind == "meal" and day.entries[0].title == "Bolognese"


def test_foods_tried_summary():
    later = dict(FEED, foodLogs=[food("b1", "L9", "Egg", 1768215600000.0, allergens=["Egg"],
                                      reactions=["rash"], day="2026-01-12")])
    foods = parse_feed(BABY, "2026-01-10", FEED).foods + parse_feed(BABY, "2026-01-12", later).foods
    egg = next(s for s in foods_tried(foods) if s["food"] == "Egg")
    assert egg["times_logged"] == 2
    assert egg["allergens"] == ["Egg"]
    assert egg["any_reaction"] is True
    assert egg["first_logged_at"] < egg["last_logged_at"]


def test_months_between_crosses_year():
    from datetime import date
    assert months_between(date(2025, 11, 20), date(2026, 2, 1)) == [
        "2025-11", "2025-12", "2026-01", "2026-02"]


def test_sqlite_mirror_is_idempotent_and_applies_deletions(tmp_path):
    store = SQLiteStore(str(tmp_path / "s.db"))
    day = parse_feed(BABY, "2026-01-10", FEED)
    assert store.mirror([day]) == {"inserted": 4, "updated": 0, "deleted": 0, "days": 1}
    store.counts = dict.fromkeys(store.counts, 0)
    assert store.mirror([day])["inserted"] == 0  # unchanged: nothing rewritten
    # Onion deleted in the app, Egg edited
    edited = dict(FEED, foodLogs=[food("a1", "L1", "Egg", 1768042800000.0, notes="loved it"),
                                  FEED["foodLogs"][1]])
    store.counts = dict.fromkeys(store.counts, 0)
    counts = store.mirror([parse_feed(BABY, "2026-01-10", edited)])
    assert counts["updated"] == 1 and counts["deleted"] == 1
    conn = sqlite3.connect(str(tmp_path / "s.db"))
    rows = dict(conn.execute("SELECT food, notes FROM food_logs").fetchall())
    assert rows == {"Egg": "loved it", "Beef": None}
    assert store.known_days(BABY) == ["2026-01-10"]


def test_client_refuses_anything_but_read_queries():
    c = api.Client("cid")
    with pytest.raises(ValueError):
        c.query("tracker:saveFoodLogWithAchievements")
    with pytest.raises(ValueError):
        c._post("mutation", "tracker:deleteFoodLog", {}, auth=False)
    assert all(not q.split(":")[1].startswith(("save", "delete", "update", "add"))
               for q in api.READ_QUERIES)


def test_sign_in_uses_email_signin_provider(monkeypatch):
    seen = {}

    def fake_post(self, kind, path, args, auth):
        seen.update(kind=kind, path=path, args=args)
        return {"tokens": {"token": "jwt", "refreshToken": "r1"}}

    monkeypatch.setattr(api.Client, "_post", fake_post)
    tokens = api.Client("cid").sign_in("a@example.com", "pw")
    assert tokens.refresh_token == "r1"
    assert seen["kind"] == "action" and seen["path"] == "auth:signIn"
    assert seen["args"]["provider"] == "email-signin"
    assert seen["args"]["params"] == {"clientId": "cid", "email": "a@example.com", "password": "pw"}


def test_cli_reports_missing_session_as_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("WEANLOG_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("WEANLOG_EMAIL", raising=False)
    monkeypatch.delenv("WEANLOG_PASSWORD", raising=False)
    assert cli.main(["babies"]) == cli.EXIT_AUTH
    err = json.loads(capsys.readouterr().err)
    assert err["ok"] is False and "login" in err["next"]


def test_render_csv_and_table():
    rows = [f.as_dict() for f in parse_feed(BABY, "2026-01-10", FEED).foods]
    out = cli.render(rows, cli.FOOD_COLUMNS, "csv").splitlines()
    assert out[0].startswith("date,logged_at,food,allergens")
    assert "Egg" in out[1]
    assert "Egg" in cli.render(rows, cli.FOOD_COLUMNS, "table")


def test_client_spaces_requests(monkeypatch):
    clock = {"now": 100.0}
    sleeps = []
    monkeypatch.setattr(api.time, "monotonic", lambda: clock["now"])
    def fake_sleep(s):
        sleeps.append(s)
        clock["now"] += s

    monkeypatch.setattr(api.time, "sleep", fake_sleep)

    class Resp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return b'{"status": "success", "value": []}'

    monkeypatch.setattr(api.urllib.request, "urlopen", lambda req, timeout: Resp())
    c = api.Client("cid", min_interval=0)  # cannot go below the floor
    c.tokens = api.Tokens(token="t", refresh_token="r")
    c.babies()
    clock["now"] += 0.25
    c.babies()
    assert c.min_interval == api.MIN_INTERVAL
    assert sleeps == [api.MIN_INTERVAL - 0.25]
