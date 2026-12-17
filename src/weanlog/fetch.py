"""Walk the tracker and flatten it into plain records.

The tracker has no "list everything" query. For each month, ``getTrackerMonthlySummary``
says which days have entries; ``getTrackerFeed`` then returns one day's food logs, meal logs
and notes. Foods logged together (a meal's ingredients) share one ``log_id`` but each has its
own ``id``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .api import Client

DAY_FLAGS = ("hasFood", "hasMeal", "hasNote", "hasReaction")


@dataclass
class Baby:
    baby_id: str
    name: str | None
    dob: str | None


@dataclass
class FoodLog:
    id: str
    log_id: str | None
    baby_id: str
    date: str
    logged_at: str | None
    food_id: str | None
    food: str | None
    slug: str | None
    allergens: list[str] = field(default_factory=list)
    reactions: list[Any] = field(default_factory=list)
    notes: str | None = None
    try_again: bool | None = None
    is_allergy_report: bool | None = None
    is_favorite: bool | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def as_dict(self, include_raw: bool = False) -> dict[str, Any]:
        d = asdict(self)
        if not include_raw:
            d.pop("raw")
        return d


@dataclass
class DayEntry:
    """A logged meal (recipe) or a day note; the shape varies, so ``raw`` keeps everything."""

    kind: str  # "meal" or "note"
    id: str
    baby_id: str
    date: str
    logged_at: str | None
    title: str | None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def as_dict(self, include_raw: bool = False) -> dict[str, Any]:
        d = asdict(self)
        if not include_raw:
            d.pop("raw")
        return d


@dataclass
class DayResult:
    baby_id: str
    date: str
    foods: list[FoodLog]
    entries: list[DayEntry]


def _iso_ms(ms: Any) -> str | None:
    if ms in (None, ""):
        return None
    return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).isoformat()


def parse_baby(raw: dict[str, Any]) -> Baby:
    return Baby(raw["babyId"], raw.get("name"), raw.get("dob"))


def parse_feed(baby_id: str, day: str, feed: dict[str, Any]) -> DayResult:
    foods = []
    for f in feed.get("foodLogs") or []:
        foods.append(FoodLog(
            id=f.get("_id") or f"{f.get('logId')}:{f.get('foodId')}",
            log_id=f.get("logId"),
            baby_id=baby_id,
            date=f.get("calendarKey") or day,
            logged_at=_iso_ms(f.get("ts")),
            food_id=f.get("foodId"),
            food=f.get("title"),
            slug=f.get("slug"),
            allergens=[str(a) for a in f.get("allergens") or []],
            reactions=list(f.get("reactions") or []),
            notes=(f.get("notes") or "").strip() or None,
            try_again=f.get("tryAgain"),
            is_allergy_report=f.get("isAllergyReport"),
            is_favorite=f.get("isFavorite"),
            raw=f,
        ))
    entries = []
    for kind, key in (("meal", "mealLogs"), ("note", "notes")):
        for e in feed.get(key) or []:
            entries.append(DayEntry(
                kind=kind,
                id=str(e.get("_id") or e.get("logId") or e.get("id")),
                baby_id=baby_id,
                date=e.get("calendarKey") or day,
                logged_at=_iso_ms(e.get("ts")),
                title=e.get("title") or e.get("name") or (e.get("text") if kind == "note" else None),
                raw=e,
            ))
    return DayResult(baby_id, day, foods, entries)


def months_between(start: date, end: date) -> list[str]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def days_with_entries(client: Client, baby_id: str, start: date, end: date) -> list[str]:
    days = set()
    for ym in months_between(start, end):
        for key, flags in client.monthly_summary(baby_id, ym).items():
            if start.isoformat() <= key <= end.isoformat() and any(flags.get(k) for k in DAY_FLAGS):
                days.add(key)
    return sorted(days)


def default_start(baby: Baby, today: date) -> date:
    if baby.dob:
        try:
            return date.fromisoformat(baby.dob)
        except ValueError:
            pass
    return today - timedelta(days=730)


def walk(client: Client, babies: Iterable[Baby], start: date | None = None,
         end: date | None = None, extra_days: Callable[[str], Iterable[str]] | None = None,
         ) -> Iterator[DayResult]:
    """Yield one DayResult per day that has entries, oldest first, for each baby.

    ``extra_days(baby_id)`` can add days to re-read even if the app now shows nothing on them
    (a store uses it to notice entries deleted in the app).
    """
    # The app files days by the parent's local date, which can be ahead of UTC.
    today = datetime.now(timezone.utc).date() + timedelta(days=1)
    for baby in babies:
        lo = start or default_start(baby, today)
        hi = end or today
        days = set(days_with_entries(client, baby.baby_id, lo, hi))
        if extra_days:
            days.update(d for d in extra_days(baby.baby_id) if lo.isoformat() <= d <= hi.isoformat())
        for day in sorted(days):
            yield parse_feed(baby.baby_id, day, client.day_feed(baby.baby_id, day))


def foods_tried(foods: Iterable[FoodLog]) -> list[dict[str, Any]]:
    """Per-food summary: first and last time logged, count, allergens, any reaction."""
    by_food: dict[tuple[str, str | None], dict[str, Any]] = {}
    for f in foods:
        key = (f.baby_id, f.food_id or f.food)
        s = by_food.setdefault(key, {"baby_id": f.baby_id, "food": f.food, "slug": f.slug,
                                     "first_logged_at": f.logged_at, "last_logged_at": f.logged_at,
                                     "times_logged": 0, "allergens": set(), "any_reaction": False,
                                     "any_allergy_report": False})
        s["times_logged"] += 1
        if f.logged_at:
            if not s["first_logged_at"] or f.logged_at < s["first_logged_at"]:
                s["first_logged_at"] = f.logged_at
            if not s["last_logged_at"] or f.logged_at > s["last_logged_at"]:
                s["last_logged_at"] = f.logged_at
        s["allergens"].update(f.allergens)
        s["any_reaction"] = s["any_reaction"] or bool(f.reactions)
        s["any_allergy_report"] = s["any_allergy_report"] or bool(f.is_allergy_report)
    out = []
    for s in by_food.values():
        s["allergens"] = sorted(s["allergens"])
        out.append(s)
    return sorted(out, key=lambda s: s["first_logged_at"] or "")
