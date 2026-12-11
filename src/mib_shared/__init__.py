"""mib-shared — versioned cross-cutting library (PRD §8.3).

This library carries ONLY cross-cutting mechanics: token verification, the
standard error envelope, telemetry and trace propagation, bounded readiness
probes, and the traced HTTP client. It must never carry domain logic or ORM
models — a shared library that knows about regulations is a distributed
monolith wearing four containers.
"""
__version__ = "0.23.0"

from mib_shared.auth import (
    ALLOWED_ALGORITHMS,
    Principal,
    ServiceCaller,
    bearer_principal,
    has_capability,
    optional_principal,
    require_capability,
    require_service,
    service_call_headers,
    verify_access_token,
)
from mib_shared.embeddings import (
    MAX_EMBEDDING_BATCH,
    EmbeddingCaller,
    EmbeddingError,
    PermanentEmbeddingError,
    TransientEmbeddingError,
)
from mib_shared.errors import ErrorEnvelope, install_error_handlers
from mib_shared.features import (
    FEATURES,
    FeaturesUnavailable,
    FeatureSwitches,
    UnknownFeatureError,
    feature_enabled,
    http_features_loader,
    parse_features_off,
    require_feature,
)
from mib_shared.generation import (
    Completion,
    GenerationCaller,
    GenerationError,
    GenerationUnavailable,
    PermanentGenerationError,
    TransientGenerationError,
    Usage,
)
from mib_shared.guest import (
    GUEST_COOKIE,
    GUEST_TOKEN_HEADER,
    Allowance,
    AllowanceUnavailable,
    guest_id,
    mint_guest_token,
    verify_guest_token,
)
from mib_shared.http_client import (
    DEFAULT_TIMEOUT,
    RetryBudgetExceeded,
    RetryPolicy,
    TracedAsyncClient,
    TracedClient,
)
from mib_shared.keys import JWKSCache, KeyUnavailable, StaticKey
from mib_shared.oss import ObjectEntry, ObjectListing, OSSClient
from mib_shared.readiness import (
    ReadinessCheck,
    ReadinessReport,
    build_ops_router,
    evaluate_readiness,
    with_connect_timeout,
)
from mib_shared.slug import make_slug
from mib_shared.telemetry import configure_logging, get_logger
from mib_shared.tracing import (
    TraceContext,
    TracingMiddleware,
    context_from_scope,
    current_context,
    new_trace_context,
    parse_traceparent,
    restored_trace,
    trace_carrier,
    trace_context,
)
from mib_shared.visitor import VISITOR_IP_HEADER, visitor_ip

__all__ = [
    "FEATURES",
    "FeatureSwitches",
    "FeaturesUnavailable",
    "ALLOWED_ALGORITHMS",
    "DEFAULT_TIMEOUT",
    "GUEST_COOKIE",
    "GUEST_TOKEN_HEADER",
    "MAX_EMBEDDING_BATCH",
    "VISITOR_IP_HEADER",
    "Allowance",
    "AllowanceUnavailable",
    "Completion",
    "EmbeddingCaller",
    "EmbeddingError",
    "ErrorEnvelope",
    "GenerationCaller",
    "GenerationError",
    "GenerationUnavailable",
    "JWKSCache",
    "KeyUnavailable",
    "ObjectEntry",
    "ObjectListing",
    "OSSClient",
    "PermanentEmbeddingError",
    "PermanentGenerationError",
    "Principal",
    "ReadinessCheck",
    "ReadinessReport",
    "RetryBudgetExceeded",
    "RetryPolicy",
    "ServiceCaller",
    "StaticKey",
    "TraceContext",
    "TracedAsyncClient",
    "TracedClient",
    "TracingMiddleware",
    "UnknownFeatureError",
    "TransientEmbeddingError",
    "TransientGenerationError",
    "Usage",
    "bearer_principal",
    "build_ops_router",
    "configure_logging",
    "context_from_scope",
    "current_context",
    "evaluate_readiness",
    "feature_enabled",
    "http_features_loader",
    "get_logger",
    "guest_id",
    "has_capability",
    "install_error_handlers",
    "make_slug",
    "mint_guest_token",
    "new_trace_context",
    "optional_principal",
    "parse_features_off",
    "parse_traceparent",
    "require_capability",
    "require_feature",
    "require_service",
    "restored_trace",
    "service_call_headers",
    "trace_carrier",
    "trace_context",
    "verify_access_token",
    "verify_guest_token",
    "visitor_ip",
    "with_connect_timeout",
]
