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

What each version added is in [docs/releasing.md](docs/releasing.md).
