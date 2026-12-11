"""Feature switches: one list in `FEATURES_OFF`, read the same way by every service (mib-infra#107).

A feature outside the agreed scope is switched off from configuration, with its code
left in place and no release needed. The value is a comma-separated list of names
(empty means everything on); `mib-infra` defines it once and passes it to each
service that serves or guards a feature, so the UI and the API cannot disagree.

**Names are dotted by surface:** `admin.<feature>` and `user.<feature>`. `FEATURES`
is the fixed list. A name outside it is an error at start (`parse_features_off`), so
a typo cannot leave a feature on by accident. The same list is documented in
`mib-infra/docs/feature-flags.md`; change both together.

**This is a global kill switch, not an entitlement.** Whether a plan may use a
capability (`regulations.compile_compare`, `ai.summary`) is `require_capability`'s
question and is unchanged.

**What a switched-off route answers:** a 404 in the standard envelope, the same as
a route that does not exist. For an `admin.*` feature only the write routes carry
the dependency: the reads other parts of the system consume stay on, so "off"
means "cannot be edited from the admin", never "not running". A `user.*` feature
is refused for every method.

**Switched live, from a table** (mib-shared#60): `mib-identity` keeps the switches in
`identity.feature_flags`, changed with SQL and no restart. `FeatureSwitches` is how a
service reads them: the names a loader reports off, cached for a few seconds, joined
with `FEATURES_OFF`, which stays a force-off. A failed load keeps the last answer; with
no answer yet every feature is off (fail closed, the owner's decision), so an
out-of-scope feature never shows while the switches are unknown.
"""
from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from fastapi import HTTPException, status

from mib_shared.auth import service_call_headers
from mib_shared.telemetry import get_logger

logger = get_logger(__name__)

ADMIN_FEATURES = frozenset(
    {
        "admin.content",
        "admin.plans",
        "admin.limits",
        "admin.tax",
        "admin.maintenance",
        "admin.ingestion",
        "admin.administrators",
        "admin.lms",
    }
)
USER_FEATURES = frozenset(
    {
        "user.ai_chat",
        "user.ai_summary",
        "user.semantic_search",
        "user.decisions",
        "user.decisions_pk",
        "user.treaties",
        "user.rates",
        "user.interest_calculator",
        "user.tax_calendar",
        "user.lms",
        "user.pricing",
        "user.signup",
        "user.reading_pdf",
        "user.translate",
    }
)
FEATURES = ADMIN_FEATURES | USER_FEATURES


class UnknownFeatureError(ValueError):
    """A name outside `FEATURES`. A `ValueError`, so a settings validator reports it at start."""


def parse_features_off(raw: str | Iterable[str] | None) -> frozenset[str]:
    """The set of switched-off features in a `FEATURES_OFF` value.

    Names are trimmed, blanks and repeats are ignored, and an empty or missing value
    is an empty set. Raises `UnknownFeatureError` naming every unknown entry, so a
    service whose settings parse this fails at start with a message that says what
    to fix.
    """
    if raw is None:
        return frozenset()
    names = raw.split(",") if isinstance(raw, str) else raw
    wanted = {name.strip() for name in names if name.strip()}
    unknown = sorted(wanted - FEATURES)
    if unknown:
        raise UnknownFeatureError(
            f"FEATURES_OFF names unknown feature(s): {', '.join(unknown)}. "
            f"Valid names: {', '.join(sorted(FEATURES))}."
        )
    return frozenset(wanted)


def feature_enabled(name: str, features_off: frozenset[str]) -> bool:
    """Whether `name` is on. A name outside `FEATURES` is a programming error, not an answer."""
    _known(name)
    return name not in features_off


class FeaturesUnavailable(RuntimeError):
    """A loader could not say which features are off; `FeatureSwitches` keeps its last answer."""


Loader = Callable[[], Awaitable[Iterable[str]]]


class FeatureSwitches:
    """The switched-off features now: a loader's answer, cached, joined with a force-off set.

    `force_off` is the service's `FEATURES_OFF`, always off whatever the loader says. The
    loader returns the names switched off at the source (raising on failure) and is called
    at most once per `cache_seconds`; concurrent callers on an expired cache share one call.
    A failed load keeps the previous answer and is tried again after the same interval, not
    per request. Until a load has succeeded every feature is off. A loaded name outside
    `FEATURES` is dropped and logged, so a row left behind by a retired name changes nothing.
    """

    def __init__(
        self,
        *,
        loader: Loader,
        force_off: frozenset[str] = frozenset(),
        cache_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        unknown = sorted(set(force_off) - FEATURES)
        if unknown:
            raise UnknownFeatureError(f"force_off names unknown feature(s): {', '.join(unknown)}.")
        self._loader = loader
        self._force_off = frozenset(force_off)
        self._cache_seconds = cache_seconds
        self._clock = clock
        self._loaded: frozenset[str] | None = None
        self._attempted_at: float | None = None
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    async def off(self) -> frozenset[str]:
        """The features off now. Never raises; see the class docstring for a failing loader."""
        if self._due():
            async with self._loop_lock():
                if self._due():
                    await self._load()
        if self._loaded is None:
            return FEATURES
        return self._loaded | self._force_off

    def reset(self) -> None:
        """Forget the loaded answer, so the next `off()` loads again. For tests."""
        self._loaded = None
        self._attempted_at = None

    def _due(self) -> bool:
        return (
            self._attempted_at is None
            or self._clock() - self._attempted_at >= self._cache_seconds
        )

    def _loop_lock(self) -> asyncio.Lock:
        """One lock per running loop: an `asyncio.Lock` used on a second loop raises."""
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock, self._lock_loop = asyncio.Lock(), loop
        return self._lock

    async def _load(self) -> None:
        """Stamp the attempt only once it has finished, so callers waiting on the lock see it."""
        try:
            names = {str(name) for name in await self._loader()}
        except Exception as exc:
            logger.warning(
                "features_unavailable",
                known=self._loaded is not None,
                error=type(exc).__name__,
            )
            return
        finally:
            self._attempted_at = self._clock()
        unknown = sorted(names - FEATURES)
        if unknown:
            logger.warning("feature_unknown", features=unknown)
        self._loaded = frozenset(names & FEATURES)


OffSource = (
    Callable[[], frozenset[str]] | Callable[[], Awaitable[frozenset[str]]] | FeatureSwitches
)


def http_features_loader(
    client: Any, service_name: str, *, path: str = "/internal/v1/features"
) -> Loader:
    """A loader for `FeatureSwitches` that asks `mib-identity` (`GET /internal/v1/features`).

    `client` is the service's `TracedAsyncClient` on identity; the call carries the service
    credential. Anything but a 200 with `{"off": [<str>, ...]}` raises `FeaturesUnavailable`.
    """

    async def load() -> Iterable[str]:
        response = await client.get(
            path,
            headers=service_call_headers(service_name),
            fallback=lambda cause: None,
        )
        if response is None or response.status_code != 200:
            raise FeaturesUnavailable(f"status {getattr(response, 'status_code', None)}")
        try:
            names = response.json().get("off")
        except (ValueError, AttributeError) as exc:
            raise FeaturesUnavailable("malformed body") from exc
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise FeaturesUnavailable("malformed body")
        return names

    return load


async def _current_off(features_off: OffSource) -> frozenset[str]:
    if isinstance(features_off, FeatureSwitches):
        return await features_off.off()
    result = features_off()
    if inspect.isawaitable(result):
        result = await result
    return result


def require_feature(name: str, features_off: OffSource):
    """FastAPI dependency: 404 while `name` is switched off, a no-op otherwise.

    `features_off` is read per request rather than captured: a `FeatureSwitches`, or a
    callable returning the off set (synchronously, or as an awaitable), so a service passes
    its switches or settings accessor and a test can change the answer. Add it to a route with
    `dependencies=[Depends(require_feature("admin.tax", ...))]`, or to a router.
    A misspelt `name` raises here, when the route is declared, never at the first request.
    """
    _known(name)

    async def _dependency() -> None:
        """404, the same as a missing route; only the log line says which switch is off."""
        if name in await _current_off(features_off):
            logger.info("feature_disabled", feature=name)
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")

    return _dependency


def _known(name: str) -> None:
    if name not in FEATURES:
        raise UnknownFeatureError(f"{name!r} is not in mib_shared.features.FEATURES.")


__all__ = [
    "ADMIN_FEATURES",
    "FEATURES",
    "FeatureSwitches",
    "FeaturesUnavailable",
    "USER_FEATURES",
    "UnknownFeatureError",
    "feature_enabled",
    "http_features_loader",
    "parse_features_off",
    "require_feature",
]
