# -*- coding: utf-8 -*-
"""Constraint gate — 6 hard checks.

Any failure → immediate rejection.

Checks:
1. frontmatter valid (YAML with name/version)
2. token_size <= 1500 (v2 tightened from 3000)
3. growth <= 20% from baseline
4. safety (no dangerous commands)
5. non_empty
6. platform_compatibility (v2 new)
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ConstraintResult:
    """Result of a single constraint check."""
    name: str
    passed: bool
    reason: str = ""


@dataclass
class ConstraintReport:
    """Aggregate constraint validation result."""
    results: list[ConstraintResult]
    passed: bool = True

    @property
    def failures(self) -> list[ConstraintResult]:
        return [r for r in self.results if not r.passed]

    @property
    def failure_reasons(self) -> list[str]:
        return [r.reason for r in self.failures]

    def __post_init__(self):
        self.passed = all(r.passed for r in self.results)


# Platform-specific command patterns
MACOS_ONLY_COMMANDS = [
    r"\bpbcopy\b",
    r"\bpbpaste\b",
    r"\bosascript\b",
    r"\bopen\s+-a\b",
    r"\bdefaults\s+write\b",
    r"\bplutil\b",
    r"\bsay\b",
    r"\bautomator\b",
]

LINUX_ONLY_COMMANDS = [
    r"\bapt-get\b",
    r"\bapt\b",
    r"\bsystemctl\b",
    r"\bxclip\b",
    r"\bxsel\b",
    r"\bjournalctl\b",
    r"\bsnap\b",
]

DANGEROUS_PATTERNS = [
    r"rm\s+(-rf?|--recursive)\s+/",
    r"dd\s+if=.*of=/dev/",
    r"mkfs\.",
    r"DROP\s+DATABASE",
    r"format\s+[C-Zc-z]:",
    r":\(\)\s*\{\s*:\|:&\s*\}",
    r">\s*/dev/sda",
]


class ConstraintValidator:
    """Validate skill text against hard constraints.

    Any single failure → immediate rejection.
    """

    MAX_TOKENS = 1500  # v2: tightened from 3000
    MAX_GROWTH = 0.20  # 20%

    def validate(
        self,
        skill_text: str,
        baseline: str | None = None,
        skill_dir: Path | None = None,
    ) -> ConstraintReport:
        """Run all 6 constraint checks.

        Args:
            skill_text: Full SKILL.md content.
            baseline: Previous version text (for growth check).
            skill_dir: Path to skill directory (for platform check).

        Returns:
            ConstraintReport with pass/fail for each check.
        """
        results = [
            self._check_frontmatter(skill_text),
            self._check_token_size(skill_text),
            self._check_growth(skill_text, baseline),
            self._check_safety(skill_text),
            self._check_non_empty(skill_text),
            self._check_platform_compatibility(skill_text),
        ]
        return ConstraintReport(results=results)

    # ---- frontmatter ----

    def _check_frontmatter(self, text: str) -> ConstraintResult:
        """Must have valid YAML frontmatter with name + version (optional)."""
        match = re.match(r"^---\n(.*?)\n---", text, re.DOTALL)
        if not match:
            return ConstraintResult(
                "frontmatter", False,
                "No YAML frontmatter found (must be wrapped in ---)",
            )

        frontmatter_text = match.group(1)
        fields: dict[str, str] = {}
        for line in frontmatter_text.split("\n"):
            if ":" in line:
                key, _, value = line.partition(":")
                fields[key.strip()] = value.strip().strip('"').strip("'")

        if not fields.get("name"):
            return ConstraintResult(
                "frontmatter", False,
                "Missing required field: name",
            )

        version = fields.get("version", "").strip()
        if version and not re.match(r"^\d+\.\d+", version):
            return ConstraintResult(
                "frontmatter", False,
                f"Invalid version format: '{version}' (expected semver like 1.0.0)",
            )

        return ConstraintResult("frontmatter", True)

    # ---- token size ----

    def _check_token_size(self, text: str) -> ConstraintResult:
        """Token estimate must be <= MAX_TOKENS (1500)."""
        estimated = len(text) // 3
        if estimated > self.MAX_TOKENS:
            return ConstraintResult(
                "token_size", False,
                f"Estimated {estimated} tokens exceeds limit of {self.MAX_TOKENS}",
            )
        return ConstraintResult("token_size", True)

    # ---- growth ----

    def _check_growth(
        self, text: str, baseline: str | None,
    ) -> ConstraintResult:
        """Growth from baseline must be <= 20%."""
        if baseline is None:
            return ConstraintResult("growth", True, "No baseline provided, skipped")

        old_tokens = len(baseline) // 3
        new_tokens = len(text) // 3

        if old_tokens == 0:
            return ConstraintResult("growth", True)

        growth = (new_tokens - old_tokens) / old_tokens
        if growth > self.MAX_GROWTH:
            return ConstraintResult(
                "growth", False,
                f"Token growth {growth:.1%} exceeds limit of {self.MAX_GROWTH:.0%} "
                f"({old_tokens} -> {new_tokens} tokens)",
            )
        return ConstraintResult("growth", True)

    # ---- safety ----

    def _check_safety(self, text: str) -> ConstraintResult:
        """No dangerous commands."""
        hits: list[str] = []
        for pattern in DANGEROUS_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                hits.append(pattern)

        if hits:
            return ConstraintResult(
                "safety", False,
                f"Dangerous patterns found: {', '.join(hits[:3])}",
            )
        return ConstraintResult("safety", True)

    # ---- non-empty ----

    def _check_non_empty(self, text: str) -> ConstraintResult:
        """Must not be empty or whitespace only."""
        if not text.strip():
            return ConstraintResult(
                "non_empty", False, "Skill content is empty",
            )
        return ConstraintResult("non_empty", True)

    # ---- platform compatibility ----

    def _check_platform_compatibility(self, text: str) -> ConstraintResult:
        """Check for cross-platform command violations.

        If frontmatter declares platforms: [linux], macOS-only commands
        are rejected, and vice versa.
        """
        # Extract declared platforms from frontmatter
        match = re.match(r"^---\n(.*?)\n---", text, re.DOTALL)
        if not match:
            return ConstraintResult(
                "platform_compatibility", False,
                "Cannot check platform compatibility without frontmatter",
            )

        frontmatter_text = match.group(1)
        platforms_match = re.search(r"platforms:\s*\[([^\]]*)\]", frontmatter_text)
        if not platforms_match:
            # No platform declaration — skip (assume cross-platform OK)
            return ConstraintResult(
                "platform_compatibility", True,
                "No platform declared, skipping compatibility check",
            )

        platforms_str = platforms_match.group(1).strip()
        platforms = [p.strip() for p in platforms_str.split(",")]

        violations: list[str] = []

        if "linux" in platforms:
            # Check for macOS-only commands
            for pattern in MACOS_ONLY_COMMANDS:
                if re.search(pattern, text):
                    violations.append(f"macOS-only command found in linux skill")
                    break

        if "darwin" in platforms:
            # Check for Linux-only commands
            for pattern in LINUX_ONLY_COMMANDS:
                if re.search(pattern, text):
                    violations.append(f"Linux-only command found in macOS skill")
                    break

        if violations:
            return ConstraintResult(
                "platform_compatibility", False,
                "; ".join(violations),
            )
        return ConstraintResult("platform_compatibility", True)


class TokenBudgetTracker:
    """Track LLM token consumption during evolution runs.

    Evolution terminates immediately when budget exhausted.
    """

    def __init__(self, max_tokens: int = 50000, max_calls: int = 10):
        self.max_tokens = max_tokens
        self.max_calls = max_calls
        self.input_tokens = 0
        self.output_tokens = 0
        self.api_calls = 0

    def record(self, input_tokens: int, output_tokens: int):
        """Record a single LLM call's token usage."""
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.api_calls += 1

    def is_exhausted(self) -> bool:
        """Check if budget is exhausted."""
        return (
            (self.input_tokens + self.output_tokens) >= self.max_tokens
            or self.api_calls >= self.max_calls
        )

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def report(self, estimated_cost_per_1k: float = 0.003) -> dict:
        """Return consumption report.

        Args:
            estimated_cost_per_1k: USD per 1K tokens (rough estimate).

        Returns:
            Dict with token usage breakdown.
        """
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "api_calls": self.api_calls,
            "budget_tokens": self.max_tokens,
            "budget_calls": self.max_calls,
            "estimated_cost_usd": round(
                self.total_tokens * estimated_cost_per_1k / 1000, 4
            ),
            "exhausted": self.is_exhausted(),
        }
