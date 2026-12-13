# mib-shared

> Versioned cross-cutting library — NOT a service

Auth middleware, the standard error envelope, telemetry and W3C trace propagation, bounded readiness probes, and a traced HTTP client. It carries only mechanics; **never** domain logic or ORM models (§8.3). Every FastAPI service depends on a pinned version of this package.

Part of the **MIB Platform** (Tax Regulations Portal & LMS). See the canonical
spec in [`MIB-Devs/.github` → `PRD.md`](https://github.com/MIB-Devs/.github/blob/main/PRD.md).

- **Stack:** Python 3.12 library (packaged, versioned)
- **PRD references:** §8.3, FR-BE-07, FR-BE-13, FR-BE-12, FR-BE-18, FR-BE-21, FR-BE-25, FR-SSO-02/03, NFR-16, OPS-17
- **Deployment:** one Docker Compose project on a single Alibaba ECS host (AD-3).
  This service is **stateless** (AS-2) and addressed by DNS name, never `localhost`.

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install .[dev]
pytest -q
```

## Local OSS (no outbound traffic)

The real bucket bills for egress, so development never points at it. `mib_shared.fake_oss`
is a stand-in for the object API `OSSClient` uses (GET / HEAD / PUT / DELETE and
ListObjects), standard library only. Objects are **plain files**: the key
`v1/text/{id}/{hash}` is `{data-dir}/objects/v1/text/{id}/{hash}`, its content type is in
`{data-dir}/meta/`, and a file you drop in by hand gets its type from its extension.
Bodies stream to and from disk, so a 450 MB source needs no more memory than a small one.

```bash
mib-fake-oss --port 8000 --data-dir D:\mib-oss-data     # any folder, outside Docker
mib-fake-oss --bucket mib-dev --access-key dev-id:dev-secret   # also verify signatures
```

Then set `OSS_ENDPOINT=http://localhost:8000` (in compose: `http://fake-oss:8000`) and any
key pair. Without `--access-key` every signature is accepted; with it, a bad signature is
a 403 as on the real bucket. `Content-MD5` is always checked. Extras: `GET /health`,
`GET /_keys`, `POST /_reset`. In compose, bind-mount the same folder:
`volumes: ["D:/mib-oss-data:/data"]` with `--data-dir /data --host 0.0.0.0`.

**Filling it.** The data is the client's documents: keep the folder out of git.

```bash
mib-fake-oss seed ./samples --data-dir D:\mib-oss-data --prefix v1/src/   # a local folder
mib-fake-oss pull --prefix v1/text/ --data-dir D:\mib-oss-data            # dry run
mib-fake-oss pull --prefix v1/text/ --data-dir D:\mib-oss-data --yes      # download
```

`pull` is the one command that reads the real bucket, so the one that costs egress. It
reads `OSS_ENDPOINT`, `OSS_BUCKET`, `OSS_ACCESS_KEY_ID` and `OSS_ACCESS_KEY_SECRET` from
the environment, lists first, stays inside `--max-objects` (100), `--max-mb` (200) and
`--max-object-mb` (50), skips what the folder already holds, and downloads nothing
without `--yes`. Re-running mib-ingestion against the fake bucket fills it with no
egress at all.

In a service's tests, use it as a fixture on a free port:

```python
from mib_shared.fake_oss import running_fake_oss

with running_fake_oss() as oss:
    client = OSSClient(endpoint=oss.endpoint, bucket="b", access_key_id="k", access_key_secret="s")
    oss.store.put("v1/html/x", b"<p>", "text/html")   # seed directly
```

Never expose it on a public interface: it has no access control by default.

## Releasing, and how services pin it

This repo is **public**, so a service installs it with no credential at all.
Services pin a **release tarball** (§8.3 — every service depends on a pinned
version, never `main`):

```toml
dependencies = [
    "mib-shared @ https://github.com/MIB-Devs/mib-shared/archive/refs/tags/v0.2.0.tar.gz",
]
```

A tarball rather than `git+https` deliberately: pip fetches it over plain HTTPS,
so no consumer needs a token in CI and no service image needs a `git` binary
installed just to resolve one dependency.

Public is what makes that true. `internal` visibility would not: an internal repo
still needs authentication to clone, and Actions' `GITHUB_TOKEN` is scoped to its
own repository, so a consumer could not read this one with it. (The repo setting
reading "accessible from repositories in the organization" governs actions and
reusable workflows, not git content — easy to misread as solving it.) This repo
can be public because it is mechanics only: no domain logic, no schema, no
business rules, nothing that is not already inferable from a FastAPI service's
shape.

To cut a release: bump `version` in `pyproject.toml` and `__version__` in
`src/mib_shared/__init__.py` together, merge, then tag the merge commit:

```bash
git tag -a v0.2.0 -m "mib-shared 0.2.0" && git push origin v0.2.0
```

Tags are immutable once a service pins them. Re-pointing a tag would change what
a service installs without changing its pin, so a correction is a new version,
never a moved tag.

| Version | Contents |
|---|---|
| `0.1.0` | Scaffold: auth verification, error envelope, telemetry, HTTP client |
| `0.2.0` | Bounded readiness probes (#3); W3C trace propagation, the error envelope with `trace_id`, the traced client with timeout/retry/fallback, and `mib-check-timeouts` (#2) |
| `0.2.1` | `configure_logging` renders tracebacks — `log.exception` was emitting `"exc_info": true` and discarding the stack |
| `0.2.2` | The 500 handler passes `trace_id` and `request_id` explicitly, so the log line for an unhandled exception carries them |
| `0.3.0` | Local token verification, capability checks, service credentials, and the JWKS cache (#1) |
| `0.4.0` | `mib_shared.migrations`: shared Alembic naming convention, options, and the `own_tables_only` autogenerate filter (#12 pending) |
| `0.5.0` | `optional_principal` for endpoints serving visitors and members alike, plus `JWKSCache.has_keys` and `.warm()` so a service can report readiness on whether it can verify anything (#14) |
| `0.6.0` | `MIB_SERVICE_TOKEN_<NAME>` accepts several comma-separated tokens, so a service credential can be rotated with an overlap window (#15) |
| `0.7.0` | `mib_shared.embeddings.EmbeddingCaller`: one bounded call against an OpenAI-compatible embeddings endpoint (request/response contract and permanent/transient error classification), extracted out of `mib-rag` and `mib-retrieval`'s independently-written, near-identical clients. Batching, concurrency, and any circuit breaker stay in the consumer — this is the part of the call that was actually duplicated |
| `0.8.0` | `mib_shared.oss.OSSClient`: signed reads from a private Alibaba OSS bucket (OSS's classic HMAC-SHA1 request signature). Artifact key naming and bucket/credential values stay in each consuming service — `mib-regulations#22` is the first consumer, `mib-ingestion` a planned second (write side) |
| `0.9.0` | `OSSClient.put_object`: signed writes (Content-MD5 and Content-Type signed, retried as idempotent, fallback after the budget). The write side `mib-ingestion#3` needs for its content artifacts |
| `0.10.0` | `OSSClient.put_object` also takes a file path: MD5 and upload read the file in 1 MiB pieces, with `Content-Length`, and a retry resends it whole. For `mib-ingestion#75`, whose largest source is 451 MB |
| `0.11.0` | `OSSClient.delete_object`, and `list_objects` / `iter_objects` (ListObjects, paged by marker, parsed into `ObjectEntry` key / last-modified / size). For `mib-ingestion`'s sweep of superseded text objects in a size-limited bucket |
| `0.12.0` | `visitor_ip(request)`: the visitor's address from `CF-Connecting-IP` behind Cloudflare, or `None`; never the peer address. For the download audit's `request_ip` and the anonymous per-IP backstop (`mib-infra#46`) |
| `0.13.0` | `mib_shared.guest`: the anonymous visitor's token (`mint_guest_token`, `verify_guest_token`, `guest_id` over `X-Guest-Token`) and the daily allowance (`consume`, `release`, `status` over four Redis set commands, resetting at 00:00 WIB, failing closed with `AllowanceUnavailable`). For the guest chat allowance, the search teaser and the cookie (`mib-ai#2`, `mib-regulations#34`, `mib-web#17`) |
| `0.13.1` | `JWKSCache` requests the absolute `jwks_url` so httpx does not append a trailing slash that FastAPI 307s away from the published endpoint (#36) |
| `0.14.0` | `TracingMiddleware` logs one `request_completed` line per request (method, path, status, `duration_ms`, with the bound `trace_id`), so a handled 401, 403, 429 or 503 is found under the reference a user quotes. `/health`, `/ready` and `/metrics` are skipped (#38). Also `mib-check-function-comments`: fails the build on a `#` comment inside a function body, so the docstring carries it; tool directives are exempt |
| `0.15.0` | `mib_shared.features`: the feature switches behind `FEATURES_OFF` (`parse_features_off` validates a comma-separated list against the fixed `FEATURES` and fails on an unknown name; `require_feature` is a FastAPI dependency that answers 404 while a feature is off; `feature_enabled`). One list in `mib-infra`, read the same way by every service (`mib-infra#107`) |
| `0.16.0` | `mib_shared.generation.GenerationCaller`: one bounded call against an OpenAI-compatible chat-completions endpoint, extracted out of `mib-ai`'s client. `complete` returns a `Completion` (the text and its `Usage`, input and output tokens, or None when the response has none), the timeout and retry policy are the caller's with a per-call timeout override, `temperature`, `max_tokens` and the pool size are optional, the reasoning tokens are counted inside the output, and a failure is one of `GenerationUnavailable`, `PermanentGenerationError` or `TransientGenerationError`, which carry the HTTP `status_code` when there was one. No key, model name or prompt lives here. For `mib-ai` and the cleanup and correction jobs of `mib-ingestion` (`mib-shared#28`) |
| `0.16.1` | `JWKSCache` honours the JWKS response's `Cache-Control: max-age` (`no-store`, `no-cache` and `0` count as the shortest lifetime), between `min_refresh_interval` and the new `max_ttl_seconds` (3600 s), with `ttl_seconds` as the fallback. The issuer can now shorten the propagation window ahead of a key rotation (`mib-shared#12`, FR-SSO-02). Nothing changes until `mib-identity` sends the header |
| `0.17.0` | A receiver can hold the SHA-256 of a caller's service token instead of the token: `MIB_SERVICE_TOKEN_SHA256_<NAME>` (comma-separated for a rotation overlap). A compromised receiver no longer holds a credential it can present as that caller. `MIB_SERVICE_TOKEN_<NAME>` is still accepted, so each service moves over on its own (`mib-infra#114`) |
| `0.17.1` | `JWKSCache.warm()` that found no keys no longer leaves the process not-ready until a restart: a background task retries once per `min_refresh_interval` (no backoff, never ahead of an attempt a request made) until keys load, then ends; `aclose()` cancels it. `/ready` still reads a flag and makes no call; `has_keys`, fail-static and the TTL are unchanged (`mib-shared#47`, FR-SSO-02, FR-BE-18) |
| `0.17.2` | `JWKSCache.aclose()` no longer raises "attached to a different loop" when the retry task belongs to another event loop (a module-level cache shut down by a later test client): it cancels that task thread-safely instead of awaiting it, and `warm()` replaces a retry task left by a closed loop (`mib-shared#47`, `mib-regulations#141`) |
| `0.18.0` | `GenerationCaller.complete(json_schema=...)` sends `response_format: {"type": "json_schema", "strict": true}`, so the reply must match the schema. `json_output` (`json_object`) accepts any JSON value, and `qwen3.7-flash` answered the mib-ai chat with a bare list (`[2025]`) in up to a third of long calls; with the answer schema it returned the object in 90 of 90 |
| `0.19.0` | `make_slug(text, *, fallback, max_length=120)`: one rule that turns a title into a URL slug (ASCII, diacritics folded, runs of other characters become one `-`, cut on a `-`, `fallback` then `dokumen` when nothing is left). Pure; uniqueness is the caller's job |
| `0.20.0` | `GenerationCaller.read_image(png, prompt, *, model, max_tokens, presence_penalty, min_pixels, max_pixels, timeout)`: one OCR call that sends a PNG as a base64 data URL through the same bounded, traced client; `max_tokens` and `presence_penalty` apply to that call only. `Completion.truncated` is true when an answer stopped at `max_tokens` (`finish_reason` "length"), for `complete` too |
| `0.21.0` | `mib_shared.fake_oss` (`mib-fake-oss`): a stdlib-only stand-in for the OSS bucket for local development, with objects as plain files, optional signature checks, and `serve`, `seed` and a capped `pull`. Also requires `opentelemetry-api>=1.46.1` (fastapi 0.165.1 breaks on 1.46.0) |
| `0.22.0` | `fake_oss`: a key that is also a folder of other keys (`v1/source/{id}` and `v1/source/{id}/annexes/x`) is stored as `{key}.__obj` beside the folder, as an OSS backup copied to disk has it; listings read one cached key index instead of walking the folder per page, and `POST /_refresh` re-reads the folder after files are added by hand |
| `0.23.0` | `mib_shared.features.FeatureSwitches`: the switched-off features read live (`mib-shared#60`). A loader's answer (`http_features_loader` asks `mib-identity`'s `GET /internal/v1/features` with the service credential; `mib-identity` passes its own database read) is cached `cache_seconds`, one load at a time, and joined with `FEATURES_OFF`, which stays a force-off. A failed load keeps the last answer and is retried after the same interval; with no answer yet every feature is off (fail closed); a loaded name outside `FEATURES` is dropped and logged `feature_unknown`. `require_feature` also takes a `FeatureSwitches` or an async callable |
| `0.24.0` | Removes `parse_features_off` and `FeatureSwitches(force_off=...)`: `FEATURES_OFF` is no longer read by any service (`mib-identity#119`), so nothing called them. `FeatureSwitches.off()` is the loader's answer alone. A service still on `0.23.0` that passes `force_off` must drop it when it bumps |

### Migrating to a published wheel later

The tarball pin is not a dead end. What makes a later move cheap is that the
**version** is the interface, not the transport:

1. Add a release workflow here that triggers on a tag push and publishes to PyPI.
   Consumers are untouched until they choose to move.
2. Each service then switches one line, whenever it suits — the wheel carries the
   same version the tag did, so there is nothing to renumber and no cutover:

   ```toml
   "mib-shared @ https://github.com/.../v0.2.0.tar.gz",  # before
   "mib-shared==0.2.0",                                  # after
   ```

Note that **GitHub Packages has no Python registry** — it hosts npm, Maven,
NuGet, RubyGems and containers — so the realistic targets are PyPI (public, no
credential for consumers, publish token needed here) or a private index such as
CodeArtifact or Artifactory (a credential for every consumer, which is the thing
going public just removed). PyPI would also mean claiming the `mib-shared` name,
which is not reserved today.

Pinning commit SHAs or vendoring the source would both break the version-as-
interface property, which is why neither is used: a SHA has no version identity
to migrate, and a vendored copy has none at all.

## Authentication

Every service verifies tokens **locally** against mib-identity's published key —
no network hop per request (`FR-SSO-02`):

```python
from typing import Annotated
from fastapi import Depends
from mib_shared import JWKSCache, Principal, require_capability

keys = JWKSCache(jwks_url=settings.identity_jwks_url)

Searcher = Annotated[
    Principal,
    Depends(require_capability("regulations.search", keys=keys,
                               audience=settings.service_name,
                               issuer=settings.jwt_issuer)),
]

@router.get("/search")
async def search(principal: Searcher) -> dict:
    ...
```

Three rules the library enforces rather than trusting callers to remember:

- **Only asymmetric algorithms.** `HS256` with a public key is the classic
  confusion attack — the verifier treats the *published* key as a shared secret,
  so anyone who can read it can mint tokens. `none` likewise. The header's `alg`
  is checked against an allowlist, not obeyed.
- **`audience` is required, not optional.** A separate administrator audience is
  what makes an admin token refused by public endpoints and vice versa
  (`FR-SSO-11`), and that only works if every call states which audience it is.
- **Entitlement is per capability, never a plan name** (`FR-SSO-03`). A token
  claiming `plan: "enterprise"` grants nothing. Plans are versioned rows whose
  capability set changes without a release; an endpoint checking a plan name
  silently makes that untrue.

Missing token → **401** with `WWW-Authenticate`. Authenticated but lacking the
capability → **403**, because re-authenticating would not help and sending the
client to log in again is a loop that cannot succeed.

### Key caching

`JWKSCache` turns key management into a caching problem with three traps, each
handled deliberately:

| Trap | Handling |
|---|---|
| **Rotation** | An unknown `kid` triggers a refresh even when the cache is fresh — otherwise a rotation is invisible for a whole TTL |
| **Stampede** | Fetch attempts are rate limited, so random `kid`s cannot be used to amplify one request into an outbound call |
| **Identity down** | A failed refresh **fails static**: keep verifying with cached keys. Only an empty cache rejects. An identity outage must not take every service's authentication with it — that is the point of verifying locally |

One operational rule follows from the cooldown: **publish a key, then start
signing with it.** Identity should add a key to the JWKS and wait longer than
`min_refresh_interval` before issuing tokens against it. Then no cooldown length
can cause a spurious rejection.

Identity can set that cadence itself: `JWKSCache` takes a JWKS response's `Cache-Control: max-age` as the
lifetime of the keys it delivered, in place of `ttl_seconds`, kept between `min_refresh_interval` and
`max_ttl_seconds` (default one hour). `no-store`, `no-cache` and `max-age=0` therefore mean the shortest
lifetime allowed, never a fetch per request, and a missing or unreadable header leaves `ttl_seconds`.

### Endpoints that serve visitors and members alike

`bearer_principal` refuses a caller with no token. Some endpoints must not — a
regulation page shows a preview to anyone and the full text to a subscriber
(`FR-REG-05`, `FR-REG-20`). That is `optional_principal`:

```python
maybe_caller = optional_principal(keys=keys, audience=AUDIENCE, issuer=ISSUER)

@router.get("/regulations/{id}")
async def detail(who: Annotated[Principal | None, Depends(maybe_caller)]):
    return full_text(id) if who and who.has("regulations.read") else preview(id)
```

**No credential is anonymous; a credential that does not verify is still a 401.**
The asymmetry is the point:

- No `Authorization` header means a visitor. Nothing was claimed, nothing failed.
- A caller who presents a token is *asserting an identity*. If that assertion is
  false — expired, wrong audience, bad signature — serving the visitor view hides
  the reason. The user gets a page that has forgotten them with no explanation,
  the front end never learns to refresh, and someone probing with junk tokens
  gets a uniformly friendly response.

An expired token on a public page therefore returns 401 rather than quietly
rendering the preview. That is the right way round: a client that handles 401 by
refreshing and retrying recovers; a silent downgrade never does.

### Readiness, when identity is unreachable

Two different states, and only one of them is a readiness failure:

| | Can it verify? | `/ready` |
|---|---|---|
| Never fetched the keys | no | **not ready** |
| Fetched, identity now down | yes, from cache | ready |

`JWKSCache.has_keys` is that distinction, so a readiness probe is one line:

```python
ReadinessCheck("identity_keys", lambda: keys.has_keys)
```

Call `await keys.warm()` in the app's lifespan. It is best-effort and never
raises: a service that cannot reach identity while starting should come up and
report itself unready, so an operator reads `/ready` rather than watching a
container restart every few seconds. It also removes the first-request fetch cost
after a deploy.

### Service-to-service (`FR-BE-20`)

Being on the internal network is not authentication — a compromised container is
on it too:

```python
from mib_shared import ServiceCaller, require_service, service_call_headers

# In mib-retrieval: callable by mib-ai and nothing else (FR-BE-22).
Caller = Annotated[ServiceCaller, Depends(require_service({"mib-ai"}))]

@router.post("/internal/v1/retrieve")
async def retrieve(caller: Caller) -> dict:
    ...

# In mib-ai, calling it:
await client.post("/internal/v1/retrieve", json=payload,
                  headers=service_call_headers("mib-ai"))
```

Credentials come from `MIB_SERVICE_TOKEN_SHA256_<CALLER>` environment variables (the hex
SHA-256 of the caller's token, so a receiver cannot present it as that caller) or, still
accepted, `MIB_SERVICE_TOKEN_<CALLER>` (the token itself). They are compared in constant time. Every failure — unknown caller, missing credential,
wrong token, or an authentic service that is not on this endpoint's allowlist —
returns the **same** 403, so a caller cannot enumerate which services exist or
which are configured.

## Tracing and the error envelope

Every service mounts the middleware and the handlers, in this order:

```python
from mib_shared import TracingMiddleware, install_error_handlers

app.add_middleware(TracingMiddleware)   # extracts/starts the trace, echoes the ids
install_error_handlers(app)             # one error shape, carrying trace_id
```

`TracingMiddleware` continues an inbound `traceparent` (Traefik starts it at the
edge) or begins a trace, binds `trace_id`/`span_id`/`request_id` onto every log
line for the request, and echoes them back as `x-trace-id`, `x-request-id` and
`traceparent` — on successes too, since the reference a user quotes to support
has to exist before anything goes wrong (FR-BE-12).

### Outbound calls

`TracedAsyncClient` is the only sanctioned way to call another service. It
carries a timeout, a bounded retry, a defined fallback, and `traceparent`
propagation as one unit (FR-BE-21, FR-BE-25):

```python
from mib_shared import TracedAsyncClient

client = TracedAsyncClient("http://mib-retrieval:8000", service="retrieval")

# Degrades instead of failing: a Qwen outage becomes lexical search, not a 500.
hits = await client.post(
    "/internal/retrieve",
    json={"q": prompt},
    fallback=lambda cause: None,
)
```

Retries apply to idempotent methods only. A `POST` is retried **only** when the
caller declares `idempotent=True` — repeating a POST that already created a
subscription is worse than failing it. Use `TracedClient` (sync) in workers and
one-shot jobs, never inside an async handler.

### Across a queue hop

A background job runs in another process, later, so the trace has to be carried
on the job record (FR-BE-13):

```python
from mib_shared import restored_trace, trace_carrier

job.trace = trace_carrier()             # at enqueue, inside the request

with restored_trace(job.trace):         # in the worker
    do_the_work()                       # same trace_id, its own span
```

### Timeouts are enforced, not requested

The package ships a check that every service's CI runs over its own source:

```bash
mib-check-timeouts src app
```

It fails the build on any `httpx`/`requests` call or client built without a
timeout. Ruff cannot express this, and review misses it exactly once — which is
all it takes. A deliberate exception is marked in the source with
`# mib: timeout-ok`.

### No comment inside a function

A second check keeps function bodies free of `#` comments:

```bash
mib-check-function-comments app tests
```

What the code needs said goes in the function's docstring, kept compact; a comment
in the middle of a body drifts from the code it describes. Tool directives
(`# noqa`, `# type:`, `# pragma:`, `# fmt:`, `# ruff:`, `# pyright:`, `# mypy:`,
`# pylint:`, `# nosec`, `# mib: timeout-ok`) stay. Module- and class-level comments
are not checked, and Alembic `migrations/` stay out of the targets.

## Ops endpoints

Services build `/health` and `/ready` from this library so both behave
identically everywhere:

```python
from mib_shared import ReadinessCheck, build_ops_router, with_connect_timeout

def check_database() -> bool | None:
    if not settings.database_url:
        return None  # no such dependency here — not a failure
    engine = create_engine(with_connect_timeout(settings.database_url))
    ...

app.include_router(
    build_ops_router(
        service_name=settings.service_name,
        version=settings.version,
        checks=[ReadinessCheck("database", check_database)],
    )
)
```

> **Boundary rule:** if a change to this library forces every service to redeploy for a *domain* reason, the change does not belong here.

### Rotating a service credential

`MIB_SERVICE_TOKEN_<NAME>` and `MIB_SERVICE_TOKEN_SHA256_<NAME>` may hold **several
comma-separated values, and all of them are accepted** (a digest is the hex SHA-256 of
a token, `printf %s "$TOKEN" | sha256sum`). That exists for one reason: rotating a shared secret
otherwise requires both sides to restart at the same instant, and there is no
such instant.

With an overlap window every step is safe:

```bash
# 1. the receiver accepts both, old first so nothing in flight breaks
MIB_SERVICE_TOKEN_MIB_AI=old-token,new-token     # restart the receiver

# 2. the caller starts presenting the new one
MIB_SERVICE_TOKEN=new-token                      # restart the caller

# 3. the receiver stops accepting the old one
MIB_SERVICE_TOKEN_MIB_AI=new-token               # restart the receiver
```

At no point is a live caller presenting something the receiver refuses. Skipping
the overlap means a window where one side has rotated and the other has not, and
every call in it fails.

Empty entries are dropped, so a trailing comma or a half-edited variable cannot
become a credential that matches the empty string — which is exactly what a
caller presenting no token sends.

Every candidate is compared, and the comparisons are deliberately **not**
short-circuited on the first match: stopping early would make the number of
comparisons depend on which position matched, and that is observable.

## Migrations

For the four services that own a schema — `mib-identity`, `mib-ai`,
`mib-ingestion`, `mib-rag`. Their `migrations/env.py` files were byte-identical
except for which schema and version table they named; this is that, once.

```python
# migrations/env.py
from mib_shared.migrations import run_migrations
from app.tables import metadata

run_migrations(metadata=metadata)
```

```python
# app/tables.py
from mib_shared.migrations import schema_metadata

metadata = schema_metadata("identity")   # naming convention comes with it
users = Table("users", metadata, ...)
```

`run_migrations` reads `DATABASE_URL`, takes the schema from `metadata.schema`,
and configures autogenerate. Pass `version_table=` only where two services share
a schema: mib-ai keeps `alembic_version_ai` in `identity` so its history does not
collide with mib-identity's.

**Import it explicitly.** `mib_shared/__init__.py` does not, because this module
needs SQLAlchemy and Alembic and the three services without migrations should not
inherit them. Declare `mib-shared[migrations]` where you use it.

### The one thing not to get wrong

`include_schemas=True` makes Alembic reflect the whole database, and **anything
it reflects but cannot find in `target_metadata` it proposes to DROP.** One schema
here has two owners: `ai_summary_events` and `ai_summaries` belong to mib-ai but
live in `identity` (`FR-BE-15`). So without a filter, autogenerate in
mib-identity emits `drop_table` for mib-ai's tables, and autogenerate in mib-ai
emits `drop_table` for `users`. Migrations run automatically on deploy, so that
is data loss on the next release, not something review catches.

`migration_options` installs `own_tables_only(metadata)` for exactly this reason.
Every adopting service should keep two tests: one asserting the filter suppresses
the drops, and one asserting that **removing** it brings them back. A safety test
that passes vacuously is worse than none, because it reports a control that is
not holding. `mib-identity/tests/test_schema.py` is the reference.

### What the naming convention is for

`NAMING_CONVENTION` reproduces the names PostgreSQL picks itself — `users_pkey`,
`sso_sessions_user_id_fkey`, `plans_code_key`. That is deliberate and load
bearing: it lets a service with hand-written DDL adopt metadata and regenerate
its baseline with **no** change to the schema, which is what makes the
regeneration reviewable. It also means a constraint added later without an
explicit name still gets a name Alembic knows, so a later migration can drop it.

Changing these patterns invalidates every adopting service's
schema-equivalence proof at once. `tests/test_migrations.py` pins them.

### What autogenerate will not do for you

- **A rename reads as a drop plus an add.** The generated migration applies
  cleanly and destroys the column's data. Rewrite it as
  `op.alter_column(..., new_column_name=...)`.
- Extensions (`CREATE EXTENSION vector`), schema creation, triggers, grants and
  data migrations are invisible to it. `run_migrations(create_schema=True)`
  handles the schema for a fresh dev database; the rest is hand-written.

Table definitions stay in the owning service. They are domain, and holding them
here would make every schema change a shared release plus a pin bump in seven
repos (§8.3).

## Conventions

- Config comes from the environment only — never commit secrets (NFR-12). A service has no
  `.env.example` of its own: its variables are set in `mib-infra/services/<name>/compose.yml`,
  with their values in `mib-infra/.env.example`, so a value that must be chosen on purpose
  has no default to be left at. To run outside Docker, export them in your shell or a
  gitignored `.env`.
- Cross-service calls go over HTTP against another service's published API,
  never its database (FR-BE-14). Every outbound call has a timeout, bounded
  retry, and a defined fallback (FR-BE-21) — enforced by `mib-check-timeouts`
  in CI, not by review.
- Cross-cutting mechanics (token verification, error envelope, telemetry, traced
  HTTP client) will be consumed from the `mib-shared` library (§8.3).
- Readiness probes are **bounded and off the event loop**. A sync driver call
  belongs in a `ReadinessCheck`, which runs it in a worker thread under a
  timeout; `/ready` answers 503 rather than hanging, and `/health` keeps
  answering while a dependency is down (FR-BE-18, OPS-17).
