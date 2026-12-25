#!/usr/bin/env python3
"""Render and exercise dotfiles using temporary homes, without installing tools."""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
ABBREVIATIONS = ".config/zsh-abbr/abbreviations.zsh"


def run(*args, **kwargs):
    try:
        return subprocess.run(args, check=True, text=True, capture_output=True, timeout=60, **kwargs)
    except subprocess.CalledProcessError as error:
        error.add_note(error.stderr)
        raise


class DotfilesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = tempfile.TemporaryDirectory(prefix="mac-dotfiles-validation-")
        cls.addClassCleanup(cls.workspace.cleanup)
        cls.base = Path(cls.workspace.name)
        cls.destination = cls.base / "home"
        cls.destination.mkdir()
        (cls.destination / ".zprofile").write_text(
            "export DOTFILES_PROFILE_FIXTURE=retained\n"
            'source "$HOME/.pathrc" && export DOTFILES_PROFILE_SUFFIX=preserved\n'
        )
        cls.external = sorted(tomllib.loads((ROOT / "home/.chezmoiexternal.toml").read_text()))
        cls.chezmoi = [
            "chezmoi", "--config", "/dev/null", "--config-format", "toml",
            "--source", str(ROOT), "--destination", str(cls.destination),
            "--persistent-state", str(cls.base / "state"),
            "--cache", str(cls.base / "cache"),
            "--refresh-externals=never", "--no-tty",
            "--override-data", json.dumps({"deployIgnoredExternals": cls.external}),
        ]
        run(*cls.chezmoi, "apply", "--exclude=externals,scripts,encrypted")
        # Stub pinned Zsh plugins for hermetic offline shell validation;
        # live GitHub archive extraction is exercised in tests/host/test_externals.py.
        for plugin in (
            ".config/zsh/plugins/zsh-autosuggestions/zsh-autosuggestions.zsh",
            ".config/zsh/plugins/zsh-history-substring-search/zsh-history-substring-search.zsh",
            ".config/zsh/plugins/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh",
        ):
            stub = cls.destination / plugin
            stub.parent.mkdir(parents=True, exist_ok=True)
            stub.write_text("# Offline stub for Tier 1 shell validation.\n")

    def expansions(self, destination, names):
        # abbr expand interprets escapes when printing; inspect loaded values verbatim.
        result = run(
            "/bin/zsh", "-fc",
            "source /opt/homebrew/share/zsh-abbr/zsh-abbr.zsh || exit; "
            "abbr list >/dev/null || exit; "
            "for name in \"$@\"; do key=${(qqq)name}; "
            "value=${ABBR_REGULAR_USER_ABBREVIATIONS[$key]}; "
            "print -rn -- \"${(Q)value}\"$'\\0'; done",
            "zsh", *names,
            env={
                "HOME": str(destination), "ZDOTDIR": str(destination),
                "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
                "ABBR_USER_ABBREVIATIONS_FILE": str(destination / ABBREVIATIONS),
                "TMPDIR": str(self.base), "TERM": "dumb",
            },
            cwd=destination,
        )
        return result.stdout.split("\0")[:-1]

    def test_abbreviations_match_yaml(self):
        categories = json.loads(run(*self.chezmoi, "execute-template", "{{ .abbreviations | toJson }}").stdout)
        expected = {}
        for entries in categories.values():
            for name, entry in entries.items():
                self.assertNotIn(name, expected, f"Duplicate abbreviation: {name}")
                expected[name] = entry["command"]
        self.assertEqual(self.expansions(self.destination, list(expected)), list(expected.values()))

    def test_codex_abbreviations_use_saved_settings(self):
        c, c1 = self.expansions(self.destination, ["c", "c1"])
        for command in (c, c1):
            with self.subTest(command=command):
                args = shlex.split(command)
                self.assertNotIn("-c", args)
                self.assertNotIn("--config", args)
        self.assertRegex(c1, r"(?:^|\s)(?:-p |--profile[ =])c1(?:\s|$)")

    def test_abbreviation_literal_rendering(self):
        command = 'printf \'%s\\n\' "$HOME" "$(touch "$HOME/SHOULD_NOT_EXIST")" *.md'
        overrides = json.dumps({
            "deployIgnoredExternals": self.external,
            "abbreviations": {"literal_test": {"literal-test": {"command": command}}},
        })
        rendered = run(*self.chezmoi, "--override-data", overrides, "cat", str(self.destination / ABBREVIATIONS)).stdout
        with tempfile.TemporaryDirectory(dir=self.base, prefix="literal-") as directory:
            destination = Path(directory)
            target = destination / ABBREVIATIONS
            target.parent.mkdir(parents=True)
            target.write_text(rendered)
            self.assertEqual(self.expansions(destination, ["literal-test"]), [command])
            self.assertFalse((destination / "SHOULD_NOT_EXIST").exists())

    def test_configuration_lifecycle(self):
        with tempfile.TemporaryDirectory(dir=self.base, prefix="lifecycle-") as directory:
            base = Path(directory)
            checkout = base / "checkout"
            shutil.copytree(ROOT / "home", checkout / "home")
            shutil.copy2(ROOT / ".chezmoiroot", checkout)
            (checkout / "packages").mkdir()
            shutil.copy2(ROOT / "packages/Brewfile", checkout / "packages/Brewfile")
            destination = base / "home"
            target = destination / ".config/lifecycle/config"
            target.parent.mkdir(parents=True)
            target.write_text("version = 1\n")
            sibling = target.with_name("unmanaged")
            sibling.write_text("keep\n")
            chezmoi = [
                *self.chezmoi, "--source", str(checkout), "--destination", str(destination),
                "--persistent-state", str(base / "state"),
            ]
            run(*chezmoi, "add", str(target))
            source = Path(run(*chezmoi, "source-path", str(target)).stdout.strip())
            self.assertEqual(source.read_text(), target.read_text())
            source.write_text("version = 2\n")
            self.assertIn("+version = 2", run(*chezmoi, "diff", "--exclude=encrypted", str(target)).stdout)
            run(*chezmoi, "apply", str(target))
            self.assertEqual(target.read_text(), "version = 2\n")
            self.assertEqual(run(*chezmoi, "status", "--exclude=encrypted", str(target)).stdout, "")
            run(*chezmoi, "--force", "forget", str(target))
            self.assertFalse(source.exists())
            self.assertEqual(target.read_text(), "version = 2\n")
            run(*chezmoi, "add", str(target))
            run(*chezmoi, "--force", "destroy", str(target))
            self.assertFalse(source.exists())
            self.assertFalse(target.exists())
            run(*chezmoi, "apply", "--exclude=externals,scripts,encrypted")
            self.assertFalse(target.exists())
            self.assertEqual(sibling.read_text(), "keep\n")
            self.assertEqual((destination / "Brewfile").resolve(), (checkout / "packages/Brewfile").resolve())
            loaded = run("/bin/zsh", "-fc", 'source "$1"; print -r -- "$DOTFILES"',
                         "zsh", str(destination / ".config/zsh/source.zsh"),
                         env={"HOME": str(destination), "PATH": "/usr/bin:/bin"})
            self.assertEqual(Path(loaded.stdout.strip()).resolve(), checkout.resolve())

    def test_reload_abbreviations_applies_changes_and_preserves_target_on_error(self):
        with tempfile.TemporaryDirectory(dir=self.base, prefix="reload-") as directory:
            base = Path(directory)
            checkout = base / "checkout"
            template = checkout / "home/dot_config/zsh-abbr/abbreviations.zsh.tmpl"
            template.parent.mkdir(parents=True)
            shutil.copy2(ROOT / "home/dot_config/zsh-abbr/abbreviations.zsh.tmpl", template)
            shutil.copy2(ROOT / ".chezmoiroot", checkout)
            data = checkout / "home/.chezmoidata/abbreviations.yaml"
            data.parent.mkdir()
            data.write_text(json.dumps({"abbreviations": {"test": {
                "removed-entry": {"command": "printf removed"},
                "edited-entry": {"command": "printf before"},
            }}}))
            destination = base / "home"
            (destination / ABBREVIATIONS).parent.mkdir(parents=True)
            environment = {
                "HOME": str(destination), "ZDOTDIR": str(destination),
                "DOTFILES": str(checkout), "TMPDIR": str(base),
                "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
            }
            command = ["/bin/zsh", "-fc", 'source "$1"; reload-abbr',
                       "zsh", str(ROOT / "home/dot_config/zsh/functions.zsh")]
            run(*command, env=environment, cwd=destination)
            self.assertEqual(self.expansions(destination, ["removed-entry", "edited-entry"]),
                             ["printf removed", "printf before"])
            data.write_text(json.dumps({"abbreviations": {"test": {
                "added-entry": {"command": "printf added"},
                "edited-entry": {"command": "printf after"},
            }}}))
            run(*command, env=environment, cwd=destination)
            self.assertEqual(self.expansions(destination, ["removed-entry", "edited-entry", "added-entry"]),
                             ["", "printf after", "printf added"])
            target = destination / ABBREVIATIONS
            previous = target.read_bytes()
            data.write_text("abbreviations: [\n")
            with self.assertRaises(subprocess.CalledProcessError):
                run(*command, env=environment, cwd=destination)
            self.assertEqual(target.read_bytes(), previous)

    def test_render_and_reapply(self):
        expected = [
            ".zshrc", ".zprofile", ".pathrc", ".gitconfig", ".tool-versions",
            ".config/bat/config", ".config/bat/themes/tokyonight_storm.tmTheme",
            ".config/btop/btop.conf", ".config/btop/themes/tokyonight_storm.theme",
            ".config/eza/theme.yml",
            ".config/ghostty/config.ghostty", ".config/ghostty/themes/Tokyo Night Storm",
            ".config/kitty/kitty.conf",
            ".config/nvim/init.lua", ".config/nvim/lazy-lock.json",
            ".config/tmux/tmux.conf", ".config/starship.toml",
            ".config/yazi/theme.toml",
            ".config/raycast/scripts/copy-markdown-url-and-title.js",
            ".local/bin/git-check-uncommitted", ".local/bin/markdown-validate",
            ".local/bin/open", ".local/bin/setup-rex", ".config/rex/init.lua",
            ".config/rex/actions/confirm_close.lua",
            ".config/rex/actions/quote_selection.lua",
            ".config/rex/themes/Tokyo Night Storm",
        ]
        for name in expected:
            self.assertTrue((self.destination / name).is_file(), name)
        self.assertFalse((self.destination / ".codex").exists())
        self.assertFalse((self.destination / "AGENTS.md").exists())
        self.assertFalse((self.destination / ".chezmoidata").exists())
        self.assertEqual((self.destination / "Brewfile").resolve(), ROOT / "packages/Brewfile")
        self.assertEqual((self.destination / ".config/homebrew").stat().st_mode & 0o777, 0o700)
        self.assertIn(str(ROOT), (self.destination / ".config/zsh/source.zsh").read_text())
        run(*self.chezmoi, "apply", "--exclude=externals,scripts,encrypted")
        result = run(*self.chezmoi, "diff", "--recursive", "--exclude=externals,scripts,encrypted")
        self.assertEqual(result.stdout, "")

    def test_syntax_and_structured_configs(self):
        for source in (self.destination / ".config/zsh").glob("*.zsh"):
            run("zsh", "-n", str(source))
        run("zsh", "-n", str(self.destination / ".zshrc"))
        run("zsh", "-n", str(self.destination / ".zprofile"))
        run("zsh", "-n", str(self.destination / ".pathrc"))
        run("zsh", "-n", str(self.destination / ".local/bin/open"))
        run("zsh", "-n", str(self.destination / ".local/bin/setup-rex"))
        for source in (self.destination / ".config/nvim").glob("*.json"):
            json.loads(source.read_text())
        for relative in (".config/starship.toml", ".config/yazi/theme.toml"):
            tomllib.loads((self.destination / relative).read_text())
        for relative in (".config/eza/theme.yml", ".config/lazygit/config.yml"):
            run("ruby", "-ryaml", "-e", "YAML.safe_load(File.read(ARGV.fetch(0)))", str(self.destination / relative))
        run("zsh", "-n", str(self.destination / ".config/zsh-abbr/abbreviations.zsh"))
        run("git", "config", "--file", str(self.destination / ".gitconfig"), "--get", "core.editor",
            env={"HOME": str(self.destination), "PATH": os.environ["PATH"],
                 "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})

    def test_setup_rex_selects_connected_app_and_stops_before_preference_writes(self):
        with tempfile.TemporaryDirectory(dir=self.base, prefix="rex-setup-") as directory:
            base = Path(directory)
            binary = base / "bin"
            binary.mkdir()
            temporary = base / "tmp"
            temporary.mkdir()
            calls = base / "calls.jsonl"
            stub = '''#!/usr/bin/env python3
import json, os, pathlib, sys
tool, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
with open(os.environ["REX_SETUP_TEST_CALLS"], "a") as log:
    log.write(json.dumps([tool, *args]) + "\\n")
failure = os.environ["REX_SETUP_TEST_FAILURE"]
if tool == "rex" and "ls" in args:
    print(os.environ["REX_SETUP_TEST_CLIENTS"])
elif tool == "shasum":
    sys.stdin.read()
    sys.exit(1 if failure == "checksum" else 0)
elif tool == "rex" and "client.theme.import" in args and failure == "import":
    sys.exit(1)
elif tool == "rex" and "reload" in args:
    print(json.dumps({"diagnostics": [{"severity": "warning", "source": "init.lua", "message": "fixture warning"}]}))
elif tool == "rex" and "skill" in args:
    print(json.dumps({"harnesses": [{"id": "claude", "detected": True, "items": [
        {"kind": "hook", "path": "~/.claude/settings.json", "state": "outdated"},
        {"kind": "hook", "path": "~/.pi/agent/settings.json", "state": "unsupported"},
    ]}]}))
'''
            for name in ("rex", "defaults", "shasum"):
                executable = binary / name
                executable.write_text(stub)
                executable.chmod(0o755)
            active = {"client_id": "active", "info": {"kind": "app"},
                      "principal": {"transport": "unix"}, "connection_state": "connected"}
            clients = [active, {**active, "client_id": "stale", "connection_state": "lost"},
                       {**active, "client_id": "remote", "principal": {"transport": "tcp"}}]
            for failure in ("", "ambiguous", "missing", "checksum", "import"):
                with self.subTest(failure=failure):
                    calls.write_text("")
                    home = base / "empty-home" if failure == "missing" else self.destination
                    home.mkdir(exist_ok=True)
                    environment = {
                        "HOME": str(home), "TMPDIR": str(temporary),
                        "PATH": f"{binary}:/opt/homebrew/bin:/usr/bin:/bin",
                        "REX_SETUP_TEST_CALLS": str(calls), "REX_SETUP_TEST_FAILURE": failure,
                        "REX_SETUP_TEST_CLIENTS": json.dumps({
                            "clients": clients + ([active] if failure == "ambiguous" else []),
                        }),
                    }
                    result = subprocess.run(
                        ["zsh", "-f", str(self.destination / ".local/bin/setup-rex")],
                        env=environment, text=True, capture_output=True, timeout=30,
                    )
                    invoked = [json.loads(line) for line in calls.read_text().splitlines()]
                    writes = [call for call in invoked if call[0] == "defaults"]
                    if failure:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(writes, [])
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertTrue(writes)
                        imported = next(call for call in invoked if "client.theme.import" in call)
                        self.assertEqual(imported[imported.index("-C") + 1], "active")
                        self.assertIn(f"path={self.destination}/.config/rex/themes/Tokyo Night Storm", imported)
                        keys = [call[3] for call in writes if len(call) > 3]
                        self.assertIn("Workspace.paneHeaderVisibility", keys)
                        self.assertIn("Shortcuts.newSessionSwapPrompt", keys)
                        self.assertIn("Shortcuts.tabMoveArrowsPrompt", keys)
                        for retired in ("Workspace.appIcon", "Workspace.showsPaneHeaders",
                                        "Workspace.inactivePaneFadeMode",
                                        "Workspace.usesStandardInactiveWindowPaneStyles"):
                            self.assertNotIn(retired, keys)
                        self.assertEqual(invoked[-2], ["rex", "--autostart=false", "config", "reload", "--json"])
                        self.assertEqual(invoked[-1], ["rex", "--autostart=false", "skill", "status", "--json"])
                        self.assertIn("warning: warning: init.lua: fixture warning", result.stderr)
                        self.assertIn("warning: Rex reports the claude hook in ~/.claude/settings.json as outdated", result.stderr)
                        self.assertNotIn("unsupported", result.stderr)
                    self.assertEqual(list(temporary.iterdir()), [])

    def test_rex_shell_environment_and_path(self):
        result = run(
            "/bin/zsh", "-fc",
            'source "$1"; source "$2"; print -r -- "$FORCE_HYPERLINK"; print -rl -- $path',
            "_", str(self.destination / ".config/zsh/environment.zsh"),
            str(self.destination / ".pathrc"),
            env={
                "HOME": str(self.destination),
                "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
                "TERM_PROGRAM": "rex",
            },
        )
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "1")
        self.assertIn(
            str(self.destination / "Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS"),
            lines[1:],
        )

    def test_claude_image_defaults_in_rex(self):
        for terminal, overrides, expected in (
            ("rex", {}, "1 1"),
            ("rex", {"CLAUDE_CODE_FORCE_TERMINAL_IMAGES": "0"}, "0 1"),
            ("rex", {"CLAUDE_CODE_IMAGE_THUMBNAILS": "0"}, "1 0"),
            ("Apple_Terminal", {}, "unset unset"),
        ):
            with self.subTest(terminal=terminal, overrides=overrides):
                result = run(
                    "/bin/zsh", "-fc", 'source "$1"; exec /bin/sh -c "$2"',
                    "_", str(self.destination / ".config/zsh/environment.zsh"),
                    'echo "${CLAUDE_CODE_FORCE_TERMINAL_IMAGES-unset} ${CLAUDE_CODE_IMAGE_THUMBNAILS-unset}"',
                    env={"HOME": str(self.destination), "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
                         "TERM_PROGRAM": terminal, **overrides},
                )
                self.assertEqual(result.stdout.strip(), expected)

    def test_shell_contract_with_pinned_plugins(self):
        for name in ("node", "npm", "nvim"):
            executable = self.destination / ".asdf/shims" / name
            executable.parent.mkdir(parents=True, exist_ok=True)
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)
        for name in ("dep/graalvm-jdk-25.0.4.1+1.1/Contents/Home/bin/java", "dep/apache-maven-3.9.16/bin/mvn", "dep/golang/bin/go"):
            executable = self.destination / name
            executable.parent.mkdir(parents=True, exist_ok=True)
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)
        environment = {
            "HOME": str(self.destination), "ZDOTDIR": str(self.destination),
            "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "TERM": "xterm-256color", "TERM_PROGRAM": "Apple_Terminal",
            "LANG": "en_US.UTF-8", "TMPDIR": str(self.base),
        }
        result = run("/bin/zsh", "-lic", "command -v node java mvn go; abbr list | /usr/bin/grep -F '\"c\"='; print -r -- $SSH_AUTH_SOCK; whence -w gcom reload-abbr; bindkey '^[[A'; alias la tree", env=environment, cwd=self.destination)
        self.assertNotIn("no such file", result.stderr.lower())
        self.assertNotIn("command not found", result.stderr.lower())
        self.assertIn(str(self.destination / ".asdf/shims/node"), result.stdout)
        self.assertIn(str(self.destination / "dep/graalvm-jdk-25.0.4.1+1.1/Contents/Home/bin/java"), result.stdout)
        self.assertIn(str(self.destination / "dep/apache-maven-3.9.16/bin/mvn"), result.stdout)
        self.assertIn(str(self.destination / "dep/golang/bin/go"), result.stdout)
        self.assertIn('"c"=', result.stdout)
        self.assertIn("2BUA8C4S2C.com.1password/t/agent.sock", result.stdout)
        self.assertIn("gcom: function", result.stdout)
        self.assertIn("history-substring-search-up", result.stdout)
        self.assertIn("ll --tree --level=2", result.stdout)

        for flags in ("-lc", "-ic"):
            with self.subTest(shell=flags):
                result = run("/bin/zsh", flags,
                             "command -v node java mvn go; print -rl -- $path; print -r -- $DOTFILES_PROFILE_FIXTURE $DOTFILES_PROFILE_SUFFIX; /usr/bin/env | /usr/bin/grep -E '^(NO_PROXY|no_proxy)='",
                             env=environment, cwd=self.destination)
                self.assertIn(str(self.destination / ".asdf/shims/node"), result.stdout)
                self.assertIn(str(self.destination / "dep/graalvm-jdk-25.0.4.1+1.1/Contents/Home/bin/java"), result.stdout)
                self.assertIn(str(self.destination / "dep/apache-maven-3.9.16/bin/mvn"), result.stdout)
                self.assertIn(str(self.destination / "dep/golang/bin/go"), result.stdout)
                paths = [line for line in result.stdout.splitlines() if line in (
                    str(self.destination / ".asdf/shims"), str(self.destination / ".local/bin"),
                )]
                self.assertEqual(len(paths), 2, result.stdout)
                bypasses = dict(line.split("=", 1) for line in result.stdout.splitlines()
                                if line.startswith(("NO_PROXY=", "no_proxy=")))
                for name in ("NO_PROXY", "no_proxy"):
                    self.assertEqual(set(bypasses[name].split(",")), {"localhost", "127.0.0.1", "::1"})
                if flags == "-lc":
                    self.assertIn("retained preserved", result.stdout)

    def test_herdr_sidebar_preserves_host_settings(self):
        target = self.destination / ".config/herdr/config.toml"
        original = '''onboarding = false
[theme]
name = "host-theme"
[ui]
copy_on_select = false
[ui.sidebar.agents]
row_gap = 2
[ui.sidebar.agents.rows_by_agent]
codex = [["agent"]]
[worktrees]
directory = "~/host-worktrees"
'''
        target.write_text(original)
        run(*self.chezmoi, "apply", str(target))
        expected = tomllib.loads(original)
        expected["ui"]["sidebar"]["agents"]["rows"] = [
            ["state_icon", "workspace", "agent", "pane"], ["terminal_title_stripped"],
        ]
        expected["theme"] = {
            "name": "tokyo-night",
            "auto_switch": False,
            "custom": {
                "accent": "#7aa2f7",
                "active_row_bg": "#292e42",
                "blue": "#7aa2f7",
                "green": "#9ece6a",
                "mauve": "#bb9af7",
                "overlay0": "#565f89",
                "overlay1": "#737aa2",
                "panel_bg": "#24283b",
                "peach": "#ff9e64",
                "red": "#f7768e",
                "selection_bg": "#2e3c64",
                "sidebar_bg": "#1f2335",
                "subtext0": "#a9b1d6",
                "surface0": "#292e42",
                "surface1": "#3b4261",
                "surface_dim": "#1b1e2d",
                "teal": "#73daca",
                "text": "#c0caf5",
                "yellow": "#e0af68",
            },
        }
        self.assertEqual(tomllib.loads(target.read_text()), expected)
        before = target.read_bytes()
        run(*self.chezmoi, "apply", str(target))
        self.assertEqual(target.read_bytes(), before)

    def test_btop_modifier_preserves_host_settings(self):
        target = self.destination / ".config/btop/btop.conf"
        target.write_text('color_theme = "Default"\nupdate_ms = 1000\n')
        run(*self.chezmoi, "apply", str(target))
        self.assertEqual(target.read_text(), 'color_theme = "tokyonight_storm"\nupdate_ms = 1000\n')
        before = target.read_bytes()
        run(*self.chezmoi, "apply", str(target))
        self.assertEqual(target.read_bytes(), before)
        target.write_text('update_ms = 500\n')
        run(*self.chezmoi, "apply", str(target))
        self.assertEqual(target.read_text(), 'update_ms = 500\ncolor_theme = "tokyonight_storm"\n')

    def test_declared_shell_dependencies(self):
        brewfile = (ROOT / "packages/Brewfile").read_text()
        for name in ("fzf", "zoxide", "starship", "eza", "asdf", "universal-ctags"):
            self.assertIn(f'brew "{name}"', brewfile)
        self.assertIn('brew "olets/tap/zsh-abbr"', brewfile)
        self.assertIn(".config/tmux/plugins/tpm", tomllib.loads((ROOT / "home/.chezmoiexternal.toml").read_text()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
