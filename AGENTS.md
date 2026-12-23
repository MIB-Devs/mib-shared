# mib-shared

Rules for this repo that cause real bugs when broken. Read the platform rules first:
[`.github/AGENTS.md`](https://github.com/MIB-Devs/.github/blob/main/AGENTS.md) (the `.github` clone beside this one).
What the repo does and where to look when it fails is in the [README](README.md).

A new rule for this repo goes here, with a one-line version in the platform file.

## Rules that bite

**`:latest` moves only on a release tag** (`mib-shared#45`): `publish-image.yml` adds `latest` only when the tag has
no `-`. Nothing pins `latest` (`mib-infra` pins explicit tags and `deploy.sh` writes
the digest).

## What arrived in which mib-shared version

The version a service uses is the tarball tag in its own `pyproject.toml`; it is not copied here. Services
are not all on the same one, so check the pin before using a newer feature, and bump it if needed.

`v0.19.0` (13 Nov 2026, `mib-shared#51`, PR #52): `mib_shared.slug.make_slug(text, *, fallback, max_length=120)`, the one rule for a regulation or putusan `url_slug` (lower-case ASCII, one `-` per run of other characters, cut on a `-`, fallback then `dokumen`; never numbers a collision, the caller does). The text it is given is `{type} {number} tahun {year}` for a regulation and the case number for a putusan (decided 13 Nov, JDIH style, not the title).

`v0.17.0` (30 Oct 2026, `mib-infra#114`): `MIB_SERVICE_TOKEN_SHA256_<NAME>`, a receiver verifies a service token from its digest.

`v0.24.0` (13 Dec 2026, `mib-shared#62`): `parse_features_off` and `force_off` removed.

`v0.23.0` (13 Dec 2026, `mib-shared#60`): `FeatureSwitches`, the fetch-and-cache of the switched-off names (fail closed until the first answer, last answer kept on failure), and `require_feature` taking an async source.

`v0.15.0` (27 Oct 2026, `mib-infra#107`): `mib_shared.features` and `require_feature`.

`v0.14.0` (20 Oct 2026): `TracingMiddleware` logs one `request_completed` line per request (`mib-shared#38`), so a handled 401/403/429/503 is found under its `trace_id` in Loki. Before it, only an unhandled exception was logged with the trace, and uvicorn's plain-text access line has none. `/health`, `/ready` and `/metrics` are not logged.

`v0.13.1` (20 Oct 2026, `mib-shared#36`, PR #37): `JWKSCache` can fetch keys from a real identity. On `v0.13.0`
it asked for `…/jwks/`, got a 307, and every authenticated call was a 401.

`v0.13.0` (17 Oct 2026): `mib_shared.guest`. `v0.12.0` (14 Oct 2026): `visitor_ip`. `v0.11.0` (10 Oct 2026):
`delete_object` and `iter_objects`. `v0.10.0` (10 Oct 2026): `put_object` from a file. `v0.9.0` (6 Oct 2026):
`OSSClient.put_object`.
