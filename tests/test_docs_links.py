"""Check that relative local Markdown links across the repository resolve to real targets."""

from pathlib import Path
import re
import unittest

from test_dotfiles import ROOT

FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"`[^`]*`")
LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
SKIP_DIRS = {".git", "__pycache__", ".local"}


def iter_markdown_files(root):
    for path in sorted(root.rglob("*.md")):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        yield path


class MarkdownLinkTests(unittest.TestCase):
    def test_relative_markdown_links_resolve(self):
        broken = []
        for path in iter_markdown_files(ROOT):
            in_fence = None
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                fence = FENCE_RE.match(line)
                if fence:
                    marker = fence.group(1)
                    if in_fence is None:
                        in_fence = marker[0]
                    elif marker[0] == in_fence:
                        in_fence = None
                    continue
                if in_fence is not None:
                    continue
                cleaned = INLINE_CODE_RE.sub("", line)
                for raw_target in LINK_RE.findall(cleaned):
                    target = raw_target.strip()
                    if target.startswith("<"):
                        target = target.split(">", 1)[0].lstrip("<")
                    else:
                        target = target.split(None, 1)[0]
                    if not target or target.startswith("#") or SCHEME_RE.match(target):
                        continue
                    rel_path = target.split("#", 1)[0]
                    if not rel_path:
                        continue
                    resolved = (path.parent / rel_path).resolve()
                    if not resolved.exists():
                        broken.append(f"{path.relative_to(ROOT)}:{lineno}: {raw_target}")
        self.assertEqual(broken, [], "Broken relative Markdown links:\n" + "\n".join(broken))


if __name__ == "__main__":
    unittest.main(verbosity=2)
