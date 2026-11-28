#!/usr/bin/env python3
"""Tier 2 host/network check: fetch pinned external archives and verify real plugin loading."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TESTS_DIR = Path(__file__).resolve().parents[1]
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_dotfiles import ROOT, run


class ExternalArchivesHostTests(unittest.TestCase):
    def test_pinned_archives_extract_and_load_in_zsh(self):
        with tempfile.TemporaryDirectory(prefix="mac-dotfiles-externals-") as directory:
            base = Path(directory)
            destination = base / "home"
            destination.mkdir()
            cache = os.environ.get("MAC_DOTFILES_EXTERNALS_CACHE") or str(base / "cache")
            chezmoi = [
                "chezmoi", "--config", "/dev/null", "--config-format", "toml",
                "--source", str(ROOT), "--destination", str(destination),
                "--persistent-state", str(base / "state"),
                "--cache", cache, "--refresh-externals=never", "--no-tty",
            ]
            run(*chezmoi, "apply", "--exclude=scripts,encrypted")
            for expected in (
                ".config/zsh/plugins/zsh-autosuggestions/zsh-autosuggestions.zsh",
                ".config/zsh/plugins/zsh-history-substring-search/zsh-history-substring-search.zsh",
                ".config/zsh/plugins/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh",
                ".config/tmux/plugins/tpm/tpm",
            ):
                self.assertTrue((destination / expected).is_file(), expected)

            environment = {
                "HOME": str(destination), "ZDOTDIR": str(destination),
                "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                "TERM": "xterm-256color", "TERM_PROGRAM": "Apple_Terminal",
                "LANG": "en_US.UTF-8", "TMPDIR": str(base),
            }
            result = run(
                "/bin/zsh", "-lic",
                "whence -w _zsh_autosuggest_start history-substring-search-up _zsh_highlight",
                env=environment, cwd=destination,
            )
            self.assertNotIn("no such file", result.stderr.lower())
            self.assertNotIn("command not found", result.stderr.lower())
            self.assertIn("history-substring-search-up: function", result.stdout)
            self.assertIn("_zsh_autosuggest_start: function", result.stdout)
            self.assertIn("_zsh_highlight: function", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
