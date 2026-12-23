# mib-shared

A Python library with the plumbing every MIB service needs, so that each one does it the same way:
checking login tokens, error responses, logs and tracing, health checks, and calls to other services.

It is not a service. Each service installs one released version of it.

Part of the [MIB Platform](https://github.com/MIB-Devs/.github#readme). Built with Python 3.12.

## Run it

Set up the workspace once with [Getting started](https://github.com/MIB-Devs/.github/blob/main/docs/getting-started.md), which installs this library so that services
use your local copy. Then, from this folder, in Git Bash:

```bash
../.venv/Scripts/python.exe -m pytest -q
```

On macOS or Linux, use `../.venv/bin/python`.

## Where the code is

In `src/mib_shared/`:

| Folder or file | What is in it |
|---|---|
| `auth.py`, `keys.py` | Check user tokens and service credentials |
| `errors.py`, `tracing.py`, `telemetry.py` | Error responses, request tracing and logs |
| `http_client.py` | Calls to other services, with timeouts and retries |
| `readiness.py` | `/health` and `/ready` |
| `migrations.py` | Shared migration setup |
| `oss.py`, `fake_oss.py` | File storage, and its local stand-in |
| `generation.py`, `embeddings.py` | Calls to the AI models |
| `features.py`, `guest.py` | Feature switches and visitor limits |

## When something breaks

| What you see | Look here |
|---|---|
| A service rejects every token | [Authentication](docs/authentication.md): can it reach the keys from `mib-identity`? |
| One service gets 403 from another | [Service credentials](docs/authentication.md#service-to-service-fr-be-20) |
| A service stays "not ready" | [Health endpoints](docs/ops-endpoints.md) |
| Your change here has no effect in a service | The service uses a released version; see [Releasing](docs/releasing.md) |

Not sure it is this repository? Start with [Troubleshooting](https://github.com/MIB-Devs/.github/blob/main/docs/troubleshooting.md).

## More detail

- [Releasing](docs/releasing.md): cutting a version, and what each one added
- [Authentication](docs/authentication.md): user tokens and service credentials
- [Tracing, errors and outbound calls](docs/tracing-and-errors.md): following a request, and calling another service
- [Health endpoints](docs/ops-endpoints.md): readiness checks and credential rotation
- [Migrations](docs/migrations.md): shared Alembic setup
- [Local file storage](docs/local-oss.md): working without the real bucket

## Rules to know

- Plumbing only. No business rules and no database tables.
- This repository is **public**. Never put anything private in it.
- Never move or reuse a tag. Fix a mistake with a new version.

Requirements: §8.3 in the [PRD](https://github.com/MIB-Devs/.github/blob/main/PRD.md).
