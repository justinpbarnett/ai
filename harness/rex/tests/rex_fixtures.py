from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any


def load_rex_script(module_name: str, path: Path) -> ModuleType:
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    loader = importlib.machinery.SourceFileLoader(module_name, str(path))
    spec = importlib.util.spec_from_loader(module_name, loader)
    if spec is None:
        raise ImportError(f"Cannot load {module_name} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


def ast_class_methods(path: Path, class_name: str) -> dict[str, ast.FunctionDef]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}


def snapshot_index(repo: Path, message: str = "init") -> None:
    assert repo.resolve().is_relative_to(Path.home().resolve())
    assert (repo / ".git").is_dir()

    def git(*args, data=None):
        return subprocess.check_output(["git", *args], cwd=repo, input=data, text=True).strip()

    tree = git("write-tree")
    parent = git("rev-parse", "--verify", "HEAD") if message != "init" else ""
    identity = "Tester <test@example.com> 1700000000 +0000"
    content = f"tree {tree}\n" + (f"parent {parent}\n" if parent else "")
    content += f"author {identity}\ncommitter {identity}\n\n{message}\n"
    git("update-ref", "HEAD", git("hash-object", "-w", "-t", "commit", "--stdin", data=content))


def init_git_repo(repo: Path, branch: str = "main", commit_msg: str = "init") -> Path:
    if not repo.resolve().is_relative_to(Path.home().resolve()):
        raise ValueError("Test repositories must be inside the isolated home")
    repo.mkdir(parents=True, exist_ok=True)
    if not any(path.is_file() for path in repo.iterdir()):
        (repo / "README.md").write_text("demo\n", encoding="utf-8")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, timeout=30)

    git("init", "-q", "-b", branch)
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Tester")
    git("add", "--", ".")
    if commit_msg == "init":
        snapshot_index(repo)
    else:
        git("commit", "-q", "-m", commit_msg)
    return repo


def _block_event(sid: str, bid: str, name: str, payload: dict[str, Any]) -> str:
    return json.dumps({
        "type": "session_event",
        "payload": {
            "session_id": sid,
            "event": {
                "type": "block_event",
                "payload": {
                    "block_id": bid,
                    "creator_name": "com.superlogical.terminal",
                    "name": name,
                    "payload": payload,
                },
            },
        },
    })


def status_ev(
    sid: str, bid: str, state: str, *, app: str = "codex", msg: str = "", extra: dict[str, Any] | None = None
) -> str:
    fields = dict(extra or {})
    record_id = fields.pop("record_id", "")
    record = {
        "state": state,
        "app": app,
        "effective_app": app,
        "msg": msg,
        "updated_at": "2026-12-13T23:00:00Z",
        **fields,
    }
    return _block_event(sid, bid, "program_status_changed", {"id": record_id, "record": record, "reason": "report"})


def bus_status_ev(sid: str, bid: str, state: str, *, app: str = "agyy", msg: str = "", **extra: str) -> str:
    fields = {"updated_at": "2026-12-09T00:30:00Z", "kind": "", **extra}
    return status_ev(sid, bid, state, app=app, msg=msg, extra=fields)


def exit_ev(sid: str, bid: str, exit_code: int, error: str = "") -> str:
    payload: dict[str, Any] = {"exit_code": exit_code}
    if error:
        payload["error"] = error
    return _block_event(sid, bid, "child_exited", payload)


EMPTY_PROMPT = [
    "────────────────────────────────────────────────────",
    ">",
    "────────────────────────────────────────────────────",
    "? for shortcuts                                      auto · chief",
]


class FakeRexClient:
    def __init__(
        self,
        states: dict[str, str],
        msgs: dict[str, str] | None = None,
        *,
        tails: dict[str, list[str]] | None = None,
        prompts: dict[str, list[str] | None] | None = None,
        **opts: Any,
    ) -> None:
        self.states = dict(states)
        self.msgs = dict(msgs or {})
        self.tails = dict(tails or {})
        self.prompts = dict(prompts or {})
        self.procs = dict(opts.pop("procs", None) or {})
        self.active_wids = set(opts.pop("active_wids", None) or {"window:c"})
        self.focused_bids = set(opts.pop("focused_bids", None) or {"block:chief"})
        topology = opts.pop("topology_map", None)
        self.topology_map = self._default_topology() if topology is None else dict(topology)
        if opts:
            raise TypeError(f"Unknown client options: {', '.join(opts)}")
        self.deliveries: list[tuple[str, str, str]] = []
        self.closed_blocks: list[tuple[str, str]] = []
        self.events_log: list[tuple[str, Any]] = []
        self.defer_notices: list[tuple[str, str]] = []

    def _default_topology(self) -> dict[str, Any]:
        bridge = load_rex_script("rex_chief_bridge", Path(__file__).resolve().parents[1] / "rex-chief-bridge")
        return {
            "block:chief": bridge.BlockMeta("session:1", "work", "window:c", "chief", "block:chief"),
            "block:w1": bridge.BlockMeta("session:1", "work", "window:w1", "track-api", "block:w1"),
            "block:w2": bridge.BlockMeta("session:1", "work", "window:w2", "track-ui", "block:w2"),
        }

    def fetch_topology(self) -> dict[str, Any]:
        return dict(self.topology_map)

    def fetch_focus(self) -> tuple[set[str], set[str]]:
        return set(self.active_wids), set(self.focused_bids)

    def get_program_record(self, session_id: str, block_id: str) -> tuple[str, str]:
        return self.states.get(block_id, "unset"), self.msgs.get(block_id, "")

    def get_program_state(self, session_id: str, block_id: str) -> str:
        return self.get_program_record(session_id, block_id)[0]

    def get_process(self, session_id: str, block_id: str) -> dict[str, Any]:
        return self.procs.get(block_id, {"foreground": None, "child": None, "last_exit": {"exit_code": 0}})

    def capture_tail(self, session_id: str, block_id: str, lines: int = 20) -> list[str]:
        return self.tails.get(block_id, [])[-lines:]

    def capture_tail_checked(self, session_id: str, block_id: str, lines: int = 20) -> list[str] | None:
        return self.capture_tail(session_id, block_id, lines)

    def capture_prompt_lines(self, session_id: str, block_id: str, lines: int = 15) -> list[str] | None:
        if block_id not in self.prompts:
            return list(EMPTY_PROMPT)
        prompt = self.prompts[block_id]
        return None if prompt is None else prompt[-lines:]

    def deliver(self, session_id: str, block_id: str, text: str) -> None:
        self.deliveries.append((session_id, block_id, text))
        self.events_log.append(("deliver", text))

    def close_block(self, session_id: str, block_id: str) -> None:
        self.closed_blocks.append((session_id, block_id))
        self.events_log.append(("close_block", block_id))

    def notify_deferred(self, title: str, message: str) -> None:
        self.defer_notices.append((title, message))


class BusClient(FakeRexClient):
    # BridgeEngine probes for optional RPCs before using the prompt and tail fallback.
    get_process = None
    capture_tail_checked = None
    close_block = None
