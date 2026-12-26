#!/usr/bin/env python3
"""
RepoMap runner for `lmclaude` (v1.3 — interactive & `--cycle`).

Engine resolution:
  1. Primary: vendored Aider RepoMap (`aider_repomap.py`, Apache-2.0,
     adapted from https://github.com/Aider-AI/aider) using Tree-sitter AST
     queries + Personalized PageRank when `tree-sitter-language-pack`,
     `grep-ast`, `networkx`, and `diskcache` are installed.
  2. Fallback: zero-dependency Python stdlib AST/regex signature extractor
     (so `lmclaude --cycle` works even on a bare Python 3.10+ install).

Tag caches are always written outside the target repository (into `%TEMP%`).
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

_AIDER_AVAILABLE = False
try:
    from diskcache import Cache  # type: ignore
    from aider_repomap import RepoMap, SQLITE_ERRORS  # type: ignore

    _AIDER_AVAILABLE = True
except Exception:
    Cache = None
    RepoMap = None
    SQLITE_ERRORS = (OSError,)


SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
    ".claude",
    ".claude-local",
    ".lmclaude",
    "build",
    "dist",
    "target",
    "out",
}

SKIP_DIR_PREFIXES = ("build_", ".aider")

CODE_EXTENSIONS = {
    ".py",
    ".h",
    ".hh",
    ".hpp",
    ".hxx",
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".cs",
    ".rs",
    ".go",
    ".java",
    ".kt",
    ".swift",
    ".rb",
    ".php",
    ".lua",
    ".sql",
    ".sh",
    ".ps1",
    ".cmake",
    ".html",
    ".css",
    ".scss",
    ".qss",
}

CODE_BASENAMES = {"CMakeLists.txt", "Makefile", "Dockerfile"}
MAX_FILE_BYTES = 256 * 1024


class SilentIO:
    """Minimal IO adapter for RepoMap without stdout noise."""

    def read_text(self, filename: str) -> str | None:
        try:
            return Path(filename).read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return None

    def tool_output(self, *args, **kwargs) -> None:
        return None

    def tool_warning(self, *args, **kwargs) -> None:
        return None

    def tool_error(self, *args, **kwargs) -> None:
        return None


class FastTokenModel:
    """Fast local token estimator (~3.5 chars/token) for RepoMap budgeting."""

    def token_count(self, text: str) -> int:
        if not text:
            return 0
        return max(1, int(len(text) / 3.5))


if _AIDER_AVAILABLE:

    class ExternalCacheRepoMap(RepoMap):
        """RepoMap subclass storing its SQLite tag cache outside the target repo."""

        def __init__(self, cache_path: Path, *args, **kwargs):
            self._external_cache_path = Path(cache_path)
            super().__init__(*args, **kwargs)

        def load_tags_cache(self):
            self._external_cache_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self.TAGS_CACHE = Cache(str(self._external_cache_path))
            except SQLITE_ERRORS as e:
                self.tags_cache_error(e)

        def tags_cache_error(self, original_error=None):
            if isinstance(getattr(self, "TAGS_CACHE", None), dict):
                return
            try:
                if self._external_cache_path.exists():
                    shutil.rmtree(self._external_cache_path, ignore_errors=True)
                new_cache = Cache(str(self._external_cache_path))
                new_cache["__probe__"] = "ok"
                _ = new_cache["__probe__"]
                del new_cache["__probe__"]
                self.TAGS_CACHE = new_cache
                return
            except SQLITE_ERRORS:
                self.TAGS_CACHE = {}

        def close_cache(self):
            cache = getattr(self, "TAGS_CACHE", None)
            if cache is not None and hasattr(cache, "close"):
                try:
                    cache.close()
                except Exception:
                    pass


def _is_skipped_rel(rel_parts: tuple[str, ...]) -> bool:
    for part in rel_parts[:-1]:
        low = part.lower()
        if low in SKIP_DIRS or any(low.startswith(p) for p in SKIP_DIR_PREFIXES):
            return True
    return False


def _is_code_file(path: Path) -> bool:
    if not path.is_file():
        return False
    if path.name in CODE_BASENAMES:
        return True
    if path.suffix.lower() not in CODE_EXTENSIONS:
        return False
    try:
        size = path.stat().st_size
        return 0 < size <= MAX_FILE_BYTES
    except OSError:
        return False


_TODO_CHECKBOX_RE = re.compile(r"^(\s*(?:[-*+]|\d+[.)])\s*)\[([ xX~])\]\s*(.*)$")
_MEMORY_MENTIONS_MAX_CHARS = 4096


def _git_toplevel(root: Path) -> Path | None:
    """Return resolved git repository top-level if `root` is inside a git work tree."""
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
        if res.returncode == 0:
            top_raw = (res.stdout or "").strip()
            if top_raw:
                top = Path(top_raw).resolve()
                if top.is_dir():
                    return top
    except Exception:
        pass
    return None


def _read_tail(path: Path, max_chars: int = _MEMORY_MENTIONS_MAX_CHARS) -> str:
    try:
        txt = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if max_chars > 0 and len(txt) > max_chars:
        txt = txt[-max_chars:]
        first_nl = txt.find("\n")
        if 0 <= first_nl < max_chars // 2:
            txt = txt[first_nl + 1 :]
    return txt


def _extract_open_todo_text(todo_path: Path, max_chars: int = 4096) -> str:
    """Extract only open `[ ]` and in-progress `[~]` tasks from TODO.md for PageRank focus."""
    try:
        raw = todo_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    out: list[str] = []
    has_checkboxes = False
    capturing = False
    parent_indent = 0
    for line in raw.splitlines():
        cm = _TODO_CHECKBOX_RE.match(line)
        if cm:
            has_checkboxes = True
            state = cm.group(2).lower()
            if state == "x":
                capturing = False
                continue
            out.append(line.rstrip())
            capturing = True
            parent_indent = len(line) - len(line.lstrip(" \t"))
            continue
        if capturing:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                capturing = False
            else:
                cur_indent = len(line) - len(line.lstrip(" \t"))
                if cur_indent > parent_indent:
                    out.append(line.rstrip())
                else:
                    capturing = False
    txt = "\n".join(out) if has_checkboxes else raw
    return txt[:max_chars] if max_chars > 0 and len(txt) > max_chars else txt


def collect_project_files(root: Path) -> list[str]:
    files: list[str] = []
    seen: set[str] = set()

    used_git = False
    if _git_toplevel(root) is not None:
        try:
            res = subprocess.run(
                ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            if res.returncode == 0:
                used_git = True
                for line in res.stdout.splitlines():
                    rel = line.strip()
                    if not rel:
                        continue
                    rel_path = Path(rel)
                    if _is_skipped_rel(rel_path.parts):
                        continue
                    full = root / rel_path
                    if _is_code_file(full):
                        key = str(full.resolve())
                        if key not in seen:
                            seen.add(key)
                            files.append(str(full))
        except Exception:
            used_git = False

    if not used_git:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d
                for d in dirnames
                if d.lower() not in SKIP_DIRS
                and not any(d.lower().startswith(p) for p in SKIP_DIR_PREFIXES)
            ]
            base = Path(dirpath)
            for fname in filenames:
                full = base / fname
                if _is_code_file(full):
                    key = str(full.resolve())
                    if key not in seen:
                        seen.add(key)
                        files.append(str(full))

    files.sort()
    return files


def extract_mentions(
    root: Path,
    candidate_files: list[str],
    memory_path: Path | None,
    spec_path: Path | None,
    todo_path: Path | None = None,
) -> tuple[set[str], set[str]]:
    rel_map: dict[str, str] = {}
    base_map: dict[str, list[str]] = {}
    for f in candidate_files:
        try:
            native_rel = os.path.relpath(f, root)
        except ValueError:
            native_rel = Path(f).name
        posix_key = native_rel.replace("\\", "/").lower()
        rel_map[posix_key] = native_rel
        base_map.setdefault(Path(f).name.lower(), []).append(native_rel)

    mentioned_fnames: set[str] = set()
    mentioned_idents: set[str] = set()

    def _scan_text(txt: str, collect_fnames: bool = True) -> None:
        if not txt:
            return
        if collect_fnames:
            for token in re.findall(r"[A-Za-z0-9_./\\-]+\.[A-Za-z0-9]{1,8}", txt):
                norm = token.replace("\\", "/").lstrip("./").lower()
                if norm in rel_map:
                    mentioned_fnames.add(rel_map[norm])
                else:
                    bname = Path(norm).name
                    if bname in base_map:
                        mentioned_fnames.update(base_map[bname])
        for ident in re.findall(r"`([A-Za-z_][A-Za-z0-9_]{2,})`", txt):
            mentioned_idents.add(ident)
        for ident in re.findall(r"\b(?:[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*|[a-z]+_[a-z0-9_]+)\b", txt):
            if len(ident) >= 4:
                mentioned_idents.add(ident)

    # Prefer active task prompt mentions (check `.lmclaude/cycle_prompt.txt` before root `cycle_prompt.txt`)
    for prompt_cand in (root / ".lmclaude" / "cycle_prompt.txt", root / "cycle_prompt.txt"):
        if prompt_cand.is_file():
            try:
                _scan_text(prompt_cand.read_text(encoding="utf-8", errors="replace"), collect_fnames=True)
            except OSError:
                pass
            break

    have_focused_prompt_files = len(mentioned_fnames) >= 2

    # Open/in-progress tasks from TODO.md boost active target files & symbols
    if todo_path and todo_path.is_file():
        todo_txt = _extract_open_todo_text(todo_path)
        if todo_txt:
            _scan_text(todo_txt, collect_fnames=not have_focused_prompt_files)

    # Only scan recent tail of memory.md so legacy large memory files don't dilute PageRank
    if memory_path and memory_path.is_file():
        mem_tail = _read_tail(memory_path, max_chars=_MEMORY_MENTIONS_MAX_CHARS)
        if mem_tail:
            _scan_text(mem_tail, collect_fnames=not have_focused_prompt_files)

    if spec_path and spec_path.is_file():
        try:
            _scan_text(
                spec_path.read_text(encoding="utf-8", errors="replace"),
                collect_fnames=not have_focused_prompt_files,
            )
        except OSError:
            pass

    git_top = _git_toplevel(root)
    if git_top is not None:
        try:
            res = subprocess.run(
                ["git", "-C", str(root), "status", "--porcelain", "--", "."],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    if len(line) > 3:
                        raw_rel = line[3:].strip()
                        if " -> " in raw_rel:
                            raw_rel = raw_rel.split(" -> ", 1)[1].strip()
                        raw_rel = raw_rel.strip('"')
                        try:
                            full = (git_top / raw_rel).resolve()
                            rel = os.path.relpath(full, root).replace("\\", "/").lower()
                        except ValueError:
                            rel = raw_rel.replace("\\", "/").lower()
                        if rel in rel_map:
                            mentioned_fnames.add(rel_map[rel])
        except Exception:
            pass

    return mentioned_fnames, mentioned_idents


def _fallback_extract_signatures(path: Path) -> list[str]:
    """Zero-dependency signature extractor (Python AST + C/C++/JS/TS/Go/Rust regex)."""
    try:
        src = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []

    ext = path.suffix.lower()
    sigs: list[str] = []

    if ext == ".py":
        try:
            tree = ast.parse(src)
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    bases = ", ".join(ast.unparse(b) for b in node.bases) if hasattr(ast, "unparse") else ""
                    sigs.append(f"class {node.name}({bases}):" if bases else f"class {node.name}:")
                    for sub in node.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            prefix = "async def" if isinstance(sub, ast.AsyncFunctionDef) else "def"
                            args = [a.arg for a in sub.args.args]
                            sigs.append(f"    {prefix} {sub.name}({', '.join(args)}):")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                    args = [a.arg for a in node.args.args]
                    sigs.append(f"{prefix} {node.name}({', '.join(args)}):")
            return sigs
        except SyntaxError:
            pass

    # Lightweight regex signatures for C/C++/JS/TS/C#/Go/Rust/PS1
    pat = re.compile(
        r"^\s*(?:export\s+)?(?:async\s+)?(?:class|struct|interface|enum|def|function|fn|func|pub\s+fn|public|private|protected|virtual|static)\b[^\n{;]{1,120}"
    )
    for line in src.splitlines():
        s = line.strip()
        if not s or s.startswith(("//", "#", "*", "/*")):
            continue
        if pat.match(line):
            sigs.append(s[:120])
    return sigs[:40]


def build_fallback_repomap(
    root: Path,
    candidate_files: list[str],
    mentioned_fnames: set[str],
    max_tokens: int,
) -> str:
    """Deterministic stdlib fallback when optional tree-sitter packages are not installed."""
    max_chars = int(max_tokens * 3.5)
    mentioned_low = {m.replace("\\", "/").lower() for m in mentioned_fnames}

    scored: list[tuple[int, str, Path]] = []
    for f in candidate_files:
        p = Path(f)
        rel = os.path.relpath(f, root)
        key = rel.replace("\\", "/").lower()
        score = 100 if key in mentioned_low else 10
        if "test" in key:
            score -= 5
        scored.append((score, rel, p))

    scored.sort(key=lambda x: (-x[0], x[1]))
    blocks: list[str] = []
    used = 0
    for _, rel, p in scored:
        sigs = _fallback_extract_signatures(p)
        if not sigs:
            continue
        block = f"{rel}:\n" + "\n".join(f"│{s}" for s in sigs) + "\n"
        if used + len(block) > max_chars and blocks:
            continue
        blocks.append(block)
        used += len(block)
        if used >= max_chars:
            break
    return "\n".join(blocks).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate RepoMap for lmclaude.")
    parser.add_argument("--root", required=True, help="Project root directory")
    parser.add_argument("--tokens", type=int, default=4000, help="Target RepoMap token budget")
    parser.add_argument("--memory", default="", help="Path to memory.md")
    parser.add_argument("--todo", default="", help="Path to TODO.md")
    parser.add_argument("--spec", default="", help="Path to SPEC.md")
    parser.add_argument("--cache-dir", default="", help="External cache base directory")
    parser.add_argument("--stats-file", default="", help="Optional JSONL stats output path")
    parser.add_argument("--force-fallback", action="store_true", help="Force stdlib fallback engine")
    args = parser.parse_args()

    t0 = time.perf_counter()
    root = Path(args.root).resolve()
    if not root.is_dir():
        return 0

    candidate_files = collect_project_files(root)
    if not candidate_files:
        if args.stats_file:
            _append_stats(args.stats_file, root, 0, 0, time.perf_counter() - t0, "none")
        return 0

    if args.memory:
        memory_path = Path(args.memory)
    elif (root / ".lmclaude" / "memory.md").is_file():
        memory_path = root / ".lmclaude" / "memory.md"
    else:
        memory_path = root / "memory.md"

    if args.todo:
        todo_path = Path(args.todo)
    elif (root / ".lmclaude" / "TODO.md").is_file():
        todo_path = root / ".lmclaude" / "TODO.md"
    else:
        todo_path = root / "TODO.md"

    spec_path = Path(args.spec) if args.spec else (root / "SPEC.md")
    mentioned_fnames, mentioned_idents = extract_mentions(
        root, candidate_files, memory_path, spec_path, todo_path=todo_path
    )

    engine = "stdlib-fallback"
    repo_map = ""

    if _AIDER_AVAILABLE and not args.force_fallback:
        engine = "aider-treesitter"
        root_hash = hashlib.sha1(str(root).lower().encode("utf-8")).hexdigest()[:12]
        cache_base = (
            Path(args.cache_dir)
            if args.cache_dir
            else (Path(os.environ.get("TEMP", ".")) / "lmclaude_repomap_cache")
        )
        cache_path = cache_base / f"tags_v4_{root_hash}"

        rm = ExternalCacheRepoMap(
            cache_path=cache_path,
            map_tokens=max(256, args.tokens),
            root=str(root),
            main_model=FastTokenModel(),
            io=SilentIO(),
            repo_content_prefix="",
            verbose=False,
            map_mul_no_files=1,
            refresh="auto",
        )
        try:
            repo_map = rm.get_repo_map(
                chat_files=[],
                other_files=candidate_files,
                mentioned_fnames=mentioned_fnames,
                mentioned_idents=mentioned_idents,
            ) or ""
        finally:
            rm.close_cache()
    else:
        repo_map = build_fallback_repomap(root, candidate_files, mentioned_fnames, max(256, args.tokens))

    repo_map = repo_map.strip()
    elapsed = time.perf_counter() - t0
    if args.stats_file:
        _append_stats(args.stats_file, root, len(candidate_files), len(repo_map), elapsed, engine)

    if repo_map:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.write(repo_map)
        sys.stdout.write("\n")
    return 0


def _append_stats(
    stats_file: str,
    root: Path,
    files_count: int,
    chars: int,
    elapsed_sec: float,
    engine: str,
) -> None:
    try:
        p = Path(stats_file)
        p.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": round(time.time(), 2),
            "engine": engine,
            "root": str(root),
            "files": files_count,
            "chars": chars,
            "est_tokens": int(chars / 3.5) if chars else 0,
            "elapsed_ms": round(elapsed_sec * 1000, 1),
        }
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
