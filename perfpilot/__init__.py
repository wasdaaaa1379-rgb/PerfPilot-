"""PerfPilot V1.0 core package."""

from perfpilot import benchmarks, drc, geometry_kernel, ingestion, library, solver
from perfpilot.models import SCHEMA_VERSION, ProjectDocument, compute_candidate_content_hash, format_pin_label

__version__ = "0.1.0"

__all__ = [
    "SCHEMA_VERSION",
    "ProjectDocument",
    "__version__",
    "benchmarks",
    "compute_candidate_content_hash",
    "format_pin_label",
    "geometry_kernel",
    "ingestion",
    "library",
    "solver",
]
