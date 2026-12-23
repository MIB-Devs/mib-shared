# Tracing, errors and outbound calls

How a request is followed across services, and how to call another service.

[Back to the README](../README.md)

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
from mib_shared import TracedAsyncClient, service_call_headers

client = TracedAsyncClient("http://mib-retrieval:8000", service="retrieval")

# Degrades instead of failing: the caller gets None and decides, not a 500.
hits = await client.post(
    "/internal/v1/retrieve",
    json={"prompt": prompt, "corpus": "regulation"},
    headers=service_call_headers("mib-ai"),
    fallback=lambda cause: None,
)
```

A call made outside a request (a worker, a one-shot job) starts a trace of its own, but the
caller's log lines do not join it. Wrap the run in `trace_context(new_trace_context())` for that.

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
`# pylint:`, `# nosec`, `# isort:`, `# mib: timeout-ok`) stay. Module- and class-level comments
are not checked, and Alembic `migrations/` stay out of the targets.
