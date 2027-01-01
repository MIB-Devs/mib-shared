"""A local stand-in for the Alibaba OSS bucket, so development costs no outbound traffic.

The real bucket bills for every byte that leaves it, so nobody should point a laptop at
it. This speaks just the object API `mib_shared.oss.OSSClient` uses, path-style as
`{OSS_ENDPOINT}/{key}`, so a service needs only a different `OSS_ENDPOINT`:

    GET|HEAD|PUT|DELETE /{key}      the object API
    GET /?prefix=&marker=&max-keys= ListObjects, the XML shape OSS answers with
    GET /health                     liveness, for a compose healthcheck
    GET /_keys                      every key held, as JSON, for tests and a quick look
    POST /_refresh                  re-read the folder after files were added by hand
    POST /_reset                    drop every object

Objects are plain files. The key `v1/text/{id}/{hash}` is the file
`{data-dir}/objects/v1/text/{id}/{hash}`, so you can browse the folder, copy it between
machines, or drop a PDF in by hand. The content type sits beside it in
`{data-dir}/meta/{key}.json`; a file with none (one you dropped in) gets its type from
its extension. Bodies are streamed to and from disk in 1 MiB pieces, so a 450 MB source
costs no more memory than a small one. Keys are limited to what a Windows file name
allows. A key can also be a folder of another key (`a` and `a/b`, as `v1/source/{id}` and
`v1/source/{id}/annexes/x` are): a file cannot be both, so the object `a` is then the file
`a.__obj` beside the folder `a`. A bucket copied to disk with that convention is served as it
is, and a key that itself ends in `.__obj` is refused so the two never clash.

Everything is standard library, and runs three ways:

    mib-fake-oss --port 8000 --data-dir D:\\mib-oss-data   a process, any folder you name
    mib-fake-oss                                          the same, in a throwaway folder
    with running_fake_oss() as oss: ... oss.endpoint      a pytest fixture, on a free port

and fills the folder two ways, neither of which touches the real bucket unless you say so:

    mib-fake-oss seed ./samples --data-dir D:\\mib-oss-data --prefix v1/
    mib-fake-oss pull --prefix v1/text/ --data-dir D:\\mib-oss-data          dry run
    mib-fake-oss pull --prefix v1/text/ --data-dir D:\\mib-oss-data --yes    downloads

With `--base-dir` the bucket is two folders: reads fall back to the base, writes and deletes
stay in `--data-dir`, and the base is never written, so it can be a read-only mount that
several runs share. `POST /_reset` then drops your changes and the base shows again.

`pull` is the only command that reads the real bucket and so the only one that costs
egress. It lists first, stays inside `--max-objects`, `--max-mb` and `--max-object-mb`,
skips what the folder already holds, and downloads nothing without `--yes`. Its
credentials come from `OSS_ENDPOINT`, `OSS_BUCKET`, `OSS_ACCESS_KEY_ID` and
`OSS_ACCESS_KEY_SECRET`, never the command line.

By default any signature is accepted, so every service keeps its own key pair. Pass
`access_keys` (or `--access-key ID:SECRET`, repeatable) to check OSS's classic v1
signature the way the real bucket does: a signing bug then fails locally, not in
staging. `Content-MD5` is always checked when sent, as OSS does.

Mechanics only, same split as `mib_shared.oss`: which keys a service writes is its own
business. Never run this on a public interface; it has no access control by default.
The data folder holds the client's documents: keep it out of git.
"""

from __future__ import annotations

import argparse
import base64
import bisect
import hashlib
import hmac
import itertools
import json
import mimetypes
import os
import shutil
import sys
import tempfile
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
from xml.sax.saxutils import escape

_MAX_LIST_KEYS = 1000
_CHUNK = 1024 * 1024
_FORBIDDEN_IN_KEY = frozenset('\\:*?"<>|\0')
_DEFAULT_TYPE = "application/octet-stream"
_COMMANDS = {"serve", "seed", "pull"}
_SHADOW = ".__obj"
_DELETED_LOG = "deleted.log"


class InvalidKey(ValueError):
    """The key cannot be a file name on every platform, or would climb out of the folder."""


class DigestMismatch(ValueError):
    """The body's MD5 is not the `Content-MD5` the request sent."""


class KeyConflict(OSError):
    """The key cannot be written to disk even beside the folder or file it clashes with."""


def _checked(key: str) -> str:
    parts = key.split("/")
    if not key or any(p in {"", ".", ".."} for p in parts) or _FORBIDDEN_IN_KEY & set(key):
        raise InvalidKey(key)
    if key.endswith(_SHADOW):
        raise InvalidKey(key)
    return key


def guess_content_type(key: str) -> str:
    """The type a file name implies, for an object that has no recorded one."""
    return mimetypes.guess_type(key)[0] or _DEFAULT_TYPE


def _file_chunks(path: os.PathLike[str]) -> Iterator[bytes]:
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            yield chunk


@dataclass(frozen=True, slots=True)
class StoredObject:
    """One object on disk: where it is, how big, its type, and when it was written."""

    path: Path
    size: int
    content_type: str
    last_modified: datetime
    mtime_ns: int

    @property
    def etag(self) -> str:
        return f'"{self.size:X}-{self.mtime_ns:X}"'

    @property
    def body(self) -> bytes:
        """The whole object in memory: for tests and small seeds, not for a 450 MB source."""
        return self.path.read_bytes()

    def chunks(self) -> Iterator[bytes]:
        return _file_chunks(self.path)


class ObjectStore:
    """The objects of one fake bucket, as files under `data_dir`, safe across threads.

    With no `data_dir` the bucket lives in a temporary folder that `close()` removes.
    A write goes to a scratch file and is renamed into place, so a reader never sees half
    an object.

    With a `base_dir` (a folder of the same layout) a key not in `data_dir` is read from there.
    The base is never written: a changed object lands in `data_dir`, and a deleted one is
    recorded in `data_dir/deleted.log` (`-key` deleted, `+key` written again).
    """

    def __init__(
        self,
        data_dir: str | os.PathLike[str] | None = None,
        base_dir: str | os.PathLike[str] | None = None,
    ) -> None:
        self._base = Path(base_dir) if base_dir else None
        if self._base is not None:
            if not (self._base / "objects").is_dir():
                raise FileNotFoundError(f"no objects folder in the base {self._base}")
            if data_dir is not None and Path(data_dir).resolve() == self._base.resolve():
                raise ValueError("the base folder and the data folder are the same")
        self._temp: tempfile.TemporaryDirectory[str] | None = None
        if data_dir is None:
            self._temp = tempfile.TemporaryDirectory(prefix="mib-fake-oss-")
            data_dir = self._temp.name
        self.root = Path(data_dir)
        self._objects = self.root / "objects"
        self._meta = self.root / "meta"
        self._scratch = self.root / "scratch"
        self._lock = threading.Lock()
        self._index: list[str] | None = None
        self._base_keys: set[str] | None = None
        for folder in (self._objects, self._meta, self._scratch):
            folder.mkdir(parents=True, exist_ok=True)
        self._deleted = self._read_deleted()

    def close(self) -> None:
        if self._temp is not None:
            self._temp.cleanup()
            self._temp = None

    def _meta_path(self, key: str) -> Path:
        return self._meta / f"{key}.json"

    def _read_deleted(self) -> set[str]:
        """The base's keys deleted here, replayed from the log."""
        deleted: set[str] = set()
        try:
            lines = (self.root / _DELETED_LOG).read_text("utf-8").splitlines()
        except FileNotFoundError:
            return deleted
        for line in lines:
            (deleted.add if line.startswith("-") else deleted.discard)(line[1:])
        return deleted

    def _mark(self, key: str, *, deleted: bool) -> None:
        """Record that the base's `key` is hidden, or shown again. Under the lock."""
        if (key in self._deleted) == deleted:
            return
        with (self.root / _DELETED_LOG).open("a", encoding="utf-8", newline="\n") as log:
            log.write(f"{'-' if deleted else '+'}{key}\n")
        (self._deleted.add if deleted else self._deleted.discard)(key)

    def _content_type(self, key: str, path: Path) -> str:
        """The recorded type from the folder `path` is in, else the one its name implies."""
        meta = self._meta_path(key)
        if self._base is not None and path.is_relative_to(self._base / "objects"):
            meta = self._base / "meta" / f"{key}.json"
        try:
            return json.loads(meta.read_text("utf-8"))["content_type"]
        except (OSError, ValueError, KeyError):
            return guess_content_type(key)

    @staticmethod
    def _find(objects: Path, key: str) -> Path | None:
        """The file holding `key`: the plain path, else the `.__obj` beside a folder it names."""
        path = objects / _checked(key)
        if path.is_file():
            return path
        shadow = path.with_name(path.name + _SHADOW)
        return shadow if shadow.is_file() else None

    def _find_in_base(self, key: str) -> Path | None:
        return self._find(self._base / "objects", key) if self._base is not None else None

    def _locate(self, key: str) -> Path | None:
        own = self._find(self._objects, key)
        if own is not None or key in self._deleted:
            return own
        return self._find_in_base(key)

    def _make_room_for(self, target: Path) -> None:
        """Move any object that is a parent folder of `target` aside to its `.__obj` file."""
        for parent in target.parents:
            if parent == self._objects:
                break
            if parent.is_file():
                os.replace(parent, parent.with_name(parent.name + _SHADOW))

    def _describe(self, key: str, path: Path) -> StoredObject:
        stat = path.stat()
        return StoredObject(
            path=path,
            size=stat.st_size,
            content_type=self._content_type(key, path),
            last_modified=datetime.fromtimestamp(stat.st_mtime, UTC),
            mtime_ns=stat.st_mtime_ns,
        )

    def put(
        self,
        key: str,
        body: bytes | Iterable[bytes],
        content_type: str | None = None,
        *,
        content_md5: str | None = None,
    ) -> StoredObject:
        """Write `body` (bytes, or pieces of them) at `key`, replacing any object there.

        Raises `DigestMismatch` before anything is stored if `content_md5` is given and
        the body does not match it.
        """
        plain = self._objects / _checked(key)
        pieces = [body] if isinstance(body, bytes) else body
        digest = hashlib.md5()
        handle, scratch_name = tempfile.mkstemp(dir=self._scratch)
        try:
            with os.fdopen(handle, "wb") as out:
                for piece in pieces:
                    digest.update(piece)
                    out.write(piece)
            if content_md5 and content_md5 != base64.b64encode(digest.digest()).decode():
                raise DigestMismatch(key)
            with self._lock:
                try:
                    self._make_room_for(plain)
                    shadow = plain.with_name(plain.name + _SHADOW)
                    target = shadow if plain.is_dir() else plain
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(scratch_name, target)
                    self._index = None
                    other = shadow if target is plain else plain
                    if other.is_file():
                        other.unlink()
                    meta = self._meta_path(key)
                    meta.parent.mkdir(parents=True, exist_ok=True)
                    meta.write_text(
                        json.dumps({"content_type": content_type or guess_content_type(key)}),
                        "utf-8",
                    )
                    self._mark(key, deleted=False)
                except OSError as err:
                    raise KeyConflict(f"{key}: {err.strerror or err}") from err
        finally:
            Path(scratch_name).unlink(missing_ok=True)
        return self._describe(key, target)

    def put_file(
        self, key: str, path: os.PathLike[str], content_type: str | None = None
    ) -> StoredObject:
        """Copy a file in, in 1 MiB pieces. Its type is `content_type`, else its extension's."""
        return self.put(key, _file_chunks(path), content_type or guess_content_type(str(path)))

    def get(self, key: str) -> StoredObject | None:
        path = self._locate(key)
        return self._describe(key, path) if path else None

    def delete(self, key: str) -> None:
        """Remove the object, and any folder it leaves empty. Absent is not an error."""
        with self._lock:
            path = self._find(self._objects, key)
            if self._find_in_base(key) is not None:
                self._mark(key, deleted=True)
                self._index = None
            if path is None:
                return
            path.unlink()
            self._index = None
            self._meta_path(key).unlink(missing_ok=True)
            for base, start in (
                (self._objects, path.parent),
                (self._meta, self._meta_path(key).parent),
            ):
                for folder in (start, *start.parents):
                    if folder == base:
                        break
                    try:
                        folder.rmdir()
                    except OSError:
                        break

    def clear(self) -> None:
        """Drop every object in `data_dir`. With a base, its objects show again."""
        with self._lock:
            (self.root / _DELETED_LOG).unlink(missing_ok=True)
            self._deleted.clear()
            for folder in (self._objects, self._meta):
                self._index = None
                shutil.rmtree(folder, ignore_errors=True)
                folder.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _walk(objects: Path) -> set[str]:
        found = set()
        for base, _, names in os.walk(objects):
            for name in names:
                key = (Path(base) / name).relative_to(objects).as_posix()
                found.add(key.removesuffix(_SHADOW))
        return found

    def _all_keys(self) -> list[str]:
        """Both folders' keys. The base's are kept until `refresh()`: nothing here changes it."""
        own = self._walk(self._objects)
        if self._base is None:
            return sorted(own)
        if self._base_keys is None:
            self._base_keys = self._walk(self._base / "objects")
        return sorted(own | (self._base_keys - self._deleted))

    def keys(self) -> list[str]:
        """Every key, sorted. Walking 170,000 files takes minutes through a Docker bind mount,
        so the walk is kept until a write drops it. Files put in the folder by hand while the
        server runs show up after `refresh()` (`POST /_refresh`), or a restart."""
        with self._lock:
            if self._index is None:
                self._index = self._all_keys()
            return self._index

    def refresh(self) -> None:
        """Forget the key index so the next listing walks the folders again."""
        with self._lock:
            self._index = None
            self._base_keys = None

    def listing(
        self, prefix: str, marker: str, limit: int
    ) -> tuple[list[tuple[str, StoredObject]], bool]:
        """One ListObjects page: the keys under `prefix` after `marker`, in key order, and
        whether more follow."""
        everything = self.keys()
        start = bisect.bisect_left(everything, max(prefix, marker))
        keys = []
        for key in itertools.islice(everything, start, None):
            if not key.startswith(prefix):
                break
            if key > marker:
                keys.append(key)
                if len(keys) > limit:
                    break
        page = []
        for key in keys[:limit]:
            path = self._locate(key)
            if path:
                page.append((key, self._describe(key, path)))
        return page, len(keys) > limit


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _http_date(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")


Reply = tuple[int, dict[str, str], "bytes | Iterator[bytes]"]


def _error(status: int, code: str, message: str) -> Reply:
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Error><Code>{code}</Code><Message>{escape(message)}</Message></Error>"
    )
    return status, {"Content-Type": "application/xml"}, body.encode()


def _listing_xml(store: ObjectStore, bucket: str, query: Mapping[str, str]) -> bytes:
    prefix = query.get("prefix", "")
    marker = query.get("marker", "")
    limit = max(1, min(int(query.get("max-keys", _MAX_LIST_KEYS)), _MAX_LIST_KEYS))
    page, more = store.listing(prefix, marker, limit)
    contents = "".join(
        f"<Contents><Key>{escape(k)}</Key><LastModified>{_iso(o.last_modified)}</LastModified>"
        f"<ETag>{escape(o.etag)}</ETag><Size>{o.size}</Size></Contents>"
        for k, o in page
    )
    next_marker = f"<NextMarker>{escape(page[-1][0])}</NextMarker>" if more and page else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><ListBucketResult>'
        f"<Name>{escape(bucket)}</Name><Prefix>{escape(prefix)}</Prefix>"
        f"<Marker>{escape(marker)}</Marker><MaxKeys>{limit}</MaxKeys>"
        f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>{next_marker}{contents}"
        "</ListBucketResult>"
    ).encode()


def expected_signature(
    secret: str, verb: str, content_md5: str, content_type: str, date: str, resource: str
) -> str:
    """OSS's classic v1 signature, the same string `OSSClient._authorization` signs."""
    string_to_sign = f"{verb}\n{content_md5}\n{content_type}\n{date}\n{resource}"
    digest = hmac.new(secret.encode(), string_to_sign.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def _check_signature(
    access_keys: Mapping[str, str], bucket: str, method: str, path: str, headers: Mapping[str, str]
) -> Reply | None:
    scheme, _, credential = headers.get("authorization", "").partition(" ")
    key_id, _, given = credential.partition(":")
    if scheme != "OSS" or not given:
        return _error(403, "AccessDenied", "Missing or malformed OSS Authorization header")
    secret = access_keys.get(key_id)
    if secret is None:
        return _error(403, "InvalidAccessKeyId", f"Unknown access key id {key_id}")
    resource = f"/{bucket}/{path.lstrip('/')}"
    want = expected_signature(
        secret,
        method,
        headers.get("content-md5", ""),
        headers.get("content-type", ""),
        headers.get("date", ""),
        resource,
    )
    if not hmac.compare_digest(want, given):
        return _error(403, "SignatureDoesNotMatch", f"Expected signature for {resource}")
    return None


def handle_request(
    store: ObjectStore,
    method: str,
    target: str,
    headers: Mapping[str, str],
    body: bytes | Iterable[bytes],
    *,
    bucket: str = "fake-bucket",
    access_keys: Mapping[str, str] | None = None,
) -> Reply:
    """Answer one request as (status, headers, body). No sockets, so a test can call it.

    `headers` must be keyed in lower case. `body` is the request's bytes, or pieces of
    them. A GET's reply body is an iterator over the file, with `Content-Length` set. With
    `access_keys` ({key id: secret}) a request whose signature does not verify is a 403.
    """
    url = urlparse(target)
    path = unquote(url.path)
    if method == "GET" and path == "/health":
        return 200, {"Content-Type": "text/plain"}, b"ok"
    if method == "GET" and path == "/_keys":
        return 200, {"Content-Type": "application/json"}, json.dumps(store.keys()).encode()
    if method == "POST" and path == "/_refresh":
        store.refresh()
        return 204, {}, b""
    if method == "POST" and path == "/_reset":
        store.clear()
        return 204, {}, b""

    if access_keys:
        denied = _check_signature(access_keys, bucket, method, path, headers)
        if denied is not None:
            return denied

    key = path.lstrip("/")
    if method == "GET" and key == "":
        query = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        return 200, {"Content-Type": "application/xml"}, _listing_xml(store, bucket, query)
    if key == "":
        return _error(405, "MethodNotAllowed", "The bucket root only lists objects")
    if method not in {"GET", "HEAD", "PUT", "DELETE"}:
        return _error(405, "MethodNotAllowed", f"{method} is not supported")

    try:
        if method in {"GET", "HEAD"}:
            found = store.get(key)
            if found is None:
                return _error(404, "NoSuchKey", "The specified key does not exist.")
            out = {
                "Content-Type": found.content_type,
                "Content-Length": str(found.size),
                "ETag": found.etag,
                "Last-Modified": _http_date(found.last_modified),
            }
            return 200, out, (b"" if method == "HEAD" else found.chunks())
        if method == "PUT":
            stored = store.put(
                key,
                body,
                headers.get("content-type") or None,
                content_md5=headers.get("content-md5") or None,
            )
            return 200, {"ETag": stored.etag}, b""
        store.delete(key)
        return 204, {}, b""
    except InvalidKey:
        return _error(400, "InvalidObjectName", f"{key!r} is not a usable object name here")
    except DigestMismatch:
        return _error(400, "InvalidDigest", "Content-MD5 did not match the body received.")
    except KeyConflict as err:
        return _error(409, "KeyConflict", str(err))


class _RequestBody:
    """A request's body as pieces, sized or chunked (httpx sends a generator body chunked).

    Read lazily so a large PUT streams to disk; `drain` reads whatever a refused request
    left, so the next request on the same connection starts clean.
    """

    def __init__(self, rfile: Any, headers: Mapping[str, str]) -> None:
        self._rfile = rfile
        self._chunked = "chunked" in headers.get("Transfer-Encoding", "").lower()
        self._left = int(headers.get("Content-Length") or 0)
        self._done = False

    def __iter__(self) -> Iterator[bytes]:
        return self

    def __next__(self) -> bytes:
        if self._chunked:
            return self._next_chunked()
        if self._left <= 0:
            raise StopIteration
        data = self._rfile.read(min(_CHUNK, self._left))
        if not data:
            self._left = 0
            raise StopIteration
        self._left -= len(data)
        return data

    def _next_chunked(self) -> bytes:
        if self._done:
            raise StopIteration
        size = int(self._rfile.readline().split(b";")[0].strip() or b"0", 16)
        if size == 0:
            self._rfile.readline()
            self._done = True
            raise StopIteration
        data = self._rfile.read(size)
        self._rfile.readline()
        return data

    def drain(self) -> None:
        for _ in self:
            pass


def make_server(
    store: ObjectStore,
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    bucket: str = "fake-bucket",
    access_keys: Mapping[str, str] | None = None,
    quiet: bool = True,
) -> ThreadingHTTPServer:
    """A server over `store`, not yet serving. Port 0 takes a free port."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            if not quiet:
                super().log_message(format, *args)

        def _serve(self) -> None:
            body = _RequestBody(self.rfile, self.headers)
            headers = {k.lower(): v for k, v in self.headers.items()}
            status, out_headers, out_body = handle_request(
                store,
                self.command,
                self.path,
                headers,
                body,
                bucket=bucket,
                access_keys=access_keys,
            )
            body.drain()
            if isinstance(out_body, bytes):
                out_headers.setdefault("Content-Length", str(len(out_body)))
            self.send_response(status)
            for name, value in out_headers.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command == "HEAD":
                return
            if isinstance(out_body, bytes):
                self.wfile.write(out_body)
                return
            for piece in out_body:
                self.wfile.write(piece)

        do_GET = do_HEAD = do_PUT = do_DELETE = do_POST = _serve

    return ThreadingHTTPServer((host, port), Handler)


@dataclass(frozen=True, slots=True)
class RunningFakeOSS:
    """A fake bucket serving on a thread. `endpoint` goes to `OSSClient` or `OSS_ENDPOINT`."""

    endpoint: str
    store: ObjectStore


@contextmanager
def running_fake_oss(
    *,
    bucket: str = "fake-bucket",
    access_keys: Mapping[str, str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    base_dir: str | os.PathLike[str] | None = None,
) -> Iterator[RunningFakeOSS]:
    """Serve a fake bucket on a free loopback port for the length of a `with` block."""
    store = ObjectStore(data_dir, base_dir)
    server = make_server(store, bucket=bucket, access_keys=access_keys)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield RunningFakeOSS(endpoint=f"http://127.0.0.1:{server.server_port}", store=store)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        store.close()


def seed_from_dir(
    store: ObjectStore, source: Path, prefix: str = "", content_type: str | None = None
) -> int:
    """Copy every file under `source` in, keyed by `prefix` + its path below `source`."""
    count = 0
    for path in sorted(p for p in source.rglob("*") if p.is_file()):
        store.put_file(prefix + path.relative_to(source).as_posix(), path, content_type)
        count += 1
    return count


@dataclass(frozen=True, slots=True)
class PullPlan:
    """What a `pull` would download, and what it left out and why."""

    keys: list[str]
    total_bytes: int
    already_held: int
    too_big: int
    over_budget: int


def plan_pull(
    store: ObjectStore,
    listing: Iterable[tuple[str, int]],
    *,
    max_objects: int,
    max_bytes: int,
    max_object_bytes: int,
) -> PullPlan:
    """Choose, from (key, size) pairs, the objects to download within the three caps."""
    keys: list[str] = []
    total = already = too_big = over = 0
    for key, size in listing:
        held = store.get(key)
        if held is not None and held.size == size:
            already += 1
        elif size > max_object_bytes:
            too_big += 1
        elif len(keys) >= max_objects or total + size > max_bytes:
            over += 1
        else:
            keys.append(key)
            total += size
    return PullPlan(keys, total, already, too_big, over)


def _pull(args: argparse.Namespace, store: ObjectStore) -> int:
    """`pull`: the one command that reads the real bucket. Its imports are here, so `serve` and
    `seed` need nothing outside the standard library (the compose service runs the file bare)."""
    import anyio

    from mib_shared.oss import OSSClient

    wanted = ("OSS_ENDPOINT", "OSS_BUCKET", "OSS_ACCESS_KEY_ID", "OSS_ACCESS_KEY_SECRET")
    missing = [name for name in wanted if not os.environ.get(name)]
    if missing:
        raise SystemExit(f"pull needs {', '.join(missing)} in the environment")

    async def run() -> int:
        async with OSSClient(
            endpoint=os.environ["OSS_ENDPOINT"],
            bucket=os.environ["OSS_BUCKET"],
            access_key_id=os.environ["OSS_ACCESS_KEY_ID"],
            access_key_secret=os.environ["OSS_ACCESS_KEY_SECRET"],
            timeout=60.0,
        ) as client:
            listing = [(e.key, e.size) async for e in client.iter_objects(args.prefix)]
            plan = plan_pull(
                store,
                listing,
                max_objects=args.max_objects,
                max_bytes=int(args.max_mb * 1024 * 1024),
                max_object_bytes=int(args.max_object_mb * 1024 * 1024),
            )
            print(
                f"{len(listing)} under {args.prefix!r}: {len(plan.keys)} to download "
                f"({plan.total_bytes / 1024 / 1024:.1f} MB); {plan.already_held} already held, "
                f"{plan.too_big} over --max-object-mb, {plan.over_budget} over the other caps"
            )
            if not args.yes:
                print("dry run: nothing downloaded. Pass --yes to download.")
                return 0
            failed = 0
            for key in plan.keys:
                resp = await client.get_object(key)
                if getattr(resp, "status_code", None) != 200:
                    print(f"skipped {key}: {getattr(resp, 'status_code', 'no answer')}")
                    failed += 1
                    continue
                store.put(key, resp.content, resp.headers.get("content-type"))
            print(f"downloaded {len(plan.keys) - failed}, skipped {failed}")
            return 1 if failed else 0

    return anyio.run(run)


def _parse_access_keys(pairs: list[str]) -> dict[str, str]:
    keys = {}
    for pair in pairs:
        key_id, sep, secret = pair.partition(":")
        if not sep or not key_id or not secret:
            raise SystemExit(f"--access-key wants ID:SECRET, got {pair!r}")
        keys[key_id] = secret
    return keys


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mib-fake-oss", description="A local stand-in for the Alibaba OSS bucket."
    )
    sub = parser.add_subparsers(dest="command")
    data_dir = dict(
        default=os.environ.get("FAKE_OSS_DATA_DIR"),
        help="the folder the objects live in (env FAKE_OSS_DATA_DIR); a throwaway one if unset",
    )

    serve = sub.add_parser("serve", help="serve the bucket (the default command)")
    serve.add_argument("--host", default=os.environ.get("FAKE_OSS_HOST", "127.0.0.1"))
    serve.add_argument("--port", type=int, default=int(os.environ.get("FAKE_OSS_PORT", "8000")))
    serve.add_argument("--data-dir", **data_dir)
    serve.add_argument(
        "--base-dir",
        default=os.environ.get("FAKE_OSS_BASE_DIR"),
        help="a folder read when --data-dir lacks a key, never written (env FAKE_OSS_BASE_DIR)",
    )
    serve.add_argument(
        "--bucket",
        default=os.environ.get("FAKE_OSS_BUCKET", "fake-bucket"),
        help="the bucket name signatures are checked against",
    )
    serve.add_argument(
        "--access-key",
        action="append",
        default=[],
        metavar="ID:SECRET",
        help="verify signatures for this key pair (repeatable); accept any if none given",
    )
    serve.add_argument("--verbose", action="store_true", help="log every request")

    seed = sub.add_parser("seed", help="copy a local folder of files into the bucket")
    seed.add_argument("source", type=Path, help="the folder to copy from")
    seed.add_argument("--data-dir", **data_dir)
    seed.add_argument("--prefix", default="", help="put in front of each file's path as its key")
    seed.add_argument("--content-type", help="for every file, instead of its extension's")

    pull = sub.add_parser("pull", help="copy a capped sample from the REAL bucket (costs egress)")
    pull.add_argument("--data-dir", **data_dir)
    pull.add_argument("--prefix", required=True, help="the key prefix to sample")
    pull.add_argument("--max-objects", type=int, default=100)
    pull.add_argument("--max-mb", type=float, default=200, help="total download cap")
    pull.add_argument("--max-object-mb", type=float, default=50, help="skip objects bigger")
    pull.add_argument("--yes", action="store_true", help="download; without it, a dry run")
    return parser


def main(argv: list[str] | None = None) -> int:
    """`mib-fake-oss`: serve a fake bucket, or fill its folder with `seed` or `pull`."""
    args_in = list(sys.argv[1:] if argv is None else argv)
    if not args_in or (args_in[0] not in _COMMANDS and args_in[0] not in {"-h", "--help"}):
        args_in.insert(0, "serve")
    args = _parser().parse_args(args_in)

    if args.command in {"seed", "pull"} and not args.data_dir:
        raise SystemExit(f"{args.command} needs --data-dir (or FAKE_OSS_DATA_DIR)")
    try:
        store = ObjectStore(args.data_dir, getattr(args, "base_dir", None))
    except (FileNotFoundError, ValueError) as err:
        raise SystemExit(f"mib-fake-oss: {err}") from err
    try:
        if args.command == "seed":
            count = seed_from_dir(store, args.source, args.prefix, args.content_type)
            print(f"seeded {count} objects into {store.root}")
            return 0
        if args.command == "pull":
            return _pull(args, store)
        server = make_server(
            store,
            args.host,
            args.port,
            bucket=args.bucket,
            access_keys=_parse_access_keys(args.access_key) or None,
            quiet=not args.verbose,
        )
        print(
            f"fake OSS on http://{args.host}:{server.server_port}"
            f" (bucket {args.bucket}, objects in {store.root}"
            f"{f' over {args.base_dir}' if args.base_dir else ''})",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    finally:
        store.close()


__all__ = [
    "DigestMismatch",
    "InvalidKey",
    "KeyConflict",
    "ObjectStore",
    "PullPlan",
    "RunningFakeOSS",
    "StoredObject",
    "expected_signature",
    "handle_request",
    "main",
    "make_server",
    "plan_pull",
    "running_fake_oss",
    "seed_from_dir",
]

if __name__ == "__main__":
    raise SystemExit(main())
