"""fanout_engine: Composable async engine for cheap, large, single- or multi-provider LLM swarms."""

from .analysis import analyze_disagreement
from .engine import AgentTask, SwarmEngine, TaskOutcome
from .models import (
    ModelSpec,
    allocate_weighted_models,
    estimate_call_cost,
    load_dotenv_candidates,
    parse_model_panel,
    parse_model_spec,
)
from .modes import load_resolver_hook, run_best_of_n, run_evolve, run_map, run_sim
from .parsing import extract_json, validate_json_schema
from .traces import TraceStore, audit_traces, format_audit_report
from .transport import AIMDLimiter, CallResult, SpendGuard

__all__ = [
    "AIMDLimiter",
    "AgentTask",
    "CallResult",
    "ModelSpec",
    "SpendGuard",
    "SwarmEngine",
    "TaskOutcome",
    "TraceStore",
    "allocate_weighted_models",
    "analyze_disagreement",
    "audit_traces",
    "estimate_call_cost",
    "extract_json",
    "format_audit_report",
    "load_dotenv_candidates",
    "load_resolver_hook",
    "parse_model_panel",
    "parse_model_spec",
    "run_best_of_n",
    "run_evolve",
    "run_map",
    "run_sim",
    "validate_json_schema",
]
