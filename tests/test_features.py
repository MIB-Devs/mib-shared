"""Feature switches (mib-infra#107) and their live source (mib-shared#60)."""
import asyncio

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from mib_shared import install_error_handlers
from mib_shared.features import (
    ADMIN_FEATURES,
    FEATURES,
    USER_FEATURES,
    FeaturesUnavailable,
    FeatureSwitches,
    UnknownFeatureError,
    feature_enabled,
    http_features_loader,
    parse_features_off,
    require_feature,
)
from mib_shared.http_client import RetryPolicy, TracedAsyncClient


def test_every_name_is_dotted_by_surface():
    assert ADMIN_FEATURES and USER_FEATURES
    assert all(n.startswith("admin.") for n in ADMIN_FEATURES)
    assert all(n.startswith("user.") for n in USER_FEATURES)
    assert FEATURES == ADMIN_FEATURES | USER_FEATURES


@pytest.mark.parametrize("raw", [None, "", "  ", " , ,"])
def test_empty_means_everything_on(raw):
    assert parse_features_off(raw) == frozenset()


def test_names_are_trimmed_and_deduplicated():
    parsed = parse_features_off(" admin.tax , user.signup,admin.tax,")
    assert parsed == {"admin.tax", "user.signup"}


def test_an_iterable_is_read_like_the_string():
    assert parse_features_off(["admin.tax", " user.signup "]) == {"admin.tax", "user.signup"}


def test_unknown_names_fail_and_are_all_named():
    with pytest.raises(UnknownFeatureError) as raised:
        parse_features_off("admin.tax,admin.taxx,user.chat")
    message = str(raised.value)
    assert "admin.taxx" in message and "user.chat" in message
    assert "user.ai_chat" in message


def test_the_surface_prefix_alone_is_not_a_name():
    with pytest.raises(UnknownFeatureError):
        parse_features_off("admin")


def test_feature_enabled():
    off = frozenset({"admin.tax"})
    assert not feature_enabled("admin.tax", off)
    assert feature_enabled("admin.plans", off)


def test_feature_enabled_rejects_a_misspelt_name():
    with pytest.raises(UnknownFeatureError):
        feature_enabled("admin.taxx", frozenset())


def test_require_feature_rejects_a_misspelt_name_when_declared():
    with pytest.raises(UnknownFeatureError):
        require_feature("admin.taxx", lambda: frozenset())


def _app(off: dict[str, frozenset[str]]) -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    switch = require_feature("admin.tax", lambda: off["now"])

    @app.post("/admin/tax/ppn", dependencies=[Depends(switch)])
    async def write() -> dict:
        return {"saved": True}

    @app.get("/internal/tax/ppn")
    async def read() -> dict:
        return {"rate": "11"}

    return app


def test_a_switched_off_route_answers_404_in_the_envelope():
    client = TestClient(_app({"now": frozenset({"admin.tax"})}))
    response = client.post("/admin/tax/ppn")
    assert response.status_code == 404
    assert response.json()["error_code"] == "not_found"


def test_the_route_is_untouched_while_on():
    client = TestClient(_app({"now": frozenset()}))
    assert client.post("/admin/tax/ppn").json() == {"saved": True}


def test_another_feature_off_leaves_the_route_on():
    client = TestClient(_app({"now": frozenset({"admin.plans"})}))
    assert client.post("/admin/tax/ppn").status_code == 200


def test_an_unguarded_read_stays_on_while_the_write_is_off():
    client = TestClient(_app({"now": frozenset({"admin.tax"})}))
    assert client.get("/internal/tax/ppn").json() == {"rate": "11"}


def test_the_setting_is_read_per_request():
    state = {"now": frozenset()}
    client = TestClient(_app(state))
    assert client.post("/admin/tax/ppn").status_code == 200
    state["now"] = frozenset({"admin.tax"})
    assert client.post("/admin/tax/ppn").status_code == 404


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Loader:
    """Answers with `self.off`, or raises while `self.fail`; counts its calls."""

    def __init__(self, off=()) -> None:
        self.off = list(off)
        self.fail = False
        self.calls = 0

    async def __call__(self):
        self.calls += 1
        await asyncio.sleep(0)
        if self.fail:
            raise FeaturesUnavailable("down")
        return list(self.off)


def _switches(loader, *, force_off=frozenset(), clock=None):
    return FeatureSwitches(
        loader=loader, force_off=force_off, cache_seconds=30, clock=clock or _Clock()
    )


def test_switches_join_the_loaded_names_with_the_force_off():
    switches = _switches(_Loader(["user.pricing"]), force_off=frozenset({"user.signup"}))
    assert asyncio.run(switches.off()) == {"user.pricing", "user.signup"}


def test_a_force_off_name_stays_off_whatever_the_loader_says():
    switches = _switches(_Loader([]), force_off=frozenset({"user.signup"}))
    assert "user.signup" in asyncio.run(switches.off())


def test_the_answer_is_cached_for_the_lifetime_then_loaded_again():
    clock, loader = _Clock(), _Loader(["user.pricing"])
    switches = _switches(loader, clock=clock)

    async def scenario():
        await switches.off()
        clock.now = 29.9
        await switches.off()
        assert loader.calls == 1
        loader.off = []
        clock.now = 30.0
        assert await switches.off() == frozenset()
        assert loader.calls == 2

    asyncio.run(scenario())


def test_concurrent_callers_on_an_expired_cache_share_one_load():
    loader = _Loader(["user.pricing"])
    switches = _switches(loader)

    async def scenario():
        answers = await asyncio.gather(*(switches.off() for _ in range(10)))
        assert all(a == {"user.pricing"} for a in answers)

    asyncio.run(scenario())
    assert loader.calls == 1


def test_a_failed_load_keeps_the_last_answer_and_waits_the_lifetime(capsys):
    clock, loader = _Clock(), _Loader(["user.pricing"])
    switches = _switches(loader, clock=clock)

    async def scenario():
        await switches.off()
        loader.fail = True
        clock.now = 30
        assert await switches.off() == {"user.pricing"}
        clock.now = 45
        assert await switches.off() == {"user.pricing"}
        assert loader.calls == 2

    asyncio.run(scenario())
    assert "features_unavailable" in capsys.readouterr().out


def test_with_nothing_loaded_every_feature_is_off():
    loader = _Loader()
    loader.fail = True
    assert asyncio.run(_switches(loader).off()) == FEATURES


def test_an_unknown_loaded_name_is_dropped_and_logged(capsys):
    switches = _switches(_Loader(["user.retired", "user.pricing"]))
    assert asyncio.run(switches.off()) == {"user.pricing"}
    assert "feature_unknown" in capsys.readouterr().out


def test_an_unknown_force_off_name_fails_at_construction():
    with pytest.raises(UnknownFeatureError):
        _switches(_Loader(), force_off=frozenset({"user.chat"}))


def _identity(handler) -> TracedAsyncClient:
    return TracedAsyncClient(
        "http://identity", transport=httpx.MockTransport(handler), retry=RetryPolicy(attempts=1)
    )


def test_the_http_loader_sends_the_credential_and_reads_off(monkeypatch):
    monkeypatch.setenv("MIB_SERVICE_TOKEN", "t0k")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["caller"] = request.headers.get("x-mib-service")
        seen["token"] = request.headers.get("x-mib-service-token")
        return httpx.Response(200, json={"off": ["user.pricing"]})

    load = http_features_loader(_identity(handler), "mib-regulations")
    assert list(asyncio.run(load())) == ["user.pricing"]
    assert seen == {"path": "/internal/v1/features", "caller": "mib-regulations", "token": "t0k"}


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403, json={"error_code": "forbidden"}),
        httpx.Response(503),
        httpx.Response(200, json={"off": "user.pricing"}),
        httpx.Response(200, json={"off": [1]}),
        httpx.Response(200, json=["user.pricing"]),
        httpx.Response(200, content=b"not json"),
    ],
)
def test_the_http_loader_raises_on_anything_but_a_valid_answer(response):
    load = http_features_loader(_identity(lambda request: response), "mib-ai")
    with pytest.raises(FeaturesUnavailable):
        asyncio.run(load())


def test_the_http_loader_raises_when_identity_is_unreachable():
    def handler(request):
        raise httpx.ConnectError("refused")

    load = http_features_loader(_identity(handler), "mib-ai")
    with pytest.raises(FeaturesUnavailable):
        asyncio.run(load())


def _guarded(source) -> TestClient:
    app = FastAPI()
    install_error_handlers(app)

    @app.post("/checkout", dependencies=[Depends(require_feature("user.pricing", source))])
    async def checkout() -> dict:
        return {"ok": True}

    return TestClient(app)


def test_require_feature_reads_a_feature_switches_source():
    loader = _Loader(["user.pricing"])
    client = _guarded(_switches(loader))
    response = client.post("/checkout")
    assert response.status_code == 404
    assert response.json()["error_code"] == "not_found"


def test_require_feature_passes_while_the_switches_have_it_on():
    assert _guarded(_switches(_Loader([]))).post("/checkout").json() == {"ok": True}


def test_require_feature_accepts_an_async_callable():
    async def off():
        return frozenset({"user.pricing"})

    assert _guarded(off).post("/checkout").status_code == 404
