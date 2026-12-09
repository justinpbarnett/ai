"""fanout_engine: Composable async engine for cheap, large, single- or multi-provider LLM swarms."""

from .analysis import analyze_disagreement, dedupe_blackboard_entries, format_blackboard_block
from .engine import AgentTask, SwarmEngine, TaskOutcome
from .models import (
    BUILTIN_PANEL_PRESETS,
    ModelSpec,
    allocate_weighted_models,
    estimate_call_cost,
    load_dotenv_candidates,
    load_panel_presets,
    parse_model_panel,
    parse_model_spec,
    pick_cross_family_model,
    resolve_panel_preset,
)
from .modes import (
    apply_mutation_patch,
    build_wind_down_cue,
    compute_judge_normalized_scores,
    load_resolver_hook,
    run_best_of_n,
    run_evolve,
    run_map,
    run_sim,
)
from .parsing import extract_json, validate_json_schema
from .research import (
    check_quote_grounding,
    gather_sources,
    html_to_clean_text,
    render_research_markdown,
    run_research,
)
from .traces import TraceStore, audit_traces, format_audit_report
from .transport import AIMDLimiter, CallResult, SpendGuard

__all__ = [
    "AIMDLimiter",
    "AgentTask",
    "BUILTIN_PANEL_PRESETS",
    "CallResult",
    "ModelSpec",
    "SpendGuard",
    "SwarmEngine",
    "TaskOutcome",
    "TraceStore",
    "allocate_weighted_models",
    "analyze_disagreement",
    "apply_mutation_patch",
    "audit_traces",
    "build_wind_down_cue",
    "check_quote_grounding",
    "compute_judge_normalized_scores",
    "dedupe_blackboard_entries",
    "estimate_call_cost",
    "extract_json",
    "format_audit_report",
    "format_blackboard_block",
    "gather_sources",
    "html_to_clean_text",
    "load_dotenv_candidates",
    "load_panel_presets",
    "load_resolver_hook",
    "parse_model_panel",
    "parse_model_spec",
    "pick_cross_family_model",
    "render_research_markdown",
    "resolve_panel_preset",
    "run_best_of_n",
    "run_evolve",
    "run_map",
    "run_research",
    "run_sim",
    "validate_json_schema",
]
