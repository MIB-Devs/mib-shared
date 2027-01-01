# Authentication

Checking user tokens and service credentials.

[Back to the README](../README.md)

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

A warm-up that finds no keys is retried in the background (`mib-shared#47`): one attempt per `min_refresh_interval` (30 s)
until keys load, never right behind an attempt a request made, then it stops; `aclose()` cancels it. `/ready` only reads a
flag and makes no call.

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
which are configured. A receiver should hold the digest: with the token itself, a compromised
receiver could call other services as that caller (`mib-infra#114`).
