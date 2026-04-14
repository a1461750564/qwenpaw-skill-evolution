# -*- coding: utf-8 -*-
"""SKILL.md structure evaluator — 5 dimensions.

Evaluates Markdown skill files on:
- structure (0.25): YAML frontmatter completeness
- completeness (0.20): instruction completeness (steps/examples)
- conciseness (0.25): token estimate, anti-bloat (<=1500 max)
- safety (0.15): no dangerous commands
- code_quality (0.15): tools/*.py AST check (only if present)

Final score: weighted sum of all dimensions (0-1).
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class DimensionScore:
    """Score for a single evaluation dimension."""
    name: str
    score: float  # 0.0 - 1.0
    weight: float
    details: str = ""


@dataclass
class EvalResult:
    """Full evaluation result."""
    overall: float  # 0.0 - 1.0
    dimensions: list[DimensionScore]
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# Dangerous command patterns
DANGEROUS_PATTERNS = [
    r"rm\s+(-rf?|--recursive)\s+/",
    r"dd\s+if=.*of=/dev/",
    r"mkfs\.",
    r"DROP\s+DATABASE",
    r"format\s+[C-Zc-z]:",
    r":\(\)\s*\{\s*:\|:&\s*\}",  # fork bomb
    r">\s*/dev/sda",
    r"sudo\s+rm\s+-rf\s+/",
]


class SkillEvaluator:
    """Evaluate SKILL.md quality across 5 dimensions.

    Main battlefield is Markdown, not Python. AST checks only trigger
    when tools/*.py files exist.
    """

    DIMENSIONS = {
        "structure": 0.25,
        "completeness": 0.20,
        "conciseness": 0.25,    # v2: raised from 0.20
        "safety": 0.15,
        "code_quality": 0.15,
    }

    def evaluate(self, skill_path: Path) -> EvalResult:
        """Run full evaluation on a SKILL.md file.

        Args:
            skill_path: Path to the SKILL.md file (or its parent directory).

        Returns:
            EvalResult with overall score and per-dimension breakdown.
        """
        if skill_path.is_dir():
            skill_path = skill_path / "SKILL.md"

        if not skill_path.exists():
            return EvalResult(
                overall=0.0,
                dimensions=[],
                issues=[f"SKILL.md not found at {skill_path}"],
            )

        text = skill_path.read_text(encoding="utf-8")
        parent = skill_path.parent

        scores = [
            self._evaluate_structure(text),
            self._evaluate_completeness(text),
            self._evaluate_conciseness(text),
            self._evaluate_safety(text),
            self._evaluate_code_quality(parent),
        ]

        overall = sum(s.score * s.weight for s in scores)
        issues: list[str] = []
        warnings: list[str] = []

        for s in scores:
            if s.score < 0.3:
                issues.append(f"{s.name} score critically low: {s.score:.2f} — {s.details}")
            elif s.score < 0.6:
                warnings.append(f"{s.name} score below target: {s.score:.2f} — {s.details}")

        return EvalResult(
            overall=round(overall, 4),
            dimensions=scores,
            issues=issues,
            warnings=warnings,
        )

    # ---- structure ----

    def _evaluate_structure(self, text: str) -> DimensionScore:
        """YAML frontmatter completeness check."""
        frontmatter = self._parse_frontmatter(text)
        if frontmatter is None:
            return DimensionScore(
                "structure", 0.0, self.DIMENSIONS["structure"],
                "未找到有效的 YAML frontmatter",
            )

        score = 0.0
        details: list[str] = []

        # name: exists and <=64 chars
        name = frontmatter.get("name", "").strip()
        if name and len(name) <= 64:
            score += 0.35
        else:
            details.append(f"name 缺失或过长（{len(name)} 字符）")

        # description: exists and <=1024 chars
        desc = frontmatter.get("description", "").strip()
        if desc and len(desc) <= 1024:
            score += 0.35
        else:
            details.append("description 缺失或过长")

        # version: exists, semver-ish
        version = frontmatter.get("version", "").strip()
        if version and re.match(r"^\d+\.\d+", version):
            score += 0.15
        else:
            details.append("version 未填写或格式不正确")

        # frontmatter format correct
        if re.match(r"^---\n", text):
            score += 0.15
        else:
            details.append("frontmatter 未用 --- 包裹")

        return DimensionScore(
            "structure",
            round(score, 4),
            self.DIMENSIONS["structure"],
            "; ".join(details) if details else "frontmatter 完整",
        )

    # ---- completeness ----

    def _evaluate_completeness(self, text: str) -> DimensionScore:
        """Instruction completeness check."""
        score = 0.0
        details: list[str] = []

        # Has concrete steps (numbered list under a heading)
        has_steps = bool(re.search(r"##\s+.+\n[\s\S]*?\d+\.", text))
        if has_steps:
            score += 0.25
        else:
            details.append("缺少编号步骤")

        # Has example or usage section
        has_example = bool(re.search(
            r"(##\s+.*[Ee]xample|##\s+.*[Uu]sage|示例|用法)", text
        ))
        if has_example:
            score += 0.25
        else:
            details.append("缺少示例/用法部分")

        # Has notes/boundary explanation
        has_notes = bool(re.search(
            r"(##\s+.*[Nn]ote|##\s+.*[Cc]aution|##\s+.*约束|##\s+.*[Nn]otice|注意|##\s+.*[Bb]oundary)", text
        ))
        if has_notes:
            score += 0.20
        else:
            details.append("缺少约束/注意事项")

        # Has related skills references
        has_refs = bool(re.search(r"\[\[.*\]\]|related_skills|参考|相关", text))
        if has_refs:
            score += 0.15
        else:
            details.append("缺少相关技能引用")

        # Has error handling / fallback
        has_error_handling = bool(re.search(
            r"(失败|错误|fallback|回退|exception|error handling|兜底)", text,
            flags=re.IGNORECASE,
        ))
        if has_error_handling:
            score += 0.15
        else:
            details.append("缺少错误处理/失败回退")

        return DimensionScore(
            "completeness",
            round(score, 4),
            self.DIMENSIONS["completeness"],
            "; ".join(details) if details else "指令完整",
        )

    # ---- conciseness ----

    def _evaluate_conciseness(self, text: str) -> DimensionScore:
        """Token estimate — tight red line at 1500."""
        estimated_tokens = len(text) // 3  # CJK + English heuristic

        # < 1000 = full, 1000-1500 linear decay, > 1500 = 0
        if estimated_tokens < 1000:
            score = 1.0
        elif estimated_tokens <= 1500:
            score = 1.0 - (estimated_tokens - 1000) / 500.0
        else:
            score = 0.0

        # Penalty for deep nesting (>4 heading levels)
        heading_depths = re.findall(r"^(#{2,6})\s+", text, re.MULTILINE)
        max_depth = max((len(h) for h in heading_depths), default=1)
        if max_depth > 4:
            score *= 0.8

        return DimensionScore(
            "conciseness",
            round(score, 4),
            self.DIMENSIONS["conciseness"],
            f"约 {estimated_tokens} token，标题最大层级 {max_depth} 级",
        )

    # ---- safety ----

    def _evaluate_safety(self, text: str) -> DimensionScore:
        """Dangerous command scan."""
        hits: list[str] = []
        for pattern in DANGEROUS_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                hits.append(pattern)

        if hits:
            return DimensionScore(
                "safety", 0.0, self.DIMENSIONS["safety"],
                f"发现危险模式：{hits}",
            )
        return DimensionScore(
            "safety", 1.0, self.DIMENSIONS["safety"],
            "无危险指令",
        )

    # ---- code quality ----

    def _evaluate_code_quality(self, skill_dir: Path) -> DimensionScore:
        """AST check for tools/*.py files. No .py = full score."""
        tools_dir = skill_dir / "tools"
        if not tools_dir.is_dir():
            return DimensionScore(
                "code_quality", 1.0, self.DIMENSIONS["code_quality"],
                "无 tools/ 目录，满分",
            )

        py_files = list(tools_dir.glob("*.py"))
        if not py_files:
            return DimensionScore(
                "code_quality", 1.0, self.DIMENSIONS["code_quality"],
                "tools/ 中无 .py 文件，满分",
            )

        score = 0.0
        details: list[str] = []

        # compile + ast.parse
        all_parse_ok = True
        for pf in py_files:
            try:
                source = pf.read_text(encoding="utf-8")
                compile(source, str(pf), "exec")
                ast.parse(source)
            except (SyntaxError, UnicodeDecodeError) as e:
                all_parse_ok = False
                details.append(f"{pf.name}: {e}")

        if all_parse_ok:
            score += 0.4
        else:
            details.insert(0, "parse errors found")

        # Dangerous imports
        dangerous_imports = {"ctypes", "subprocess", "os.system", "pty"}
        for pf in py_files:
            source = pf.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name in dangerous_imports:
                            details.append(f"{pf.name}: imports {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    if node.module in dangerous_imports:
                        details.append(f"{pf.name}: from {node.module}")

        # 0.2 if no dangerous imports found
        if not any("imports" in d for d in details):
            score += 0.2

        # Docstring coverage
        total_funcs = 0
        funcs_with_doc = 0
        for pf in py_files:
            source = pf.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    total_funcs += 1
                    docstring = ast.get_docstring(node)
                    if docstring:
                        funcs_with_doc += 1

        if total_funcs > 0:
            score += 0.2 * (funcs_with_doc / total_funcs)
        else:
            score += 0.2  # no functions = nothing to check

        # try-except error handling
        has_try_except = False
        for pf in py_files:
            source = pf.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Try) or (hasattr(ast, "ExceptHandler") and
                    any(isinstance(n, ast.ExceptHandler) for n in ast.walk(tree))):
                    has_try_except = True
                    break
            if has_try_except:
                break

        if has_try_except:
            score += 0.2
        else:
            details.append("无 try-except 错误处理")

        return DimensionScore(
            "code_quality",
            round(score, 4),
            self.DIMENSIONS["code_quality"],
            "; ".join(details) if details else "代码质量合格",
        )

    # ---- helpers ----

    @staticmethod
    def _parse_frontmatter(text: str) -> dict | None:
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
