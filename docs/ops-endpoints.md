# Health endpoints

`/health`, `/ready`, and rotating a service credential.

[Back to the README](../README.md)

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

## Rule

- Readiness probes are **bounded and off the event loop**. A sync driver call
  belongs in a `ReadinessCheck`, which runs it in a worker thread under a
  timeout; `/ready` answers 503 rather than hanging, and `/health` keeps
  answering while a dependency is down (FR-BE-18, OPS-17).
