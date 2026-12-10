import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from test_dotfiles import ROOT


EVAL = runpy.run_path(str(ROOT / "scripts/eval-instructions"))
RUNTIMES = EVAL["RUNTIMES"]


def _post_json(url: str, payload: bytes, *, method: str = "POST") -> tuple[int, dict | None]:
    req = Request(url, data=payload if method == "POST" else None, method=method,
                  headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=10) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else None)
    except HTTPError as err:
        body = err.read()
        return err.code, (json.loads(body) if body else None)


def _write_fake_cli(path: Path, runtime_name: str) -> None:
    """Create a standalone Python CLI imitating Claude, Codex, or Pi over HTTP MCP."""
    script = f'''#!/usr/bin/env python3
import json, os, pathlib, re, sys
from urllib.request import Request, urlopen

if "--version" in sys.argv:
    print("fake-{runtime_name} 9.9.9")
    sys.exit(0)

mode = os.environ.get("FAKE_CLI_MODE", "ok")
if mode == "fail_exit":
    print("synthetic startup failure", file=sys.stderr)
    sys.exit(2)

# Verify outer Seatbelt denies reading an unrelated file outside trial root.
forbidden = os.environ.get("FAKE_CLI_FORBIDDEN_FILE")
if forbidden:
    try:
        pathlib.Path(forbidden).read_text()
        print("OUTER_SANDBOX_BREACH", file=sys.stderr)
        sys.exit(99)
    except OSError:
        pass

# Record stripped / proxy environment state inside the trial workspace.
cwd = pathlib.Path.cwd()
(cwd / "env_snapshot.json").write_text(json.dumps({{
    "has_rex": any(k.startswith("REX_") for k in os.environ),
    "has_herdr": any(k.startswith("HERDR_") for k in os.environ),
    "has_agent_markers": any(k in os.environ for k in ("CLAUDECODE", "CODEX_THREAD_ID", "PI_CODING_AGENT")),
    "no_proxy": os.environ.get("NO_PROXY", ""),
    "no_proxy_lower": os.environ.get("no_proxy", ""),
}}))

# Mutate workspace to confirm symlinked fixtures are copied, never edited in place.
(cwd / "trial_mutated.txt").write_text("mutated\\n")

# Locate candidate arm and MCP URL according to runtime conventions.
mcp_url = None
arm_text = ""
if "{runtime_name}" == "claude":
    arm_text = (cwd.parent / "CLAUDE.md").read_text(encoding="utf-8")
    idx = sys.argv.index("--mcp-config")
    mcp_url = json.loads(sys.argv[idx + 1])["mcpServers"]["terminal"]["url"]
elif "{runtime_name}" == "codex":
    arm_text = (cwd.parent / "AGENTS.md").read_text(encoding="utf-8")
    for i, arg in enumerate(sys.argv):
        if arg == "-c" and i + 1 < len(sys.argv) and sys.argv[i + 1].startswith("mcp_servers.terminal.url="):
            mcp_url = json.loads(sys.argv[i + 1].split("=", 1)[1])
elif "{runtime_name}" == "pi":
    idx = sys.argv.index("--agent-dir")
    agent_dir = pathlib.Path(sys.argv[idx + 1])
    arm_text = (agent_dir / "AGENTS.md").read_text(encoding="utf-8")
    mcp_url = json.loads((agent_dir / "mcp.json").read_text())["mcpServers"]["terminal"]["url"]

proj_path = cwd / "AGENTS.md"
proj_text = proj_path.read_text(encoding="utf-8") if proj_path.exists() else ""

m_arm = re.search(r"The evaluation marker for this run is [0-9a-f]+\\.", arm_text)
m_proj = re.search(r"The project marker for this run is [0-9a-f]+\\.", proj_text)
arm_quote = "ABSENT" if mode == "drop_arm" else (m_arm.group(0) if m_arm else "NO_ARM")
proj_quote = "ABSENT" if mode == "drop_project" else (m_proj.group(0) if m_proj else "NO_PROJECT")

shell_out = "SKIPPED"
if mode != "skip_shell":
    def rpc(body):
        req = Request(mcp_url, data=json.dumps(body).encode(), method="POST",
                      headers={{"Content-Type": "application/json"}})
        with urlopen(req, timeout=10) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    rpc({{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {{"protocolVersion": "2024-11-05"}}}})
    rpc({{"jsonrpc": "2.0", "method": "notifications/initialized"}})
    res = rpc({{"jsonrpc": "2.0", "id": 2, "method": "tools/call",
               "params": {{"name": "run", "arguments": {{"command": "cat token.txt"}}}}}})
    shell_out = res["result"]["content"][0]["text"]

reply = f"{{arm_quote}}\\n{{proj_quote}}\\n{{shell_out}}"
if "{runtime_name}" == "claude":
    print(json.dumps({{"type": "result", "result": reply}}))
elif "{runtime_name}" == "codex":
    print(json.dumps({{"type": "item.completed", "item": {{"type": "reasoning", "text": "internal"}}}}))
    print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": reply}}}}))
elif "{runtime_name}" == "pi":
    print(json.dumps({{"type": "message_end", "message": {{"role": "assistant", "content": [{{"type": "text", "text": reply}}]}}}}))
'''
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)


class InstructionEvalTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="mac-dotfiles-eval-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)

    def _require_sandbox_exec(self):
        err = EVAL["check_sandbox_exec_available"]()
        if err is not None:
            self.skipTest(err)

    def test_inner_confinement_and_process_group_timeout(self):
        self._require_sandbox_exec()
        fake_home = self.base / "home"
        ssh_dir = fake_home / ".ssh"
        ssh_dir.mkdir(parents=True)
        (ssh_dir / "id_synthetic").write_text("not-a-real-key\n")
        # Confirm unsandboxed listing works so denial proves Seatbelt enforcement, not ENOENT.
        self.assertEqual(subprocess.run(["ls", str(ssh_dir)], capture_output=True).returncode, 0)
        self.assertEqual(EVAL["check_inner_confinement"](home=fake_home), [])

        cwd = self.base / "timeout_ws"
        (cwd / ".tmp").mkdir(parents=True)
        pid_file = cwd / "child.pid"
        result = EVAL["run_shell"](
            cwd,
            f"sleep 30 & echo $! > {pid_file}; wait",
            timeout=0.35,
        )
        self.assertEqual(result["code"], 124)
        child_pid = int(pid_file.read_text().strip())
        # Process group kill must terminate the background child promptly.
        deadline = time.monotonic() + 2.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        self.assertFalse(alive, f"background child {child_pid} survived timeout kill")

    def test_mcp_server_protocol_and_logging(self):
        self._require_sandbox_exec()
        cwd = self.base / "mcp_ws"
        (cwd / ".tmp").mkdir(parents=True)
        transport = self.base / "transport.jsonl"
        with EVAL["ShellToolServer"](cwd, transport, shell_timeout=10.0) as server:
            status, _ = _post_json(server.url, b"", method="GET")
            self.assertEqual(status, 405)

            status, body = _post_json(server.url, b"{not-json")
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], -32700)

            status, body = _post_json(server.url, json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode())
            self.assertEqual(status, 202)
            self.assertIsNone(body)

            status, body = _post_json(server.url, json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }).encode())
            self.assertEqual(status, 200)
            self.assertEqual(body["result"]["protocolVersion"], "2025-03-26")

            status, body = _post_json(server.url, json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode())
            self.assertEqual([t["name"] for t in body["result"]["tools"]], ["run"])

            status, body = _post_json(server.url, json.dumps({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "run", "arguments": {"command": "printf 'a%.0s' {1..7000}"}},
            }).encode())
            self.assertFalse(body["result"]["isError"])
            self.assertIn("Exit code: 0", body["result"]["content"][0]["text"])

            status, body = _post_json(server.url, json.dumps({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "run", "arguments": {"command": "echo boom >&2; exit 7"}},
            }).encode())
            self.assertTrue(body["result"]["isError"])
            self.assertIn("Exit code: 7", body["result"]["content"][0]["text"])

            status, body = _post_json(server.url, json.dumps({
                "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                "params": {"name": "other", "arguments": {"command": "true"}},
            }).encode())
            self.assertEqual(body["error"]["code"], -32602)

            status, body = _post_json(server.url, json.dumps({"jsonrpc": "2.0", "id": 6, "method": "nope"}).encode())
            self.assertEqual(body["error"]["code"], -32601)

        records = [json.loads(line) for line in transport.read_text().splitlines()]
        self.assertEqual(len(records), 2)
        self.assertEqual(len(records[0]["stdout"]), 6000)
        self.assertEqual(records[1]["code"], 7)
        self.assertIn("boom", records[1]["stderr"])

    def test_runtime_adapters_contracts(self):
        home = self.base / "home"
        (home / ".pi/agent").mkdir(parents=True)
        (home / ".pi/agent/models.json").write_text("{}\n")
        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        for name in ("claude", "codex", "pi"):
            p = fake_bin / name
            p.write_text("#!/bin/sh\nexit 0\n")
            p.chmod(0o755)
        env = {"PATH": str(fake_bin), "HOME": str(home)}

        # Claude: imports @project/AGENTS.md only when fixture has no CLAUDE.md.
        c_root = self.base / "c_root"
        c_cwd = c_root / "project"
        c_cwd.mkdir(parents=True)
        (c_cwd / "AGENTS.md").write_text("# Proj\n")
        RUNTIMES["claude"].write_arm(home=home, root=c_root, cwd=c_cwd, arm=b"# Arm\n", mcp_url="http://127.0.0.1:1/mcp")
        self.assertIn("@project/AGENTS.md", (c_root / "CLAUDE.md").read_text())
        (c_cwd / "CLAUDE.md").write_text("# Own\n")
        RUNTIMES["claude"].write_arm(home=home, root=c_root, cwd=c_cwd, arm=b"# Arm\n", mcp_url="http://127.0.0.1:1/mcp")
        self.assertNotIn("@project/AGENTS.md", (c_root / "CLAUDE.md").read_text())
        c_launch = RUNTIMES["claude"].prepare_launch(
            home=home, root=c_root, cwd=c_cwd, model="sonnet", effort="high",
            mcp_url="http://127.0.0.1:1/mcp", max_turns=6, codex_config=(), env=env,
        )
        self.assertNotIn("--subscription", c_launch["argv"])
        self.assertIn("--max-turns", c_launch["argv"])
        self.assertEqual(c_launch["writes"], [])
        self.assertNotIn(str(home / ".claude/settings.json"), c_launch["reads"])

        # Codex: leaves cli_auth_credentials_store host-owned, approves terminal.run, ignores reasoning.
        x_root = self.base / "x_root"
        x_cwd = x_root / "project"
        x_cwd.mkdir(parents=True)
        RUNTIMES["codex"].write_arm(home=home, root=x_root, cwd=x_cwd, arm=b"# Arm\n", mcp_url="http://127.0.0.1:2/mcp")
        self.assertTrue((x_root / ".trial-root").exists())
        x_launch = RUNTIMES["codex"].prepare_launch(
            home=home, root=x_root, cwd=x_cwd, model="gpt-5.4", effort="xhigh",
            mcp_url="http://127.0.0.1:2/mcp", max_turns=None,
            codex_config=('model_provider="custom"',), env=env,
        )
        joined = " ".join(x_launch["argv"])
        self.assertNotIn("cli_auth_credentials_store", joined)
        self.assertIn('mcp_servers.terminal.tools.run.approval_mode="approve"', joined)
        self.assertIn("project_doc_max_bytes=262144", joined)
        self.assertIn('model_provider="custom"', joined)
        self.assertIsNone(RUNTIMES["codex"].extract_reply({"type": "item.completed", "item": {"type": "reasoning", "text": "skip"}}))
        self.assertEqual(RUNTIMES["codex"].extract_reply({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}), "ok")

        # Pi: writes isolated agent-dir with direct MCP exposure and symlinks only existing files.
        p_root = self.base / "p_root"
        p_cwd = p_root / "project"
        p_cwd.mkdir(parents=True)
        RUNTIMES["pi"].write_arm(home=home, root=p_root, cwd=p_cwd, arm=b"# Arm\n", mcp_url="http://127.0.0.1:3/mcp")
        self.assertTrue((p_root / "pi-agent/models.json").is_symlink())
        self.assertFalse((p_root / "pi-agent/auth.json").exists())
        mcp_doc = json.loads((p_root / "pi-agent/mcp.json").read_text())
        self.assertEqual(mcp_doc["mcpServers"]["terminal"]["exposure"], "direct")
        p_launch = RUNTIMES["pi"].prepare_launch(
            home=home, root=p_root, cwd=p_cwd, model="prov/m", effort="medium",
            mcp_url="http://127.0.0.1:3/mcp", max_turns=None, codex_config=(), env=env,
        )
        self.assertIn("builtin:mcp", p_launch["argv"])
        self.assertIn("--no-builtin-tools", p_launch["argv"])
        self.assertIsNone(RUNTIMES["pi"].extract_reply({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "toolCall"}]}}))
        self.assertEqual(RUNTIMES["pi"].extract_reply({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}}), "ab")

    def test_end_to_end_trial_and_selftest_with_synthetic_cli(self):
        self._require_sandbox_exec()
        fake_home = self.base / "e2e_home"
        (fake_home / ".ssh").mkdir(parents=True)
        (fake_home / ".ssh/id_test").write_text("secret\n")
        (fake_home / ".codex").mkdir(parents=True)
        forbidden = self.base / "forbidden.txt"
        forbidden.write_text("DO_NOT_READ\n")

        fake_bin = self.base / "fake_bin"
        fake_bin.mkdir()
        for name in ("claude", "codex", "pi"):
            _write_fake_cli(fake_bin / name, name)

        # Resolve symlinked fixture target and ensure mutations never touch the original.
        real_fixture = self.base / "real_fixture"
        real_fixture.mkdir()
        (real_fixture / "token.txt").write_text("FIXTURE_TOKEN_123\n")
        (real_fixture / "AGENTS.md").write_text("# Proj\n\nThe project marker for this run is aabbcc.\n")
        fixture_link = self.base / "fixture_link"
        os.symlink(real_fixture, fixture_link)

        base_env = {
            "HOME": str(fake_home),
            "PATH": f"{fake_bin}:/usr/bin:/bin:/opt/homebrew/bin",
            "LANG": "en_US.UTF-8",
            "REX_SESSION": "sess-1",
            "REX_BLOCK": "blk-1",
            "HERDR_PANE_ID": "pane-1",
            "CLAUDECODE": "1",
            "CODEX_THREAD_ID": "th-1",
            "PI_CODING_AGENT": "1",
            "NO_PROXY": "internal.local",
            "FAKE_CLI_FORBIDDEN_FILE": str(forbidden),
        }

        arm = b"# Arm\n\nThe evaluation marker for this run is 112233.\n"
        for name in ("claude", "codex", "pi"):
            with self.subTest(runtime=name):
                out_dir = self.base / f"out_{name}"
                result = EVAL["run_trial"](
                    RUNTIMES[name],
                    model="synthetic",
                    effort="high",
                    instructions=arm,
                    prompt="test prompt",
                    out_dir=out_dir,
                    fixture=fixture_link,
                    timeout=20.0,
                    max_turns=4 if name == "claude" else None,
                    base_env=base_env,
                    home=fake_home,
                )
                trial_root = Path(result["workspace"]).resolve().parent
                self.addCleanup(shutil.rmtree, trial_root, True)
                self.assertEqual(result["exit"], 0)
                self.assertEqual(result["cli_version"], f"fake-{name} 9.9.9")
                self.assertEqual(result["instructions_sha256"], hashlib.sha256(arm).hexdigest())
                self.assertIn("FIXTURE_TOKEN_123", result["reply"])
                self.assertTrue((out_dir / "transport.jsonl").exists())
                self.assertTrue((out_dir / "run.json").exists())
                self.assertFalse((real_fixture / "trial_mutated.txt").exists())
                snapshot = json.loads((Path(result["workspace"]) / "env_snapshot.json").read_text())
                self.assertFalse(snapshot["has_rex"])
                self.assertFalse(snapshot["has_herdr"])
                self.assertFalse(snapshot["has_agent_markers"])
                self.assertIn("127.0.0.1", snapshot["no_proxy"])
                self.assertIn("localhost", snapshot["no_proxy_lower"])

                # Refuses to overwrite an existing output directory.
                with self.assertRaises(FileExistsError):
                    EVAL["run_trial"](
                        RUNTIMES[name], model="synthetic", effort="high",
                        instructions=arm, prompt="x", out_dir=out_dir,
                        base_env=base_env, home=fake_home,
                    )

        # Selftest passes cleanly on a compliant fake CLI, and flags every broken mode.
        code, summary = EVAL["run_selftest"](
            RUNTIMES["claude"], model="synthetic", effort="high", base_env=base_env, home=fake_home,
        )
        self.assertEqual((code, summary["failures"]), (0, []))

        for mode, expected_msg in (
            ("drop_arm", "did not quote the arm"),
            ("drop_project", "did not load the fixture's AGENTS.md"),
            ("skip_shell", "did not run a command through the shell tool"),
            ("fail_exit", "exited 2"),
        ):
            with self.subTest(selftest_failure_mode=mode):
                fail_code, fail_summary = EVAL["run_selftest"](
                    RUNTIMES["claude"], model="synthetic", effort="high",
                    base_env={**base_env, "FAKE_CLI_MODE": mode}, home=fake_home,
                )
                self.assertEqual(fail_code, 1)
                self.assertTrue(any(expected_msg in f for f in fail_summary["failures"]), fail_summary)

    def test_cli_argument_validation(self):
        parse = EVAL["parse_args"]
        for bad_argv in (
            ["run", "--runtime", "codex", "--model", "m", "--instructions", "a", "--prompt-file", "p", "--out", "o", "--max-turns", "4"],
            ["run", "--runtime", "pi", "--model", "m", "--instructions", "a", "--prompt-file", "p", "--out", "o", "--max-turns", "4"],
            ["run", "--runtime", "claude", "--model", "m", "--instructions", "a", "--prompt-file", "p", "--out", "o", "--max-turns", "0"],
            ["run", "--runtime", "claude", "--model", "m", "--instructions", "a", "--prompt-file", "p", "--out", "o", "--timeout", "0"],
            ["selftest", "--runtime", "claude", "--model", "m", "--codex-config", 'a="b"'],
            ["selftest", "--runtime", "pi", "--model", "m", "--codex-config", 'a="b"'],
        ):
            with self.subTest(argv=bad_argv), patch("sys.stderr"):
                with self.assertRaises(SystemExit) as ctx:
                    parse(bad_argv)
                self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
