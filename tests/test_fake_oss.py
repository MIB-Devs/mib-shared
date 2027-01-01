"""Tests for `mib_shared.fake_oss`, driven by the real `OSSClient` so the two cannot drift."""

from __future__ import annotations

import anyio
import httpx
import pytest

from mib_shared import RetryPolicy
from mib_shared.fake_oss import (
    InvalidKey,
    ObjectStore,
    handle_request,
    main,
    plan_pull,
    running_fake_oss,
    seed_from_dir,
)
from mib_shared.oss import OSSClient

BUCKET = "mib-dev"
KEYS = {"svc-id": "svc-secret"}


def client(oss, *, key_id="svc-id", secret="svc-secret") -> OSSClient:
    return OSSClient(
        endpoint=oss.endpoint,
        bucket=BUCKET,
        access_key_id=key_id,
        access_key_secret=secret,
        retry=RetryPolicy(attempts=1, backoff_seconds=0.001),
    )


def run(oss, action, **kwargs):
    async def go():
        async with client(oss, **kwargs) as c:
            return await action(c)

    return anyio.run(go)


def test_put_get_delete_round_trip():
    with running_fake_oss() as oss:
        put = run(oss, lambda c: c.put_object("v1/html/a", b"<p>hi</p>", content_type="text/html"))
        assert put.status_code == 200
        got = run(oss, lambda c: c.get_object("v1/html/a"))
        assert (got.status_code, got.content, got.headers["content-type"]) == (
            200,
            b"<p>hi</p>",
            "text/html",
        )
        assert run(oss, lambda c: c.delete_object("v1/html/a")).status_code == 204
        assert run(oss, lambda c: c.get_object("v1/html/a")).status_code == 404


def test_file_body_is_stored_whole(tmp_path):
    path = tmp_path / "big.pdf"
    payload = bytes(range(256)) * 20_000
    path.write_bytes(payload)
    with running_fake_oss() as oss:
        run(oss, lambda c: c.put_object("v1/src/big", path, content_type="application/pdf"))
        assert oss.store.get("v1/src/big").body == payload


def test_listing_pages_by_marker_and_filters_by_prefix():
    with running_fake_oss() as oss:
        for n in range(5):
            oss.store.put(f"v1/text/{n}", b"x" * n, "text/plain")
        oss.store.put("v1/html/0", b"", "text/html")

        async def collect(c):
            return [e async for e in c.iter_objects("v1/text/")]

        entries = run(oss, collect)
        assert [e.key for e in entries] == [f"v1/text/{n}" for n in range(5)]
        assert [e.size for e in entries] == [0, 1, 2, 3, 4]

        page = run(oss, lambda c: c.list_objects("v1/text/", max_keys=2))
        assert [e.key for e in page.entries] == ["v1/text/0", "v1/text/1"]
        assert page.next_marker == "v1/text/1"


def test_a_bad_content_md5_is_refused_and_nothing_is_stored():
    store = ObjectStore()
    status, _, body = handle_request(store, "PUT", "/k", {"content-md5": "AAAA"}, b"data")
    assert status == 400 and b"InvalidDigest" in body
    assert store.keys() == []


def test_signatures_are_checked_only_when_keys_are_given():
    with running_fake_oss(bucket=BUCKET, access_keys=KEYS) as oss:
        ok = run(oss, lambda c: c.put_object("k", b"v", content_type="text/plain"))
        assert ok.status_code == 200

        wrong_secret = run(oss, lambda c: c.get_object("k"), secret="nope")
        assert wrong_secret.status_code == 403 and b"SignatureDoesNotMatch" in wrong_secret.content

        unknown = run(oss, lambda c: c.get_object("k"), key_id="stranger")
        assert unknown.status_code == 403 and b"InvalidAccessKeyId" in unknown.content

        assert run(oss, lambda c: c.list_objects("")).entries[0].key == "k"

    with running_fake_oss() as lax:
        assert (
            run(
                lax, lambda c: c.put_object("k", b"v", content_type="text/plain"), secret="any"
            ).status_code
            == 200
        )


def test_objects_are_plain_files_a_person_can_browse_and_extend(tmp_path):
    with running_fake_oss(data_dir=tmp_path) as oss:
        oss.store.put("v1/text/abc/h1", b"kept", "text/plain")
        assert (tmp_path / "objects" / "v1" / "text" / "abc" / "h1").read_bytes() == b"kept"

        (tmp_path / "objects" / "v1" / "src").mkdir(parents=True)
        (tmp_path / "objects" / "v1" / "src" / "uu.pdf").write_bytes(b"%PDF-1.7")
        got = httpx.get(f"{oss.endpoint}/v1/src/uu.pdf", timeout=5)
        assert (got.content, got.headers["content-type"]) == (b"%PDF-1.7", "application/pdf")

    with running_fake_oss(data_dir=tmp_path) as again:
        assert again.store.keys() == ["v1/src/uu.pdf", "v1/text/abc/h1"]
        assert again.store.get("v1/text/abc/h1").content_type == "text/plain"


def test_delete_removes_the_object_and_the_folders_it_empties(tmp_path):
    store = ObjectStore(tmp_path)
    store.put("v1/text/abc/h1", b"x", "text/plain")
    store.put("v1/html/keep", b"y", "text/html")
    store.delete("v1/text/abc/h1")
    store.delete("v1/text/abc/h1")
    assert store.keys() == ["v1/html/keep"]
    assert not (tmp_path / "objects" / "v1" / "text").exists()
    assert not (tmp_path / "meta" / "v1" / "text").exists()
    store.delete("v1/html")
    assert store.keys() == ["v1/html/keep"]


@pytest.mark.parametrize(
    "key", ["../escape", "a/../b", "a//b", "a/", "C:/x", "a" + chr(92) + "b", "a/./b", "x?y"]
)
def test_keys_that_could_leave_the_folder_are_refused(key, tmp_path):
    store = ObjectStore(tmp_path / "bucket")
    with pytest.raises(InvalidKey):
        store.put(key, b"x")
    assert list(tmp_path.rglob("*.*")) == []


def test_an_invalid_key_is_a_clean_http_error():
    with running_fake_oss() as oss:
        assert httpx.put(f"{oss.endpoint}/a/%2E%2E/b", content=b"x", timeout=5).status_code == 400
        assert httpx.put(f"{oss.endpoint}/a.__obj", content=b"x", timeout=5).status_code == 400


def test_a_key_can_also_be_a_folder_of_other_keys(tmp_path):
    store = ObjectStore(tmp_path)
    store.put("v1/source/id", b"main", "application/pdf")
    store.put("v1/source/id/annexes/a1", b"annex", "application/pdf")
    assert (tmp_path / "objects" / "v1" / "source" / "id.__obj").read_bytes() == b"main"
    assert store.keys() == ["v1/source/id", "v1/source/id/annexes/a1"]
    assert store.get("v1/source/id").body == b"main"
    assert store.get("v1/source/id/annexes/a1").body == b"annex"
    page, more = store.listing("v1/source/", "", 10)
    assert [k for k, _ in page] == ["v1/source/id", "v1/source/id/annexes/a1"] and not more

    store.put("v1/source/id", b"main2")
    assert store.get("v1/source/id").body == b"main2"
    store.delete("v1/source/id/annexes/a1")
    assert store.keys() == ["v1/source/id"] and store.get("v1/source/id").body == b"main2"
    store.delete("v1/source/id")
    assert store.keys() == []


def test_a_folder_copied_with_shadow_files_is_served_as_is(tmp_path):
    objects = tmp_path / "objects" / "v1" / "source"
    (objects / "id" / "annexes").mkdir(parents=True)
    (objects / "id.__obj").write_bytes(b"main")
    (objects / "id" / "annexes" / "a1").write_bytes(b"annex")
    with running_fake_oss(data_dir=tmp_path) as oss:
        assert httpx.get(f"{oss.endpoint}/v1/source/id", timeout=5).content == b"main"
        assert httpx.get(f"{oss.endpoint}/v1/source/id/annexes/a1", timeout=5).content == b"annex"
        assert httpx.get(f"{oss.endpoint}/v1/source/id.__obj", timeout=5).status_code == 400


def test_a_large_body_streams_both_ways_and_the_connection_stays_usable():
    payload = bytes(range(256)) * 40_000
    with running_fake_oss() as oss, httpx.Client(base_url=oss.endpoint, timeout=30) as http:
        assert http.put("/v1/src/big", content=payload).status_code == 200
        assert oss.store.get("v1/src/big").size == len(payload)
        assert http.get("/v1/src/big").content == payload
        head = http.head("/v1/src/big")
        assert head.headers["content-length"] == str(len(payload)) and head.content == b""
        assert http.put("/bad/%2E%2E/k", content=payload).status_code == 400
        assert http.get("/health").text == "ok"


def test_seed_copies_a_folder_under_a_prefix_with_types_from_extensions(tmp_path):
    src = tmp_path / "samples"
    (src / "uu").mkdir(parents=True)
    (src / "uu" / "1.pdf").write_bytes(b"%PDF")
    (src / "note.txt").write_text("hi")
    store = ObjectStore(tmp_path / "bucket")
    assert seed_from_dir(store, src, "v1/src/") == 2
    assert store.keys() == ["v1/src/note.txt", "v1/src/uu/1.pdf"]
    assert store.get("v1/src/uu/1.pdf").content_type == "application/pdf"
    assert seed_from_dir(store, src, "x/", "text/html") == 2
    assert store.get("x/uu/1.pdf").content_type == "text/html"


def test_pull_plan_respects_every_cap_and_skips_what_is_held():
    store = ObjectStore()
    store.put("held", b"12345", "text/plain")
    listing = [("held", 5), ("huge", 900), ("a", 10), ("b", 10), ("c", 10), ("d", 10)]
    plan = plan_pull(store, listing, max_objects=3, max_bytes=25, max_object_bytes=100)
    assert (plan.keys, plan.total_bytes) == (["a", "b"], 20)
    assert (plan.already_held, plan.too_big, plan.over_budget) == (1, 1, 2)


def test_cli_seeds_then_serves_the_seeded_folder(tmp_path):
    src = tmp_path / "samples"
    src.mkdir()
    (src / "a.txt").write_text("hello")
    assert main(["seed", str(src), "--data-dir", str(tmp_path / "d"), "--prefix", "v1/"]) == 0
    assert (tmp_path / "d" / "objects" / "v1" / "a.txt").read_text() == "hello"
    with pytest.raises(SystemExit):
        main(["seed", str(src)])


def test_files_added_by_hand_are_listed_after_a_refresh(tmp_path):
    with running_fake_oss(data_dir=tmp_path) as oss:
        assert httpx.get(f"{oss.endpoint}/_keys", timeout=5).json() == []
        (tmp_path / "objects" / "late").write_bytes(b"x")
        assert httpx.get(f"{oss.endpoint}/_keys", timeout=5).json() == []
        assert httpx.post(f"{oss.endpoint}/_refresh", timeout=5).status_code == 204
        assert httpx.get(f"{oss.endpoint}/_keys", timeout=5).json() == ["late"]


def test_health_keys_and_reset():
    with running_fake_oss() as oss:
        oss.store.put("k", b"v", "text/plain")
        assert httpx.get(f"{oss.endpoint}/health", timeout=5).text == "ok"
        assert httpx.get(f"{oss.endpoint}/_keys", timeout=5).json() == ["k"]
        assert httpx.post(f"{oss.endpoint}/_reset", timeout=5).status_code == 204
        assert oss.store.keys() == []


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_unsupported_methods_are_405(method):
    status, _, _ = handle_request(ObjectStore(), method, "/k", {}, b"")
    assert status == 405


def snapshot(folder):
    """Every file below `folder` with its bytes, to prove that nothing in it changed."""
    return {
        p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


@pytest.fixture
def base(tmp_path):
    """A filled base folder: a page, a source that is also a folder of its annexes, and a text."""
    folder = tmp_path / "base"
    store = ObjectStore(folder)
    store.put("v1/html/a", b"<p>base</p>", "text/html")
    store.put("v1/source/a", b"%PDF base", "application/pdf")
    store.put("v1/source/a/annexes/1", b"annex", "application/pdf")
    store.put("v1/text/a/h1", b"text", "text/plain")
    return folder


def test_a_base_is_read_with_its_own_content_type(tmp_path, base):
    store = ObjectStore(tmp_path / "mine", base)
    got = store.get("v1/source/a")
    assert (got.body, got.content_type) == (b"%PDF base", "application/pdf")
    assert store.get("v1/source/none") is None


def test_my_own_object_wins_over_the_base(tmp_path, base):
    store = ObjectStore(tmp_path / "mine", base)
    store.put("v1/html/a", b"mine", "text/plain")
    got = store.get("v1/html/a")
    assert (got.body, got.content_type) == (b"mine", "text/plain")
    assert store.keys().count("v1/html/a") == 1


def test_deleting_a_base_object_hides_it_after_a_restart_too(tmp_path, base):
    store = ObjectStore(tmp_path / "mine", base)
    store.put("v1/html/a", b"mine", "text/html")
    store.delete("v1/html/a")
    for each in (store, ObjectStore(tmp_path / "mine", base)):
        assert each.get("v1/html/a") is None
        assert "v1/html/a" not in each.keys()


def test_writing_after_a_delete_brings_the_key_back(tmp_path, base):
    store = ObjectStore(tmp_path / "mine", base)
    store.delete("v1/html/a")
    store.put("v1/html/a", b"again", "text/html")
    again = ObjectStore(tmp_path / "mine", base)
    assert again.get("v1/html/a").body == b"again"
    assert "v1/html/a" in again.keys()


def test_reset_drops_my_changes_and_shows_the_base_again(tmp_path, base):
    with running_fake_oss(data_dir=tmp_path / "mine", base_dir=base) as oss:
        before = oss.store.keys()
        oss.store.put("v1/html/a", b"mine", "text/html")
        oss.store.put("v1/html/new", b"new", "text/html")
        oss.store.delete("v1/text/a/h1")
        assert httpx.post(f"{oss.endpoint}/_reset", timeout=5).status_code == 204
        assert oss.store.keys() == before
        assert oss.store.get("v1/html/a").body == b"<p>base</p>"
    assert ObjectStore(tmp_path / "mine", base).keys() == before


def test_a_key_and_a_key_below_it_can_sit_in_different_folders(tmp_path, base):
    store = ObjectStore(tmp_path / "mine", base)
    store.put("v1/html/a/part", b"below", "text/html")
    store.put("v1/text/a", b"above", "text/plain")
    assert store.get("v1/html/a").body == b"<p>base</p>"
    assert store.get("v1/html/a/part").body == b"below"
    assert store.get("v1/text/a").body == b"above"
    assert store.get("v1/text/a/h1").body == b"text"


def test_a_listing_merges_both_folders_in_order_and_pages_across_them(tmp_path, base):
    with running_fake_oss(data_dir=tmp_path / "mine", base_dir=base) as oss:
        oss.store.put("v1/html/0", b"0", "text/html")
        oss.store.put("v1/source/b", b"b", "application/pdf")
        oss.store.put("v1/html/a", b"mine", "text/html")
        oss.store.delete("v1/text/a/h1")

        async def walk(c):
            seen, marker = [], None
            while True:
                page = await c.list_objects("v1/", max_keys=2, marker=marker)
                seen += [e.key for e in page.entries]
                marker = page.next_marker
                if not marker:
                    return seen

        assert run(oss, walk) == [
            "v1/html/0",
            "v1/html/a",
            "v1/source/a",
            "v1/source/a/annexes/1",
            "v1/source/b",
        ]


def test_the_base_is_never_written(tmp_path, base):
    before = snapshot(base)
    store = ObjectStore(tmp_path / "mine", base)
    for key in ("v1/html/a", "v1/source/a", "v1/source/a/annexes/1", "v1/new"):
        store.put(key, b"changed", "text/plain")
        store.delete(key)
    store.delete("v1/text/a/h1")
    store.keys()
    store.clear()
    assert snapshot(base) == before


def test_a_missing_or_shared_base_stops_the_server(tmp_path, base):
    with pytest.raises(SystemExit, match="no objects folder"):
        main(["serve", "--data-dir", str(tmp_path / "mine"), "--base-dir", str(tmp_path / "gone")])
    with pytest.raises(SystemExit, match="the same"):
        main(["serve", "--data-dir", str(base), "--base-dir", str(base)])
