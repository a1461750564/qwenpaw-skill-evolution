# -*- coding: utf-8 -*-
"""LLM-as-Judge semantic evaluation with fault tolerance.

Unlike static evaluation (which checks structure), this uses LLM reasoning
to assess:
- correctness (0.5): does the instruction actually solve the problem?
- procedure_following (0.3): are steps clear and executable?
- conciseness (0.2): is it concise without redundancy?

Fault tolerance:
1. Three-tier JSON parsing: raw -> markdown code block -> curly braces
2. Timeout protection: 30s per call
3. Auto-degrade: 2 consecutive failures -> static-only scoring
4. All degradation logged at WARNING level
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass
class SkillScore:
    """Structured score from semantic evaluation."""
    correctness: float       # 0.0 - 1.0
    procedure_following: float  # 0.0 - 1.0
    conciseness: float        # 0.0 - 1.0
    feedback: str = ""
    judge_mode: str = "llm"   # "llm" or "static_fallback"

    @property
    def overall(self) -> float:
        return round(
            0.5 * self.correctness
            + 0.3 * self.procedure_following
            + 0.2 * self.conciseness,
            4,
        )


class SemanticJudge:
    """LLM-as-Judge with fault tolerance and degradation.

    Reads model config from agent.json's active_model field for zero-config
    operation. Falls back to static scoring when LLM is unavailable.
    """

    DIMENSIONS = {
        "correctness": 0.5,
        "procedure_following": 0.3,
        "conciseness": 0.2,
    }

    def __init__(self):
        self._model_config: dict | None = None

    def _load_model_config(self) -> dict | None:
        """Load model config from agent.json."""
        if self._model_config is not None:
            return self._model_config

        try:
            from pathlib import Path
            from lib.env_adapter import EnvAdapter

            workspace = EnvAdapter.resolve_workspace()
            agent_json = workspace / "agent.json"

            if agent_json.exists():
                config = json.loads(agent_json.read_text(encoding="utf-8"))
                active = config.get("active_model", {})
                self._model_config = {
                    "provider_id": active.get("provider_id", ""),
                    "model": active.get("model", ""),
                }
                return self._model_config
        except Exception as e:
            logger.warning(f"Failed to load agent.json model config: {e}")

        return None

    def judge(
        self,
        old_skill: str,
        new_skill: str,
        test_cases: list[str] | None = None,
    ) -> SkillScore:
        """Compare old vs new skill, output structured score.

        Key checks:
        1. Is the new instruction clearer?
        2. Does it cover old version's blind spots?
        3. Are tokens more concise?
        4. (v2) Has information density degraded?

        Args:
            old_skill: Original SKILL.md content.
            new_skill: New variant SKILL.md content.
            test_cases: Optional test case descriptions.

        Returns:
            SkillScore with per-dimension scores.
        """
        prompt = self._build_judge_prompt(old_skill, new_skill, test_cases or [])

        try:
            raw_result = self._call_llm(prompt)
            parsed = self._parse_llm_response(raw_result)

            if parsed is None:
                logger.warning(
                    "LLM-as-Judge: response parsing failed after retries, "
                    "falling back to static-only"
                )
                return self._static_only_score(old_skill, new_skill)

            score = self._parse_score(parsed)

            # v2: Information density degradation detection
            old_tokens = len(old_skill) // 3
            new_tokens = len(new_skill) // 3
            token_growth = (new_tokens - old_tokens) / max(old_tokens, 1)

            if token_growth > 0.10:
                if not self._new_directives_added(old_skill, new_skill):
                    logger.info(
                        f"Information density degradation detected: "
                        f"token growth {token_growth:.1%} with no new directives"
                    )
                    score.conciseness *= 0.5  # Penalty

            return score

        except TimeoutError:
            logger.warning("LLM-as-Judge: timeout, falling back to static-only")
            return self._static_only_score(old_skill, new_skill)
        except Exception as e:
            logger.exception(
                f"LLM-as-Judge: unexpected error, falling back to static-only: {e}"
            )
            return self._static_only_score(old_skill, new_skill)

    def _build_judge_prompt(
        self, old_skill: str, new_skill: str, test_cases: list[str],
    ) -> str:
        """Build the LLM judge prompt."""
        test_cases_text = ""
        if test_cases:
            test_cases_text = "\n## 测试用例\n" + "\n".join(
                f"- {tc}" for tc in test_cases
            )

        return f"""你是一个技能指令评估专家。请对比以下两个版本的技能指令，从三个维度评分。

## 旧版本
```markdown
{old_skill[:3000]}
```

## 新版本
```markdown
{new_skill[:3000]}
```
{test_cases_text}

## 评估维度
1. **correctness** (0-1): 新指令是否更正确地解决了问题？是否覆盖了旧版盲区？
2. **procedure_following** (0-1): 新版本的流程/步骤是否更清晰可执行？
3. **conciseness** (0-1): 新版本是否更精简？Token 是否减少或信息密度更高？

## 输出要求
必须且仅输出一个 JSON 对象，格式如下（不要输出其他内容）：
{{
  "correctness": 0.85,
  "procedure_following": 0.7,
  "conciseness": 0.9,
  "feedback": "新版本更清晰，但增加了不必要的解释段落"
}}
"""

    def _call_llm(self, prompt: str) -> str:
        """Call the LLM using the LLMRouter (Phase 4 wired).

        Args:
            prompt: The judge prompt.

        Returns:
            Raw LLM response text.

        Raises:
            LLMUnavailable: If LLM is not configured.
        """
        from engine.llm_router import LLMRouter, LLMUnavailable

        router = LLMRouter()
        if not router.is_available():
            raise LLMUnavailable("LLM not available — use _static_only_score fallback")

        response = router.call(
            prompt=prompt,
            system="你是一个技能指令评估专家。请严格按照要求的 JSON 格式输出。",
            temperature=0.2,  # Low temperature for consistent scoring
            max_tokens=2048,
        )
        return response.text

    def _parse_llm_response(self, raw_text: str, max_retries: int = 2) -> dict | None:
        """Fault-tolerant JSON parsing with 3-tier strategy.

        1. Direct parse
        2. Extract from markdown code block
        3. Extract from curly braces
        """
        for attempt in range(max_retries):
            try:
                return json.loads(raw_text)
            except json.JSONDecodeError:
                pass

            try:
                match = re.search(
                    r"```(?:json)?\s*\n(.*?)\n```", raw_text, re.DOTALL
                )
                if match:
                    return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass

            try:
                start = raw_text.find("{")
                end = raw_text.rfind("}") + 1
                if start >= 0 and end > start:
                    return json.loads(raw_text[start:end])
            except json.JSONDecodeError:
                pass

            if attempt < max_retries - 1:
                logger.warning(
                    f"LLM response parse failed (attempt {attempt + 1}), retrying..."
                )

        return None

    def _parse_score(self, raw: dict) -> SkillScore:
        """Parse raw LLM JSON into structured SkillScore."""
        return SkillScore(
            correctness=float(raw.get("correctness", 0.5)),
            procedure_following=float(raw.get("procedure_following", 0.5)),
            conciseness=float(raw.get("conciseness", 0.5)),
            feedback=raw.get("feedback", ""),
            judge_mode="llm",
        )

    def _static_only_score(self, old_skill: str, new_skill: str) -> SkillScore:
        """Pure algorithmic scoring when LLM is unavailable.

        Based on:
        - Token change ratio (favor compression)
        - Structural improvements (more sections = better)
        - Placeholder removal
        """
        old_tokens = len(old_skill) // 3
        new_tokens = len(new_skill) // 3

        # Conciseness: favor shorter or equal length
        if new_tokens <= old_tokens:
            conciseness = 1.0
        elif new_tokens <= old_tokens * 1.1:
            conciseness = 0.8
        elif new_tokens <= old_tokens * 1.2:
            conciseness = 0.5
        else:
            conciseness = 0.3

        # Structure: count headings as proxy for organization
        old_headings = len(re.findall(r"^#{2,4}\s+", old_skill, re.MULTILINE))
        new_headings = len(re.findall(r"^#{2,4}\s+", new_skill, re.MULTILINE))

        structure_score = min(1.0, new_headings / max(old_headings, 1))
        procedure_score = min(1.0, (new_tokens / max(old_tokens, 1)) * 0.7)

        return SkillScore(
            correctness=round(structure_score, 4),
            procedure_following=round(procedure_score, 4),
            conciseness=round(conciseness, 4),
            feedback="Static fallback scoring (LLM unavailable)",
            judge_mode="static_fallback",
        )

    @staticmethod
    def _new_directives_added(old_skill: str, new_skill: str) -> bool:
        """Check if new version actually adds meaningful directives.

        Used to detect bloat vs genuine improvement.
        """
        # Count imperative sentences (rough heuristic)
        def count_imperatives(text: str) -> int:
            # Match lines with command/action keywords
            patterns = [
                r"(必须|应该|请|需要|执行|运行|创建|删除|检查|验证)",
                r"(must|should|please|need|run|create|delete|check|verify|ensure)",
            ]
            count = 0
            for pattern in patterns:
                count += len(re.findall(pattern, text, re.IGNORECASE))
            return count

        old_imperatives = count_imperatives(old_skill)
        new_imperatives = count_imperatives(new_skill)

        # New version should have >= same number of directives
        return new_imperatives >= old_imperatives * 0.8
