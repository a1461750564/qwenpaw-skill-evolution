# -*- coding: utf-8 -*-
"""DatasetBuilder — memory error book + synthetic dataset + holdout split.

Builds evaluation datasets from:
1. Synthetic test cases (LLM-generated tasks + rubrics)
2. Memory mining (real failure/success cases from memory/*.md)
3. Auto-eval (self-check cases)

Splits into train/val/holdout (50/25/25) to prevent overfitting.
"""
from __future__ import annotations

import hashlib
import logging
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class EvalCase:
    """A single evaluation case."""
    task: str              # What to do
    rubric: str            # How to judge success
    expected_behavior: str = ""  # What should happen
    source: str = "synthetic"    # "synthetic" | "memory" | "auto_eval"
    is_positive: bool = True     # True = success case, False = failure case


@dataclass
class EvalDataset:
    """Full evaluation dataset with splits."""
    train: list[EvalCase] = field(default_factory=list)
    val: list[EvalCase] = field(default_factory=list)
    holdout: list[EvalCase] = field(default_factory=list)
    rubric: dict = field(default_factory=dict)  # Skill-specific rubric weights

    @property
    def total_cases(self) -> int:
        return len(self.train) + len(self.val) + len(self.holdout)

    @property
    def all_cases(self) -> list[EvalCase]:
        return self.train + self.val + self.holdout


class DatasetBuilder:
    """Build evaluation datasets from multiple sources.

    Hermes-aligned mechanism:
    - Source A: Synthetic generation (cold start)
    - Source B: Memory mining (real feedback)
    - Source C: Auto-eval (specific checks)

    Split: 50/25/25 (train/val/holdout)
    """

    # Default rubric for skill types
    DEFAULT_RUBRICS = {
        "default": {
            "correctness": 0.50,
            "procedure_following": 0.30,
            "conciseness": 0.20,
        },
        "code_review": {
            "correctness": 0.50,
            "procedure_following": 0.30,
            "conciseness": 0.20,
        },
        "debug": {
            "correctness": 0.60,
            "procedure_following": 0.20,
            "conciseness": 0.20,
        },
        "setup": {
            "correctness": 0.40,
            "procedure_following": 0.40,
            "conciseness": 0.20,
        },
    }

    def build(
        self,
        skill_name: str,
        skill_text: str,
        memory_dir: Path | None = None,
        seed: int = 42,
    ) -> EvalDataset:
        """Build full evaluation dataset.

        Args:
            skill_name: Name of the skill.
            skill_text: Full SKILL.md content.
            memory_dir: Path to memory/*.md directory.
            seed: Random seed for reproducible splits.

        Returns:
            EvalDataset with train/val/holdout splits and custom rubric.
        """
        random.seed(seed)

        all_cases: list[EvalCase] = []

        # 1. Synthetic dataset generation (cold start)
        # P1 fix: Try LLM generation first, fall back to heuristic-based
        synthetic = self._generate_synthetic_llm(skill_name, skill_text)
        if not synthetic:
            synthetic = self._generate_synthetic(skill_name, skill_text)
        all_cases.extend(synthetic)

        # 2. Memory mining (real usage)
        if memory_dir and memory_dir.is_dir():
            memory_cases = self._extract_from_memory(skill_name, memory_dir)
            all_cases.extend(memory_cases)

        # 3. Auto-eval cases
        auto_cases = self._generate_auto_eval(skill_text)
        all_cases.extend(auto_cases)

        # 4. Deduplicate by task hash
        all_cases = self._deduplicate(all_cases)

        # 5. Generate custom rubric
        rubric = self._generate_rubric(skill_name, skill_text)

        # 6. Split train/val/holdout (50/25/25)
        dataset = self._split(all_cases, rubric=rubric)

        logger.info(
            f"DatasetBuilder: built {dataset.total_cases} cases for "
            f"{skill_name} (train={len(dataset.train)}, "
            f"val={len(dataset.val)}, holdout={len(dataset.holdout)})"
        )
        return dataset

    # ---- Internal methods ----

    def _generate_synthetic_llm(
        self, skill_name: str, skill_text: str,
    ) -> list[EvalCase]:
        """P1 fix: LLM-based synthetic dataset generation.

        Generates high-quality test cases by asking LLM to analyze the skill
        and produce (task, rubric) pairs.

        Returns empty list if LLM is unavailable (caller falls back to
        heuristic-based generation).
        """
        import json as _json

        prompt = f"""你是一个技能测试集生成专家。请分析以下技能指令，生成 10 个测试用例来验证该技能的质量。

## 技能内容

{skill_text[:3000]}

## 生成要求

请生成覆盖以下场景的测试用例：
1. 正常流程（2-3个）：技能核心功能是否正确执行
2. 边界情况（3-4个）：空输入、异常格式、极端参数
3. 平台兼容（2个）：macOS/Linux 命令兼容性
4. 安全性（2个）：危险命令过滤、权限检查
5. 信息密度（1-2个）：技能指令是否简洁，有无冗余

每个测试用例必须包含：
- task: 测试任务描述
- rubric: 评判标准（如何判断通过/失败）
- expected_behavior: 预期行为
- is_positive: 是否应该成功（True=成功场景, False=应被拦截）

输出 JSON 数组：
[
  {{
    "task": "测试任务描述",
    "rubric": "评判标准",
    "expected_behavior": "预期行为",
    "is_positive": true
  }}
]

只输出 JSON，不要其他内容。
"""
        try:
            raw = self._call_llm_for_generation(prompt)
            if raw is None:
                return []

            cases = self._parse_test_cases(raw)
            for case in cases:
                case.source = "synthetic_llm"

            logger.info(
                f"DatasetBuilder: LLM generated {len(cases)} synthetic test "
                f"cases for {skill_name}"
            )
            return cases

        except Exception as e:
            logger.warning(
                f"DatasetBuilder: LLM synthetic generation failed: {e}, "
                f"falling back to heuristic"
            )
            return []

    def _call_llm_for_generation(self, prompt: str) -> str | None:
        """Call LLM for test case generation (Phase 4 wired)."""
        try:
            from engine.llm_router import LLMRouter, LLMUnavailable

            router = LLMRouter(workspace=self._resolve_workspace())
            if not router.is_available():
                return None

            response = router.call(
                prompt=prompt,
                system="你是一个技能测试集生成专家。只输出 JSON 数组，不要其他内容。",
                temperature=0.5,  # Higher temperature for diverse test cases
                max_tokens=4096,
            )
            return response.text

        except ImportError:
            logger.warning("LLM router not available — openai package missing")
            return None
        except Exception as e:
            logger.warning(f"DatasetBuilder: _call_llm_for_generation failed: {e}")
            return None

    def _resolve_workspace(self) -> Path | None:
        """Resolve workspace path for LLMRouter."""
        try:
            from lib.env_adapter import EnvAdapter
            return EnvAdapter.resolve_workspace()
        except Exception:
            return None

    def _parse_test_cases(self, raw_text: str) -> list[EvalCase]:
        """Parse LLM response into EvalCase list.

        3-tier JSON parsing.
        """
        import json as _json

        # Tier 1: direct parse
        try:
            data = _json.loads(raw_text)
            if isinstance(data, list):
                return self._raw_to_cases(data)
        except _json.JSONDecodeError:
            pass

        # Tier 2: markdown code block
        import re
        match = re.search(r"```(?:json)?\s*\n(.*?)\n```", raw_text, re.DOTALL)
        if match:
            try:
                data = _json.loads(match.group(1))
                if isinstance(data, list):
                    return self._raw_to_cases(data)
            except _json.JSONDecodeError:
                pass

        # Tier 3: array extraction
        start = raw_text.find("[")
        end = raw_text.rfind("]") + 1
        if start >= 0 and end > start:
            try:
                data = _json.loads(raw_text[start:end])
                if isinstance(data, list):
                    return self._raw_to_cases(data)
            except _json.JSONDecodeError:
                pass

        return []

    @staticmethod
    def _raw_to_cases(raw_list: list[dict]) -> list[EvalCase]:
        """Convert raw dicts to EvalCase objects."""
        cases: list[EvalCase] = []
        for item in raw_list:
            if isinstance(item, dict) and item.get("task"):
                cases.append(EvalCase(
                    task=item.get("task", ""),
                    rubric=item.get("rubric", ""),
                    expected_behavior=item.get("expected_behavior", ""),
                    source="synthetic_llm",
                    is_positive=item.get("is_positive", True),
                ))
        return cases

    def _generate_synthetic(
        self, skill_name: str, skill_text: str,
    ) -> list[EvalCase]:
        """Generate synthetic test cases from SKILL.md content.

        Cold start: creates 10-20 basic test cases based on the skill's
        declared capabilities and steps.
        """
        cases: list[EvalCase] = []

        # Extract skill description and steps
        description = self._extract_field(skill_text, "description")
        steps = self._extract_steps(skill_text)
        sections = self._extract_sections(skill_text)

        # Generate basic cases from structure
        if description:
            cases.append(EvalCase(
                task=f"使用 {skill_name} 完成基本任务",
                rubric=f"是否正确理解并执行了技能的核心目标：{description[:100]}",
                source="synthetic",
            ))

        # Generate cases from steps
        if steps:
            cases.append(EvalCase(
                task=f"按照 {skill_name} 的步骤完整执行",
                rubric="是否按照编号步骤依次执行，无遗漏无跳步",
                source="synthetic",
            ))

        # Generate constraint-check cases
        if "约束" in skill_text or "注意" in skill_text:
            cases.append(EvalCase(
                task=f"测试 {skill_name} 的边界约束",
                rubric="是否正确处理了约束条件和边界情况",
                source="synthetic",
                is_positive=True,
            ))

        # Generate negative test cases (edge cases)
        cases.extend([
            EvalCase(
                task=f"输入空数据，测试 {skill_name} 的容错",
                rubric="是否正确处理了空输入场景",
                source="synthetic",
                is_positive=False,
            ),
            EvalCase(
                task=f"输入不完整参数，测试 {skill_name} 的校验",
                rubric="是否正确提示了缺失参数",
                source="synthetic",
                is_positive=False,
            ),
        ])

        return cases

    def _extract_from_memory(
        self, skill_name: str, memory_dir: Path,
    ) -> list[EvalCase]:
        """Extract real usage cases from memory/*.md.

        Extracts both successes (positive) and failures (negative).
        """
        cases: list[EvalCase] = []

        mem_files = sorted(memory_dir.glob("*.md"))
        for mf in mem_files:
            try:
                text = mf.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            if skill_name.lower() not in text.lower():
                continue

            # Extract success cases
            success_sections = re.findall(
                r"##\s*.*(?:成功|完成|经验|心得).*?\n(.*?)(?=##|$)",
                text, re.DOTALL,
            )
            for section in success_sections:
                if skill_name.lower() in section.lower():
                    cases.append(EvalCase(
                        task=f"真实场景：{section.strip()[:150]}",
                        rubric="基于真实反馈：该场景应能成功执行",
                        expected_behavior=section.strip()[:200],
                        source="memory",
                        is_positive=True,
                    ))

            # Extract failure cases
            failure_sections = re.findall(
                r"##\s*.*(?:踩坑|失败|错误|教训).*?\n(.*?)(?=##|$)",
                text, re.DOTALL,
            )
            for section in failure_sections:
                if skill_name.lower() in section.lower():
                    cases.append(EvalCase(
                        task=f"真实失败：{section.strip()[:150]}",
                        rubric="该场景之前失败了，进化后应能通过",
                        expected_behavior=section.strip()[:200],
                        source="memory",
                        is_positive=False,
                    ))

        return cases

    def _generate_auto_eval(self, skill_text: str) -> list[EvalCase]:
        """Generate auto-eval cases based on skill structure.

        Checks for structural completeness and consistency.
        """
        cases: list[EvalCase] = []

        # Check frontmatter
        if "---" in skill_text:
            cases.append(EvalCase(
                task="检查 frontmatter 格式",
                rubric="必须包含 name, description, version 字段",
                source="auto_eval",
            ))

        # Check required sections
        required = ["能力", "步骤", "约束"]
        for section in required:
            if section in skill_text:
                cases.append(EvalCase(
                    task=f"检查 ## {section} 章节内容",
                    rubric=f"{section}章节应包含实质性内容，不能为空或占位符",
                    source="auto_eval",
                ))

        # Check for placeholders
        placeholder_patterns = ["TODO", "{{", "[填写", "[在这里"]
        for pat in placeholder_patterns:
            if pat.lower() in skill_text.lower():
                cases.append(EvalCase(
                    task=f"检查占位符 {pat} 是否已替换",
                    rubric="不应包含未替换的占位符",
                    source="auto_eval",
                    is_positive=False,
                ))

        return cases

    def _deduplicate(self, cases: list[EvalCase]) -> list[EvalCase]:
        """Remove duplicate cases by task hash."""
        seen: set[str] = set()
        result: list[EvalCase] = []

        for case in cases:
            h = hashlib.md5(case.task.encode()).hexdigest()
            if h not in seen:
                seen.add(h)
                result.append(case)

        return result

    def _split(
        self, cases: list[EvalCase], rubric: dict,
    ) -> EvalDataset:
        """Split into train/val/holdout (50/25/25)."""
        if len(cases) <= 3:
            # Too few cases — put everything in train
            return EvalDataset(train=cases, rubric=rubric)

        # Shuffle deterministically
        shuffled = cases[:]
        random.shuffle(shuffled)

        # Split ratios
        n_train = max(1, int(len(shuffled) * 0.50))
        n_val = max(1, int(len(shuffled) * 0.25))

        # Ensure holdout has at least 1 case
        if n_train + n_val >= len(shuffled):
            n_val = max(0, len(shuffled) - n_train - 1)

        train = shuffled[:n_train]
        val = shuffled[n_train:n_train + n_val]
        holdout = shuffled[n_train + n_val:]

        return EvalDataset(
            train=train, val=val, holdout=holdout, rubric=rubric,
        )

    def _generate_rubric(
        self, skill_name: str, skill_text: str,
    ) -> dict:
        """Generate skill-specific rubric weights.

        Analyzes the skill type and assigns appropriate dimension weights.
        """
        # Detect skill type from name/content
        name_lower = skill_name.lower()
        text_lower = skill_text.lower()

        if any(kw in name_lower for kw in ["review", "审查", "audit"]):
            return self.DEFAULT_RUBRICS["code_review"].copy()
        elif any(kw in name_lower for kw in ["debug", "调试", "troubleshoot"]):
            return self.DEFAULT_RUBRICS["debug"].copy()
        elif any(kw in name_lower for kw in ["setup", "install", "安装", "配置"]):
            return self.DEFAULT_RUBRICS["setup"].copy()

        return self.DEFAULT_RUBRICS["default"].copy()

    # ---- Helper methods ----

    @staticmethod
    def _extract_field(text: str, field_name: str) -> str:
        """Extract a field from frontmatter."""
        match = re.match(r"^---\n(.*?)\n---", text, re.DOTALL)
        if match:
            for line in match.group(1).split("\n"):
                if line.startswith(f"{field_name}:"):
                    return line.split(":", 1)[1].strip().strip('"').strip("'")
        return ""

    @staticmethod
    def _extract_steps(text: str) -> list[str]:
        """Extract numbered steps from execution section."""
        steps_match = re.search(
            r"##\s+.*步骤[\s\S]*?((?:\d+\.?[^\n]*\n?)+)", text,
        )
        if steps_match:
            return [
                line.strip()
                for line in steps_match.group(1).split("\n")
                if line.strip()
            ]
        return []

    @staticmethod
    def _extract_sections(text: str) -> list[str]:
        """Extract all section headings."""
        return re.findall(r"^#{2,4}\s+(.+)$", text, re.MULTILINE)
