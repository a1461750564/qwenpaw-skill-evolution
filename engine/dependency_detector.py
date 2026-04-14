# -*- coding: utf-8 -*-
"""Dependency detector — scan shell/import → requirements.

Detects dependencies from:
1. Shell commands in SKILL.md (extracted_commands, require_bins)
2. Python import statements (non-stdlib modules)
3. SKILL.md frontmatter require_bins / require_envs declarations

Output: list of Dependency objects written to frontmatter.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field

# Standard library modules (Python 3.8+) — excluded from import detection
STDLIB_MODULES = frozenset({
    "os", "sys", "re", "json", "pathlib", "subprocess", "shutil", "hashlib",
    "logging", "datetime", "time", "collections", "itertools", "functools",
    "typing", "dataclasses", "abc", "contextlib", "copy", "enum", "io",
    "math", "string", "textwrap", "unicodedata", "struct", "codecs",
    "pprint", "reprlib", "traceback", "warnings", "inspect", "importlib",
    "pkgutil", "threading", "multiprocessing", "concurrent", "asyncio",
    "socket", "ssl", "http", "urllib", "email", "html", "xml", "csv",
    "configparser", "argparse", "getopt", "tempfile", "glob", "fnmatch",
    "stat", "fileinput", "filecmp", "pickle", "shelve", "sqlite3",
    "xmlrpc", "zipfile", "tarfile", "gzip", "bz2", "lzma", "zlib",
    "unittest", "doctest", "test", "webbrowser", "cgi", "cgitb",
    "platform", "errno", "signal", "mmap", "ctypes", "atexit",
    "builtins", "operator", "decimal", "fractions", "random", "secrets",
    "statistics", "array", "bisect", "heapq", "queue", "types",
    "weakref", "dis", "ast", "token", "tokenize", "symtable", "compileall",
    "pdb", "profile", "timeit", "trace", "gc",
})

# Common built-in shell commands — excluded from command detection
BUILTIN_COMMANDS = frozenset({
    "cd", "ls", "echo", "pwd", "cat", "mkdir", "rm", "cp", "mv",
    "touch", "chmod", "chown", "grep", "find", "sed", "awk", "head",
    "tail", "sort", "uniq", "wc", "cut", "tr", "tee", "less", "more",
    "man", "which", "whoami", "date", "sleep", "kill", "ps", "top",
    "ping", "curl", "wget", "ssh", "scp", "tar", "gzip", "gunzip",
    "unzip", "zip", "diff", "patch", "wc", "xargs", "ln", "df", "du",
    "mount", "umount", "export", "source", "alias", "unalias", "set",
    "unset", "env", "printenv", "true", "false", "test", "seq",
    "basename", "dirname", "read", "shift", "exit", "return", "break",
    "continue", "if", "then", "else", "fi", "for", "while", "do", "done",
    "case", "esac", "function", "select", "until",
})

# Command → package mapping (common tools that differ from command name)
COMMAND_TO_PKG = {
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffmpeg",
    "ollama": "ollama",
    "docker": "docker",
    "docker-compose": "docker-compose",
    "kubectl": "kubectl",
    "helm": "helm",
    "terraform": "terraform",
    "ansible": "ansible",
    "jq": "jq",
    "yq": "yq",
    "rg": "ripgrep",
    "fd": "fd-find",
    "bat": "bat",
    "exa": "exa",
    "eza": "eza",
    "fzf": "fzf",
    "tmux": "tmux",
    "neovim": "neovim",
    "nvim": "neovim",
    "pip3": "pip",
    "pipx": "pipx",
    "poetry": "poetry",
    "npm": "nodejs",
    "npx": "nodejs",
    "yarn": "nodejs",
    "pnpm": "nodejs",
    "python3": "python3",
    "python3.11": "python3.11",
    "python3.12": "python3.12",
    "node": "nodejs",
    "nodejs": "nodejs",
    "java": "openjdk",
    "javac": "openjdk",
    "rustc": "rust",
    "cargo": "rust",
    "go": "golang",
    "ruby": "ruby",
    "gem": "ruby",
    "bundle": "ruby-bundler",
    "brew": "homebrew",
    "apt-get": None,  # Skip package managers
    "apt": None,
    "yum": None,
    "dnf": None,
    "pacman": None,
    "apk": None,
    "pip": None,
    "conda": None,
    "mamba": None,
    "sudo": None,
    "su": None,
    "bash": None,
    "zsh": None,
    "sh": None,
}

# Python import pattern
PYTHON_IMPORT_RE = re.compile(r"^(?:import|from)\s+([a-zA-Z_]\w*)", re.MULTILINE)

# Shell command pattern: lines starting with $ or ```bash blocks
SHELL_CMD_RE = re.compile(
    r"(?:^|\n)\s*\$\s+(.+?)(?:\s*#.*)?$|"  # $ command lines
    r"```(?:bash|sh|shell)\n(.*?)```",       # code blocks
    re.MULTILINE | re.DOTALL,
)

# Inline backtick commands in SKILL.md step descriptions
INLINE_CMD_RE = re.compile(r"`([^`\n]{2,})`")

# Individual command extraction from code blocks
CMD_EXTRACT_RE = re.compile(r"(?:^|\n)\s*([a-zA-Z_][a-zA-Z0-9_.-]*)")

# SKILL.md require_bins / require_envs patterns
REQUIRE_BINS_RE = re.compile(r"require_bins:\s*\[([^\]]*)\]")
REQUIRE_ENVS_RE = re.compile(r"require_envs:\s*\[([^\]]*)\]")


@dataclass
class Dependency:
    """A detected dependency."""
    name: str
    dep_type: str  # "binary" | "python" | "env"
    required: bool = True
    source: str = ""  # How it was detected

    def __hash__(self):
        return hash((self.name, self.dep_type))

    def __eq__(self, other):
        if not isinstance(other, Dependency):
            return NotImplemented
        return self.name == other.name and self.dep_type == other.dep_type


class DependencyDetector:
    """Detect dependencies from SKILL.md and context."""

    def detect(
        self,
        skill_text: str,
        commands: list[str] | None = None,
        python_sources: list[str] | None = None,
    ) -> list[Dependency]:
        """Detect dependencies.

        Args:
            skill_text: Full SKILL.md content.
            commands: Optional list of executed shell commands.
            python_sources: Optional list of Python source strings.

        Returns:
            Deduplicated list of Dependency objects.
        """
        deps: dict[tuple[str, str], Dependency] = {}

        # 1. Scan SKILL.md for require_bins / require_envs declarations
        self._scan_frontmatter_declares(skill_text, deps)

        # 2. Scan SKILL.md for shell commands
        self._scan_shell_commands(skill_text, deps)

        # 3. Scan SKILL.md for Python imports
        self._scan_python_imports(skill_text, deps)

        # 4. Scan provided command list
        if commands:
            for cmd in commands:
                self._extract_command_dep(cmd, deps)

        # 5. Scan Python source strings
        if python_sources:
            for source in python_sources:
                self._scan_python_source(source, deps)

        return sorted(deps.values(), key=lambda d: (d.dep_type, d.name))

    def update_skill_frontmatter(
        self, skill_text: str, dependencies: list[Dependency],
    ) -> str:
        """Write detected dependencies into SKILL.md frontmatter.

        Adds/updates require_bins and require_envs fields.

        Args:
            skill_text: Original SKILL.md content.
            dependencies: List of Dependency objects.

        Returns:
            Updated SKILL.md with dependency fields in frontmatter.
        """
        binaries = sorted({d.name for d in dependencies if d.dep_type == "binary"})
        envs = sorted({d.name for d in dependencies if d.dep_type == "env"})

        # Find frontmatter end
        match = re.match(r"^---\n(.*?)\n---", skill_text, re.DOTALL)
        if not match:
            # No frontmatter — prepend one
            fields = []
            if binaries:
                fields.append(f"require_bins: [{', '.join(binaries)}]")
            if envs:
                fields.append(f"require_envs: [{', '.join(envs)}]")
            if fields:
                return "---\n" + "\n".join(fields) + "\n---\n\n" + skill_text
            return skill_text

        frontmatter = match.group(1)
        rest = skill_text[match.end():]

        # Remove existing require_bins / require_envs lines
        frontmatter = re.sub(r"^require_bins:.*\n?", "", frontmatter, flags=re.MULTILINE)
        frontmatter = re.sub(r"^require_envs:.*\n?", "", frontmatter, flags=re.MULTILINE)

        # Add new lines
        lines = frontmatter.rstrip().split("\n")
        if binaries:
            lines.append(f"require_bins: [{', '.join(binaries)}]")
        if envs:
            lines.append(f"require_envs: [{', '.join(envs)}]")

        return "---\n" + "\n".join(lines) + "\n---\n" + rest

    # ---- Internal methods ----

    def _scan_frontmatter_declares(
        self, text: str, deps: dict[tuple[str, str], Dependency],
    ):
        """Extract require_bins / require_envs from frontmatter."""
        for m in REQUIRE_BINS_RE.finditer(text):
            for name in m.group(1).split(","):
                name = name.strip().strip('"').strip("'")
                if name:
                    key = (name, "binary")
                    if key not in deps:
                        deps[key] = Dependency(
                            name=name, dep_type="binary",
                            source="frontmatter",
                        )

        for m in REQUIRE_ENVS_RE.finditer(text):
            for name in m.group(1).split(","):
                name = name.strip().strip('"').strip("'")
                if name:
                    key = (name, "env")
                    if key not in deps:
                        deps[key] = Dependency(
                            name=name, dep_type="env",
                            source="frontmatter",
                        )

    def _scan_shell_commands(
        self, text: str, deps: dict[tuple[str, str], Dependency],
    ):
        """Extract commands from SKILL.md text."""
        for m in SHELL_CMD_RE.finditer(text):
            if m.group(1):
                # $ command line
                self._extract_command_dep(m.group(1).strip(), deps)
            elif m.group(2):
                # code block
                block = m.group(2)
                for line in block.split("\n"):
                    line = line.strip()
                    if line and not line.startswith("#"):
                        # Take first word as command
                        cmd = line.split()[0] if line.split() else ""
                        if cmd:
                            self._extract_command_dep(cmd, deps)

        # Also extract inline backtick commands: `ffmpeg -i input.mp4`
        for m in INLINE_CMD_RE.finditer(text):
            cmd_text = m.group(1).strip()
            # Take first word as command
            first_word = cmd_text.split()[0] if cmd_text.split() else ""
            if first_word:
                self._extract_command_dep(first_word, deps)

    def _extract_command_dep(
        self, cmd: str, deps: dict[tuple[str, str], Dependency],
    ):
        """Extract a single command as a dependency."""
        # Strip arguments, pipes, redirections
        cmd = cmd.split()[0] if cmd.split() else cmd
        cmd = cmd.lstrip("./").lstrip("/")  # Strip path prefixes

        if not cmd or cmd in BUILTIN_COMMANDS:
            return

        # Map to package name
        pkg = COMMAND_TO_PKG.get(cmd)
        if pkg is None:
            # Unknown command — record as-is
            key = (cmd, "binary")
            if key not in deps:
                deps[key] = Dependency(
                    name=cmd, dep_type="binary",
                    source="shell_command",
                )
        elif pkg:  # Non-None means record it (None = skip like package managers)
            key = (pkg, "binary")
            if key not in deps:
                deps[key] = Dependency(
                    name=pkg, dep_type="binary",
                    source="shell_command",
                )

    def _scan_python_imports(
        self, text: str, deps: dict[tuple[str, str], Dependency],
    ):
        """Extract Python imports from SKILL.md code blocks."""
        # Find Python code blocks
        py_blocks = re.findall(r"```(?:python|py)\n(.*?)```", text, re.DOTALL)
        for block in py_blocks:
            self._scan_python_source(block, deps)

    def _scan_python_source(
        self, source: str, deps: dict[tuple[str, str], Dependency],
    ):
        """Extract imports from Python source code."""
        for m in PYTHON_IMPORT_RE.finditer(source):
            module = m.group(1)
            if module.lower() not in STDLIB_MODULES:
                key = (module, "python")
                if key not in deps:
                    deps[key] = Dependency(
                        name=module, dep_type="python",
                        source="python_import",
                    )
