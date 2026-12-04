"""External-framework subprocess backends (Hermes Agent, OpenClaw)."""

from alp.evals.backends.external.hermes_agent import HermesBackend
from alp.evals.backends.external.openclaw import OpenClawBackend

__all__ = ["HermesBackend", "OpenClawBackend"]
