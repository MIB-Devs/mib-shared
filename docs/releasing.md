# Releasing

How to cut a version, how services pin it, and what each version added.

[Back to the README](../README.md)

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

Use the new version's number in both places. Services move by changing the tag in their own
`pyproject.toml`, each when it needs to, so they are not all on the same version.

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
| `0.4.0` | `mib_shared.migrations`: shared Alembic naming convention, options, and the `own_tables_only` autogenerate filter (#13) |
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
| `0.25.0` | `fake_oss` takes a base folder (`serve --base-dir`, `ObjectStore(data_dir, base_dir)`): reads fall back to it, writes and deletes stay in the data folder, and `POST /_reset` shows the base again (`mib-shared#64`). Nothing changes without it |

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
which this project has not reserved.

Pinning commit SHAs or vendoring the source would both break the version-as-
interface property, which is why neither is used: a SHA has no version identity
to migrate, and a vendored copy has none at all.
