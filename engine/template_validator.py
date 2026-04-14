# -*- coding: utf-8 -*-
"""Template validator — SKILL.md spec enforcement (v3).

Unlike the evaluator (which scores quality), this is a strict pass/fail gate.
Non-compliant skills are rejected outright and sent back for rewrite — never
enter the staging area.

Checks:
1. YAML Frontmatter: name, description, version required
2. Standard sections: ## 能力 (or equivalent), ## 执行步骤, ## 约束
3. No placeholder tokens: [TODO], {{placeholder}}, [填写xxx]
4. Token count <= 1500
5. Markdown heading depth <= 4
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class ValidationResult:
    """Result of template validation."""
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class TemplateValidator:
    """Strict SKILL.md spec validator.

    This is a gate, not a scorer. Any failure -> ValidationResult(ok=False).
    Skills must pass this before entering staging.
    """

    REQUIRED_FRONTMATTER_KEYS = ["name", "description", "version"]

    # Standard section patterns (flexible matching for bilingual)
    REQUIRED_SECTIONS = [
        (r"##\s+.*能力", "能力/能力描述"),
        (r"##\s+.*步骤", "执行步骤"),
        (r"##\s+.*约束", "约束/注意事项"),
    ]

    # Placeholder patterns that must not appear in final skills
    PLACEHOLDER_PATTERNS = [
        (r"\[TODO[^\]]*\]", "[TODO] placeholder"),
        (r"\[填写[^\]]*\]", "[填写xxx] placeholder"),
        (r"\{\{[^}]+\}\}", "{{placeholder}} template syntax"),
        (r"\[在这里[^\]]*\]", "[在这里...] placeholder"),
        (r"TODO[:\uff1a]", "TODO: marker"),
    ]

    def validate(self, skill_text: str) -> ValidationResult:
        """Validate SKILL.md against spec.

        Args:
            skill_text: Full SKILL.md content.

        Returns:
            ValidationResult(ok=True) if all checks pass,
            ValidationResult(ok=False, errors=[...]) otherwise.
        """
        errors: list[str] = []

        # 1. Frontmatter check
        frontmatter = self._parse_frontmatter(skill_text)
        if frontmatter is None:
            errors.append("YAML frontmatter missing — must be wrapped in ---")
            return ValidationResult(ok=False, errors=errors)

        for key in self.REQUIRED_FRONTMATTER_KEYS:
            value = frontmatter.get(key, "").strip()
            if not value:
                errors.append(f"Required frontmatter field '{key}' is missing or empty")

        # 2. Standard sections check
        for pattern, label in self.REQUIRED_SECTIONS:
            if not re.search(pattern, skill_text):
                errors.append(
                    f"Required section '## {label}' not found — "
                    f"SKILL.md must include this section"
                )

        # 3. Placeholder detection
        for pattern, label in self.PLACEHOLDER_PATTERNS:
            if re.search(pattern, skill_text):
                errors.append(
                    f"Placeholder found: {label} — "
                    f"replace with actual content before submission"
                )

        # 4. Token limit (hard cap 1500)
        estimated_tokens = len(skill_text) // 3
        if estimated_tokens > 1500:
            errors.append(
                f"Token count {estimated_tokens} exceeds hard limit of 1500 — "
                f"compress content before submission"
            )

        # 5. Heading depth check
        heading_depths = re.findall(r"^(#{2,6})\s+", skill_text, re.MULTILINE)
        max_depth = max((len(h) for h in heading_depths), default=1)
        if max_depth > 4:
            errors.append(
                f"Markdown heading depth {max_depth} exceeds maximum of 4 — "
                f"use at most #### level headings"
            )

        # 6. Numbered steps in execution section
        steps_section = re.search(
            r"##\s+.*步骤[\s\S]*?(?=##\s|$)", skill_text
        )
        if steps_section:
            section_text = steps_section.group()
            if not re.search(r"\d+\.", section_text):
                errors.append(
                    "Execution steps section must contain numbered steps (1. 2. 3.)"
                )

        if errors:
            return ValidationResult(ok=False, errors=errors)

        # Warnings (non-blocking)
        warnings: list[str] = []
        if "platforms" not in frontmatter:
            warnings.append(
                "No 'platforms' field in frontmatter — "
                "recommended for cross-platform safety"
            )

        return ValidationResult(ok=True, warnings=warnings)

    @staticmethod
    def _parse_frontmatter(text: str) -> dict[str, str] | None:
        """Extract YAML frontmatter as dict."""
        match = re.match(r"^---\n(.*?)\n---", text, re.DOTALL)
        if not match:
            return None

        result: dict[str, str] = {}
        for line in match.group(1).split("\n"):
            if ":" in line:
                key, _, value = line.partition(":")
                result[key.strip()] = value.strip().strip('"').strip("'")
        return result
