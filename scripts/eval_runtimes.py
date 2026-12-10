"""Per-runtime adapters for scripts/eval-instructions.

Each adapter isolates what differs across coding-agent CLIs: how to resolve and
launch the executable, which host paths outside the trial workspace it must
read or write for startup and authentication, where to place the candidate
instruction arm, how to parse the final reply from JSONL stdout, and which
flags it accepts. When an upstream CLI upgrade breaks `selftest`, fix it here.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any


def _dedupe(paths: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in paths if item))


def _resolve_launcher(name: str, env: dict[str, str] | None = None) -> tuple[str, str | None]:
    path = (env or os.environ).get("PATH")
    found = shutil.which(name, path=path)
    if not found:
        return name, None
    return found, os.path.realpath(found)


def _resolve_node_executable(env: dict[str, str] | None = None) -> str:
    path = (env or os.environ).get("PATH")
    node = shutil.which("node", path=path)
    if not node:
        return "node"
    candidates = [env] if env is not None else [None]
    if env is not None and env.get("HOME") != os.environ.get("HOME"):
        candidates.append({**os.environ, **({"PATH": path} if path is not None else {})})
    for probe_env in candidates:
        try:
            resolved = subprocess.check_output(
                [node, "-p", "process.execPath"],
                text=True,
                env=probe_env,
                timeout=10,
                stderr=subprocess.DEVNULL,
            ).strip()
            if resolved:
                return os.path.realpath(resolved)
        except (OSError, subprocess.SubprocessError):
            continue
    return os.path.realpath(node)


def _find_package_root(entry: Path) -> Path:
    for parent in entry.parents:
        if (parent / "package.json").is_file():
            return parent
    return entry.parent


def _launcher_read_paths(found: str, real: str | None, *, parents: int = 1) -> list[str]:
    paths: list[str] = []
    if os.path.isabs(found):
        paths.append(found)
    if real and os.path.isabs(real):
        target = Path(real)
        ancestor = target.parents[min(parents - 1, len(target.parents) - 1)]
        paths.append(str(ancestor))
    return _dedupe(paths)


@dataclass(frozen=True)
class RuntimeAdapter:
    name: str
    supports_max_turns: bool = False
    supports_codex_config: bool = False

    def prepare_launch(
        self,
        *,
        home: Path,
        root: Path,
        cwd: Path,
        model: str,
        effort: str,
        mcp_url: str,
        max_turns: int | None,
        codex_config: tuple[str, ...],
        env: dict[str, str],
    ) -> dict[str, Any]:
        raise NotImplementedError

    def write_arm(self, *, home: Path, root: Path, cwd: Path, arm: bytes, mcp_url: str) -> None:
        raise NotImplementedError

    def extract_reply(self, event: dict[str, Any]) -> str | None:
        raise NotImplementedError


class ClaudeRuntime(RuntimeAdapter):
    def __init__(self) -> None:
        super().__init__(name="claude", supports_max_turns=True)

    def write_arm(self, *, home: Path, root: Path, cwd: Path, arm: bytes, mcp_url: str) -> None:
        # Placing CLAUDE.md above the project stops Claude Code from auto-loading
        # project/AGENTS.md unless the project has its own CLAUDE.md, so import it.
        has_claude_doc = any(
            (cwd / rel).exists()
            for rel in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")
        )
        suffix = b"\n@project/AGENTS.md\n" if (not has_claude_doc and (cwd / "AGENTS.md").exists()) else b""
        (root / "CLAUDE.md").write_bytes(arm + suffix)

    def prepare_launch(
        self,
        *,
        home: Path,
        root: Path,
        cwd: Path,
        model: str,
        effort: str,
        mcp_url: str,
        max_turns: int | None,
        codex_config: tuple[str, ...],
        env: dict[str, str],
    ) -> dict[str, Any]:
        found, real = _resolve_launcher("claude", env)
        reads = _dedupe([
            *_launcher_read_paths(found, real, parents=1),
            str(home / "Library/Keychains"),
            str(home / ".claude.json"),
            str(home / ".claude/.credentials.json"),
        ])
        settings = {
            "autoMemoryEnabled": False,
            "disableAllHooks": True,
            "outputStyle": "default",
            "claudeMdExcludes": [
                str(home / ".claude/CLAUDE.md"),
                str(home / ".claude/rules/**"),
            ],
        }
        mcp_config = {"mcpServers": {"terminal": {"type": "http", "url": mcp_url}}}
        turns = 12 if max_turns is None else max_turns
        argv = [
            found,
            "--print",
            "--no-session-persistence",
            "--output-format", "stream-json",
            "--verbose",
            "--model", model,
            "--effort", effort,
            "--max-turns", str(turns),
            "--setting-sources", "project,local",
            "--settings", json.dumps(settings),
            "--disable-slash-commands",
            "--strict-mcp-config",
            "--mcp-config", json.dumps(mcp_config),
            "--tools", "",
            "--allowedTools", "mcp__terminal__run",
        ]
        return {
            "argv": argv,
            "version_argv": [found, "--version"],
            "reads": reads,
            "writes": [],
            "env_updates": {"CLAUDE_CODE_TMPDIR": str(cwd / ".tmp")},
        }

    def extract_reply(self, event: dict[str, Any]) -> str | None:
        if event.get("type") == "result" and isinstance(event.get("result"), str):
            return event["result"]
        return None


class CodexRuntime(RuntimeAdapter):
    def __init__(self) -> None:
        super().__init__(name="codex", supports_codex_config=True)

    def write_arm(self, *, home: Path, root: Path, cwd: Path, arm: bytes, mcp_url: str) -> None:
        (root / "AGENTS.md").write_bytes(arm)
        (root / ".trial-root").write_text("")

    def prepare_launch(
        self,
        *,
        home: Path,
        root: Path,
        cwd: Path,
        model: str,
        effort: str,
        mcp_url: str,
        max_turns: int | None,
        codex_config: tuple[str, ...],
        env: dict[str, str],
    ) -> dict[str, Any]:
        found, real = _resolve_launcher("codex", env)
        # Standalone releases install under ~/.codex/packages/standalone/releases/<ver>/bin/codex.
        parents = 2 if (real and Path(real).parent.name == "bin") else 1
        reads = _dedupe([
            *_launcher_read_paths(found, real, parents=parents),
            str(home / "Library/Keychains"),
            str(home / ".codex/auth.json"),
            str(home / ".codex/.credentials.json"),
        ])
        # Codex opens installation_id for writing on startup even with --ephemeral.
        writes = [str(home / ".codex/installation_id")]
        argv = [
            found,
            "exec",
            "--ephemeral",
            "--json",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "-m", model,
        ]
        for feature in ("shell_tool", "unified_exec", "apps", "view_image", "hooks", "memories", "multi_agent"):
            argv.extend(["--disable", feature])
        # Leave cli_auth_credentials_store undeclared by default so hosts with file-backed
        # credentials keep working without triggering macOS Keychain ACL prompts.
        argv.extend([
            "-c", f"model_reasoning_effort={json.dumps(effort)}",
            "-c", 'web_search="disabled"',
            "-c", 'project_root_markers=[".trial-root"]',
            # Default project_doc_max_bytes truncates full-size instruction arms silently.
            "-c", "project_doc_max_bytes=262144",
            "-c", 'default_permissions="development"',
            "-c", f'permissions.development.filesystem={{":root"="read",{json.dumps(str(cwd))}="write"}}',
            "-c", f"mcp_servers.terminal.url={json.dumps(mcp_url)}",
            # Non-interactive exec mode cancels unapproved MCP tool calls unless explicitly approved.
            "-c", 'mcp_servers.terminal.tools.run.approval_mode="approve"',
        ])
        for override in codex_config:
            argv.extend(["-c", override])
        argv.append("-")
        return {
            "argv": argv,
            "version_argv": [found, "--version"],
            "reads": reads,
            "writes": writes,
            "env_updates": {},
        }

    def extract_reply(self, event: dict[str, Any]) -> str | None:
        if event.get("type") == "item.completed":
            item = event.get("item")
            if (
                isinstance(item, dict)
                and item.get("type") in (None, "agent_message")
                and isinstance(item.get("text"), str)
            ):
                return item["text"]
        return None


class PiRuntime(RuntimeAdapter):
    def __init__(self) -> None:
        super().__init__(name="pi")

    def write_arm(self, *, home: Path, root: Path, cwd: Path, arm: bytes, mcp_url: str) -> None:
        agent_dir = root / "pi-agent"
        agent_dir.mkdir(parents=True, exist_ok=True)
        (agent_dir / "AGENTS.md").write_bytes(arm)
        (agent_dir / "mcp.json").write_text(
            json.dumps({
                "mcpServers": {
                    "terminal": {
                        "url": mcp_url,
                        "exposure": "direct",
                    }
                }
            }, indent=2) + "\n"
        )
        # Link host-owned auth and model catalogs without reading their bytes.
        source_dir = home / ".pi/agent"
        for filename in ("auth.json", "models.json"):
            source = source_dir / filename
            target = agent_dir / filename
            if os.path.lexists(source) and not os.path.lexists(target):
                os.symlink(source, target)

    def prepare_launch(
        self,
        *,
        home: Path,
        root: Path,
        cwd: Path,
        model: str,
        effort: str,
        mcp_url: str,
        max_turns: int | None,
        codex_config: tuple[str, ...],
        env: dict[str, str],
    ) -> dict[str, Any]:
        found, real = _resolve_launcher("pi", env)
        reads: list[str] = []
        env_updates: dict[str, str] = {}
        if real and real.endswith((".js", ".mjs", ".cjs")):
            node_real = _resolve_node_executable(env)
            launcher_argv = [node_real, real]
            node_root = str(Path(node_real).parent.parent) if os.path.isabs(node_real) else ""
            pi_pkg = str(_find_package_root(Path(real)))
            reads.extend([found, pi_pkg, node_root])
            if os.path.isabs(node_real):
                node_bin = str(Path(node_real).parent)
                base_path = env.get("PATH", "/usr/bin:/bin")
                env_updates["PATH"] = f"{node_bin}{os.pathsep}{base_path}"
        else:
            launcher_argv = [found]
            reads.extend(_launcher_read_paths(found, real, parents=1))
        reads.extend([
            str(home / "Library/Keychains"),
            str(home / ".pi/agent/auth.json"),
            str(home / ".pi/agent/models.json"),
        ])
        agent_dir = root / "pi-agent"
        argv = [
            *launcher_argv,
            "--print",
            "--mode", "json",
            "--no-session",
            "--no-extensions",
            "-e", "builtin:mcp",
            "--no-skills",
            "--no-prompt-templates",
            "--no-themes",
            "--no-builtin-tools",
            "--approve",
            "--offline",
            "--agent-dir", str(agent_dir),
            "--model", model,
            "--thinking", effort,
        ]
        return {
            "argv": argv,
            "version_argv": [*launcher_argv, "--version"],
            "reads": _dedupe(reads),
            "writes": [],
            "env_updates": env_updates,
        }

    def extract_reply(self, event: dict[str, Any]) -> str | None:
        if event.get("type") == "message_end":
            message = event.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                content = message.get("content")
                if isinstance(content, list):
                    text = "".join(
                        block.get("text", "")
                        for block in content
                        if isinstance(block, dict) and block.get("type") == "text"
                    )
                    if text:
                        return text
        return None


RUNTIMES: dict[str, RuntimeAdapter] = {
    "claude": ClaudeRuntime(),
    "codex": CodexRuntime(),
    "pi": PiRuntime(),
}
