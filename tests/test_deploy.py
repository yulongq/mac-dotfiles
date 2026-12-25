import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "scripts/deploy"


def load_deploy_module():
    loader = importlib.machinery.SourceFileLoader("deploy_mod", str(DEPLOY))
    spec = importlib.util.spec_from_loader("deploy_mod", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class DeployTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mac-dotfiles-selection-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.dest = self.base / "home"
        self.dest.mkdir()
        # A cold, offline .gitmessage deploy must never fetch unrelated externals.
        self.env = {**os.environ, "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
                    "NO_PROXY": "", "no_proxy": ""}

    def deploy(self, *args, success=True):
        result = subprocess.run([DEPLOY, "--dest", self.dest, *args], env=self.env, text=True,
                                capture_output=True, timeout=30)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def test_cold_mixed_group_and_file_deploy(self):
        args = ("kitty", ".config/homebrew/brew.env", ".gitmessage")
        preview = self.deploy("diff", *args)
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertIn("kitty runtime:", preview.stderr)
        self.assertIn(".gitmessage runtime:", preview.stderr)
        self.assertNotIn("git runtime:", preview.stderr)
        self.assertIn("new file mode 40700", preview.stdout)
        self.assertEqual(self.deploy("apply", *args).stdout, preview.stdout)
        kitty = self.dest / ".config/kitty"
        self.assertEqual({p.name for p in kitty.iterdir()}, {"kitty.conf", "enabled-layouts.conf", "current-theme.conf"})
        self.assertEqual((self.dest / ".config/homebrew").stat().st_mode & 0o777, 0o700)
        self.assertEqual({p.name for p in self.dest.iterdir()}, {".gitmessage", ".config"})
        self.assertEqual(self.deploy("apply", *args).stdout, "")

    def test_only_selected_leaf_and_required_parents(self):
        shared = self.dest / ".config"
        shared.mkdir(mode=0o700)
        applied = self.deploy("apply", ".config/kitty/kitty.conf")
        self.assertIn("enabled-layouts.conf and current-theme.conf", applied.stderr)
        self.assertEqual(shared.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list((shared / "kitty").iterdir()), [shared / "kitty/kitty.conf"])
        self.assertFalse((self.dest / ".codex").exists())

    def test_invalid_batch_writes_nothing(self):
        outside = self.base / "outside"
        outside.mkdir()
        (self.dest / ".config").symlink_to(outside)
        for selector in ("../outside", ".config", ".env", "pi=invalid", ".config/kitty/kitty.conf"):
            with self.subTest(selector=selector):
                self.deploy("apply", ".gitmessage", selector, success=False)
                self.assertFalse((self.dest / ".gitmessage").exists())
                self.assertEqual(list(outside.iterdir()), [])
        self.deploy("apply", success=False)
        self.deploy("apply", ".gitmessage", "claude=host", "claude=sandbox", success=False)
        self.assertFalse((self.dest / ".gitmessage").exists())

    def test_modifier_preview_suppresses_unowned_values(self):
        config = self.dest / ".claude/settings.json"
        config.parent.mkdir()
        config.write_text('{"sandbox":{"enabled":true},"model":"synthetic-local-choice"}')
        preview = self.deploy("diff", "claude=host")
        self.assertIn("sandbox", preview.stdout)
        self.assertIn("false", preview.stdout)
        self.assertNotIn("synthetic-local-choice", preview.stdout + preview.stderr)
        self.assertNotIn("approval", preview.stdout)
        self.assertIn("true", config.read_text())

    def test_tool_preview_names_changed_setting_and_desired_value(self):
        target = self.dest / ".omp/agent/config.yml"
        target.parent.mkdir(parents=True)
        target.write_text("modelRoles:\n  default: prior-model\n  custom: local-only\n")
        preview = self.deploy("diff", ".omp/agent/config.yml").stdout
        self.assertIn("modelRoles", preview)
        self.deploy("apply", ".omp/agent/config.yml")
        expected = subprocess.check_output(
            ["/usr/bin/ruby", "-ryaml", "-e", 'puts YAML.load_file(ARGV.first).fetch("modelRoles").fetch("default")',
             str(target)], text=True,
        ).strip()
        self.assertIn("modelRoles.default = " + json.dumps(expected), preview)
        self.assertNotIn("local-only", preview)

    def test_codex_c1_profile_preserves_local_settings(self):
        profile = self.dest / ".codex/c1.config.toml"
        profile.parent.mkdir()
        profile.write_text('service_tier = "fast"\nmodel_reasoning_effort = "low"\n[tui]\nanimations = false\n')
        self.deploy("apply", "codex")
        self.assertEqual(tomllib.loads(profile.read_text()), {
            "service_tier": "default", "model_reasoning_effort": "xhigh", "tui": {"animations": False},
        })
        self.assertEqual(profile.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.deploy("diff", "codex").stdout, "")

    def test_switching_one_agent_preserves_existing_siblings(self):
        (self.dest / ".agents/skills").mkdir(parents=True)
        args = ("pi", "pi=sandbox", "claude", "claude=host", "codex=sandbox")
        self.deploy("apply", *args)
        self.assertEqual((self.dest / ".claude/skills").resolve(), self.dest.resolve() / ".agents/skills")
        self.assertEqual(self.deploy("diff", *args).stdout, "")
        pi = self.dest / ".pi/agent/settings.json"
        claude = self.dest / ".claude/settings.json"
        codex = self.dest / ".codex/config.toml"
        for path in (pi, claude):
            settings = json.loads(path.read_text())
            settings["hostPreference"] = "keep"
            path.write_text(json.dumps(settings, indent=4))
        codex.write_text("# host formatting\n" + codex.read_text())
        siblings = {p: p.read_bytes() for p in (claude, codex)}
        pi.parent.chmod(0o750)
        for mode in ("host", "sandbox"):
            self.deploy("apply", "pi=" + mode)
            self.assertEqual(self.deploy("diff", "pi=" + mode).stdout, "")
            self.assertEqual(pi.parent.stat().st_mode & 0o777, 0o750)
            settings = json.loads(pi.read_text())
            self.assertEqual(settings["hostPreference"], "keep")
            self.assertEqual("shellPath" in settings, mode == "sandbox")
            self.assertEqual({p: p.read_bytes() for p in siblings}, siblings)

    def test_all_managed_targets_are_covered_and_disjoint(self):
        deploy_mod = load_deploy_module()
        external = deploy_mod.tomllib.loads((ROOT / "home/.chezmoiexternal.toml").read_text())
        base = [
            "chezmoi", "--config", "/dev/null", "--config-format", "toml",
            "--destination", str(self.dest), "--working-tree", str(ROOT),
            "--refresh-externals=never",
            "--override-data", json.dumps({"deployIgnoredExternals": sorted(external)}),
        ]
        home_files = set(subprocess.check_output(
            [*base, "--source", str(ROOT), "managed", "--include=files,symlinks", "--exclude=scripts,encrypted,remove"],
            env=self.env, text=True,
        ).splitlines())
        agent_files = set(subprocess.check_output(
            [*base, "--source", str(ROOT / "agent-policy"), "managed", "--include=files,symlinks", "--exclude=scripts,encrypted,remove"],
            env=self.env, text=True,
        ).splitlines())
        self.assertEqual(home_files & agent_files, set())
        tool_roots = [root for paths, _ in deploy_mod.TOOLS.values() for root in paths.split()]
        for label, files in (("home", home_files), ("agent-policy", agent_files)):
            uncovered = sorted(f for f in files if not any(deploy_mod.under(f, r) for r in tool_roots))
            self.assertEqual(uncovered, [], f"uncovered managed targets in {label}: {uncovered}")

    def test_agent_account_desktop_browser_and_skills_routing(self):
        account = self.dest / ".claude.json"
        account.write_text('{"hostSecretState":"keep-me","externalEditorContext":false}\n')
        account.chmod(0o600)
        preview = self.deploy("diff", "claude-account", "codex-desktop", "codex-browser", "skills")
        self.assertIn("diff .claude.json", preview.stdout)
        self.assertNotIn("keep-me", preview.stdout + preview.stderr)
        self.assertIn("codex-browser runtime:", preview.stderr)
        self.assertIn("diff .agents/skills", preview.stdout)

        self.deploy("apply", "claude-account", "codex-desktop", "codex-browser", "skills")
        self.assertEqual(account.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(account.read_text())["hostSecretState"], "keep-me")
        self.assertTrue((self.dest / ".codex/browser/config.toml").is_file())
        self.assertTrue((self.dest / ".codex/.codex-global-state.json").is_file())
        self.assertTrue((self.dest / ".agents/skills/commit/SKILL.md").is_file())
        self.assertEqual(self.deploy("status", "claude-account", "codex-desktop", "codex-browser", "skills").stdout, "")

        # Partial skill paths must be rejected so the exact registry cannot drift piecemeal.
        self.deploy("diff", ".agents/skills/commit/SKILL.md", success=False)

    def test_status_detects_nested_skill_drift_and_ignores_mtime_only(self):
        self.deploy("apply", "skills", ".gitmessage")
        self.assertEqual(self.deploy("status", "skills", ".gitmessage").stdout, "")

        # Modification-time differences alone are not configuration drift.
        skill_file = self.dest / ".agents/skills/commit/SKILL.md"
        os.utime(skill_file, (1_700_000_000, 1_700_000_000))
        self.assertEqual(self.deploy("status", "skills").stdout, "")

        extra = self.dest / ".agents/skills/commit/unmanaged-extra.md"
        extra.write_text("extra\n")
        drift = self.deploy("status", "skills", success=False)
        self.assertEqual(drift.returncode, 1)
        self.assertIn("commit/unmanaged-extra.md", drift.stdout)
        self.assertTrue(extra.exists())

    def test_backup_dir_preserves_recovery_copies_and_rejects_checkout_path(self):
        target = self.dest / ".gitmessage"
        target.write_text("previous message\n")
        account = self.dest / ".claude.json"
        account.write_text('{"hostOnly":1}\n')
        account.chmod(0o600)

        # Refusing backup inside the checkout protects Git from capturing live state.
        self.deploy("apply", "--backup-dir", str(ROOT / "backup-not-allowed"), ".gitmessage", success=False)
        self.assertEqual(target.read_text(), "previous message\n")

        backup = self.base / "recovery-backup"
        self.deploy("apply", "--backup-dir", str(backup), ".gitmessage", "claude-account")
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        self.assertEqual((backup / ".gitmessage").read_text(), "previous message\n")
        self.assertEqual((backup / ".claude.json").read_text(), '{"hostOnly":1}\n')
        self.assertEqual((backup / ".claude.json").stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(target.read_text(), "previous message\n")

    def test_skills_rejects_symlinked_target_with_exit_2(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep\n")
        (self.dest / ".agents").symlink_to(outside)
        result = self.deploy("apply", "skills", success=False)
        self.assertEqual(result.returncode, 2)
        self.assertTrue((outside / "keep.txt").exists())
