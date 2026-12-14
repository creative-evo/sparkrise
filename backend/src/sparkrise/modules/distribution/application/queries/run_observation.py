"""distribution-owned workflow template reader; no cross-owner SQL/session."""

from sparkrise.common.workflow_read import WorkflowObservationReader


def build_run_observation(engine):
    return WorkflowObservationReader(engine, "distribution")
