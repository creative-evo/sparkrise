"""Public plan observation factory; SQL belongs to its private adapter."""

from sparkrise.modules.plan.infrastructure.adapters.run_observation import build_run_observation

__all__ = ["build_run_observation"]
