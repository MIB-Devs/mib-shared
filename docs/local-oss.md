# Local file storage

A stand-in for Alibaba OSS, so development never touches the real bucket.

[Back to the README](../README.md)

## Local OSS (no outbound traffic)

The real bucket bills for egress, so development never points at it. `mib_shared.fake_oss`
is a stand-in for the object API `OSSClient` uses (GET / HEAD / PUT / DELETE and
ListObjects), standard library only. Objects are **plain files**: the key
`v1/text/{id}/{hash}` is `{data-dir}/objects/v1/text/{id}/{hash}`, its content type is in
`{data-dir}/meta/`, and a file you drop in by hand gets its type from its extension.
Bodies stream to and from disk, so a 450 MB source needs no more memory than a small one.
A key that is also a folder of other keys (`v1/source/{id}`, with its annexes below it) is
stored as `{key}.__obj` beside the folder.

```bash
mib-fake-oss --port 8000 --data-dir D:/mib-oss-data     # any folder, outside Docker
mib-fake-oss --bucket mib-dev --access-key dev-id:dev-secret   # also verify signatures
```

Then set `OSS_ENDPOINT=http://localhost:8000` (in compose: `http://fake-oss:8000`) and any
key pair. Without `--access-key` every signature is accepted; with it, a bad signature is
a 403 as on the real bucket. `Content-MD5` is always checked. Extras: `GET /health`,
`GET /_keys`, `POST /_refresh` (needed after you add files by hand while it runs) and
`POST /_reset`, which **deletes every object in the folder**. In compose, bind-mount the same folder:
`volumes: ["D:/mib-oss-data:/data"]` with `--data-dir /data --host 0.0.0.0`.

**Filling it.** The data is the client's documents: keep the folder out of git.

```bash
mib-fake-oss seed ./samples --data-dir D:/mib-oss-data --prefix v1/src/   # a local folder
mib-fake-oss pull --prefix v1/text/ --data-dir D:/mib-oss-data            # dry run
mib-fake-oss pull --prefix v1/text/ --data-dir D:/mib-oss-data --yes      # download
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
