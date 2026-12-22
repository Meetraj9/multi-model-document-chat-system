"""Traces in MLflow, for services that install the "tracing" extra of this package."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import mlflow
from mlflow.entities import NoOpSpan, Span, SpanType
from mlflow.exceptions import MlflowException

from docchat_core.settings import CoreSettings

logger = logging.getLogger(__name__)


def configure_tracing(settings: CoreSettings) -> bool:
    """Returns False if no traces will be written, which never stops the service."""
    if settings.mlflow_tracking_uri is not None:
        mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
        try:
            mlflow.set_experiment(settings.mlflow_experiment)
            return True
        except MlflowException:
            logger.exception("MLflow cannot be reached, so nothing is traced until a restart")
    mlflow.tracing.disable()
    return False


@contextmanager
def trace(
    name: str,
    *,
    request_id: str,
    session_id: str,
    inputs: dict[str, object],
    user_id: str | None = None,
) -> Iterator[Span]:
    """One unit of work. Traces of the same session, such as a conversation, are shown together."""
    with mlflow.start_span(name, span_type=SpanType.CHAIN) as span:
        span.set_inputs(inputs)
        if not isinstance(span, NoOpSpan):
            mlflow.update_current_trace(
                client_request_id=request_id, session_id=session_id, user=user_id
            )
        yield span
