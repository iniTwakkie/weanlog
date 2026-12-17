"""Read-only client for the Solid Starts app's Convex backend.

The Solid Starts iOS/Android app keeps its data in a Convex deployment at
``jupiter.solidstarts.com``. Convex exposes every server function over plain HTTPS:

* ``POST /api/query``  - read-only queries (this client uses only these)
* ``POST /api/action`` - actions; used here **only** for ``auth:signIn``

The client deliberately has no way to call mutations, so it can never add, edit or delete
anything in your account.

Authentication is Convex Auth. Password sign-in goes through the site's ``email-signin``
provider (the generic ``password`` provider is rejected). Sign-in returns a short-lived JWT
(``token``) and a rotating ``refreshToken``; calling ``auth:signIn`` with the refresh token
returns a fresh pair.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any

from . import __version__

DEFAULT_BASE_URL = "https://jupiter.solidstarts.com/api"
DEFAULT_LOCALE = "en-US"
FUNCTION_PREFIX = "venus/v1/"
TIMEOUT = 30.0
# Minimum gap between requests, to stay gentle on a service we use unofficially.
MIN_INTERVAL = 1.0

# The only server functions this client calls. Everything is a query except sign-in.
READ_QUERIES = frozenset({
    "babies:listBabies",
    "tracker:getTrackerMonthlySummary",
    "tracker:getTrackerFeed",
    "tracker:getFavorites",
    "tracker:getTryLater",
    "foods:getFoodStatuses",
})


class ServiceError(RuntimeError):
    """The service answered with an error, or could not be reached."""


class AuthError(ServiceError):
    """Sign-in or session refresh was refused."""


@dataclass
class Tokens:
    token: str
    refresh_token: str


def new_client_id() -> str:
    """A random client ID; the app sends one per install."""
    return str(uuid.uuid4())


class Client:
    """Signs in and runs read-only Convex queries.

    ``client_id`` identifies this install to the service (any stable UUID). Persist it with
    the session so repeated runs look like one device.
    """

    def __init__(self, client_id: str, *, base_url: str = DEFAULT_BASE_URL,
                 locale: str = DEFAULT_LOCALE, timeout: float = TIMEOUT,
                 min_interval: float = MIN_INTERVAL) -> None:
        self.client_id = client_id
        self.min_interval = max(min_interval, MIN_INTERVAL)
        self._last_request = 0.0
        self.base_url = base_url.rstrip("/")
        self.locale = locale
        self.timeout = timeout
        self.tokens: Tokens | None = None

    # -- transport ---------------------------------------------------------------------

    def _post(self, kind: str, path: str, args: dict[str, Any], auth: bool) -> Any:
        if kind not in ("query", "action"):
            raise ValueError("only queries and sign-in actions are allowed")
        headers = {"Content-Type": "application/json",
                   "User-Agent": f"weanlog/{__version__}"}
        if auth:
            if not self.tokens:
                raise AuthError("not signed in")
            headers["Authorization"] = f"Bearer {self.tokens.token}"
        body = json.dumps({"path": path, "args": args, "format": "json"}).encode()
        wait = self._last_request + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()
        req = urllib.request.Request(f"{self.base_url}/{kind}", data=body, headers=headers,
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise ServiceError(f"{path}: HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ServiceError(f"{path}: {exc}") from exc
        if payload.get("status") != "success":
            raise ServiceError(f"{path}: {payload.get('errorData') or payload.get('errorMessage')}")
        return payload.get("value")

    # -- auth --------------------------------------------------------------------------

    def _take_tokens(self, value: Any) -> Tokens:
        tokens = (value or {}).get("tokens") if isinstance(value, dict) else None
        if not tokens or not tokens.get("token") or not tokens.get("refreshToken"):
            raise AuthError("sign-in returned no session (wrong email or password?)")
        self.tokens = Tokens(tokens["token"], tokens["refreshToken"])
        return self.tokens

    def sign_in(self, email: str, password: str) -> Tokens:
        """Email and password sign-in (the account needs a password set in the app)."""
        try:
            value = self._post("action", "auth:signIn", {
                "provider": "email-signin",
                "params": {"clientId": self.client_id, "email": email, "password": password},
            }, auth=False)
        except ServiceError as exc:
            raise AuthError(str(exc)) from exc
        return self._take_tokens(value)

    def refresh(self, refresh_token: str) -> Tokens:
        """Swap a refresh token for a new session. The old refresh token stops working."""
        try:
            value = self._post("action", "auth:signIn", {"refreshToken": refresh_token}, auth=False)
        except ServiceError as exc:
            raise AuthError(str(exc)) from exc
        return self._take_tokens(value)

    # -- read-only queries ------------------------------------------------------------

    def query(self, name: str, **args: Any) -> Any:
        if name not in READ_QUERIES:
            raise ValueError(f"{name} is not an allowed read-only query")
        return self._post("query", FUNCTION_PREFIX + name,
                          {"clientId": self.client_id, "locale": self.locale, **args}, auth=True)

    def babies(self) -> list[dict[str, Any]]:
        return self.query("babies:listBabies") or []

    def monthly_summary(self, baby_id: str, year_month: str) -> dict[str, dict[str, bool]]:
        """Days in a month (``YYYY-MM``) and whether each has food, meals, notes, reactions."""
        return self.query("tracker:getTrackerMonthlySummary", babyId=baby_id,
                          yearMonth=year_month) or {}

    def day_feed(self, baby_id: str, day: str) -> dict[str, Any]:
        """One day's ``foodLogs``, ``mealLogs`` and ``notes`` (``day`` is ``YYYY-MM-DD``)."""
        return self.query("tracker:getTrackerFeed", babyId=baby_id, date=day) or {}

    def favorites(self, baby_id: str) -> dict[str, Any]:
        return self.query("tracker:getFavorites", babyId=baby_id) or {}

    def try_later(self, baby_id: str) -> dict[str, Any]:
        return self.query("tracker:getTryLater", babyId=baby_id) or {}
