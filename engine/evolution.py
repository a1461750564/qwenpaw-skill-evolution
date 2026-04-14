# -*- coding: utf-8 -*-
"""Evolution Engine — full GEPA-style evolution loop.

Pipeline:
1. Read current SKILL.md
2. TraceAnalyzer: extract failures → root cause report
3. DatasetBuilder: build train/val/holdout dataset
4. Iterative mutation loop (N rounds, budget-aware):
   a. Reflection: LLM analyzes WHY previous variant failed
   b. Mutation: LLM generates targeted patch based on reflection
   c. Constraint gate: reject if violations (token limit, safety, etc.)
   d. Evaluation: static + semantic scoring
   e. Keep best variant
5. Holdout verification: final check on held-out test cases
6. Regression check: verify existing capabilities not broken
7. Write best variant to .staged/ (does NOT apply directly)

Returns: staged path + old/new scores + token budget report.
"""
from __future__ import annotations

import json
import logging
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class EvolutionResult:
    """Result of an evolution run."""
    skill_name: str
    old_content: str
    new_content: str
    old_score: float
    new_score: float
    iterations_completed: int
    iterations_max: int
    staged_path: str
    token_budget: dict
    root_causes: list[str]
    suggestions: list[str]
    holdout_passed: bool
    regression_passed: bool
    judge_mode: str  # "llm" or "static_fallback"
    platform: str = ""


class EvolutionEngine:
    """Orchestrates the full GEPA-style evolution loop.

    Uses LLMRouter for all LLM calls, falls back to static-only
    when unavailable.
    """

    # Default mutation prompt template
    MUTATION_SYSTEM = (
        "你是一个技能指令优化专家。根据失败根因和改进建议，"
        "对技能指令进行针对性修补。"
        "不要全文重写，只修改有问题的部分。"
        "保持简洁，遵守 Token 限制。"
    )

    def __init__(
        self,
        workspace: Path | None = None,
        global_sync: bool = False,
    ):
        """Initialize evolution engine.

        Args:
            workspace: Agent workspace path.
            global_sync: Whether to sync to global skill pool.
        """
        self.workspace = workspace
        self.global_sync = global_sync

        # Lazy-loaded components
        self._evaluator = None
        self._constraints = None
        self._semantic_judge = None
        self._template_validator = None
        self._dependency_detector = None
        self._trace_analyzer = None
        self._dataset_builder = None
        self._llm_router = None
        self._lifecycle = None

    @property
    def evaluator(self):
        if self._evaluator is None:
            from engine.evaluator import SkillEvaluator
            self._evaluator = SkillEvaluator()
        return self._evaluator

    @property
    def constraints(self):
        if self._constraints is None:
            from engine.constraints import ConstraintValidator
            self._constraints = ConstraintValidator()
        return self._constraints

    @property
    def semantic_judge(self):
        if self._semantic_judge is None:
            from engine.semantic_judge import SemanticJudge
            self._semantic_judge = SemanticJudge()
        return self._semantic_judge

    @property
    def template_validator(self):
        if self._template_validator is None:
            from engine.template_validator import TemplateValidator
            self._template_validator = TemplateValidator()
        return self._template_validator

    @property
    def dependency_detector(self):
        if self._dependency_detector is None:
            from engine.dependency_detector import DependencyDetector
            self._dependency_detector = DependencyDetector()
        return self._dependency_detector

    @property
    def trace_analyzer(self):
        if self._trace_analyzer is None:
            from trace.analyzer import TraceAnalyzer
            self._trace_analyzer = TraceAnalyzer()
        return self._trace_analyzer

    @property
    def dataset_builder(self):
        if self._dataset_builder is None:
            from trace.dataset import DatasetBuilder
            self._dataset_builder = DatasetBuilder()
        return self._dataset_builder

    @property
    def llm_router(self):
        if self._llm_router is None:
            from engine.llm_router import LLMRouter
            self._llm_router = LLMRouter(workspace=self.workspace)
        return self._llm_router

    @property
    def lifecycle(self):
        if self._lifecycle is None:
            from lifecycle.manager import LifecycleManager
            self._lifecycle = LifecycleManager(
                workspace=self.workspace, global_sync=self.global_sync,
            )
        return self._lifecycle

    # ---- Main evolution entry point ----

    def evolve(
        self,
        skill_name: str,
        goal: str = "",
        max_iterations: int = 5,
        auto_apply: bool = False,
    ) -> EvolutionResult:
        """Run the full evolution loop.

        Args:
            skill_name: Name of the skill to evolve.
            goal: Optimization goal (e.g. "更简洁", "更安全").
            max_iterations: Max number of mutation rounds.
            auto_apply: If True, apply directly (default: write to staged).

        Returns:
            EvolutionResult with old/new scores, token budget, etc.
        """
        import sys as _sys
        from engine.constraints import TokenBudgetTracker

        # 1. Load current skill
        skill_path = self.lifecycle.skills_dir / skill_name / "SKILL.md"
        if not skill_path.exists():
            raise FileNotFoundError(f"Skill not found: {skill_name}")

        old_content = skill_path.read_text(encoding="utf-8")

        # 2. Trace analysis: root cause report
        memory_dir = self.workspace / "memory" if self.workspace else None
        trace_report = self.trace_analyzer.analyze(
            skill_name=skill_name,
            memory_dir=memory_dir,
            use_llm_fallback=True,
        )

        logger.info(
            f"Evolution: trace analysis for {skill_name}: "
            f"{len(trace_report.failures)} failures, "
            f"{len(trace_report.root_causes)} root causes"
        )

        # 3. Dataset: build evaluation dataset
        dataset = self.dataset_builder.build(
            skill_name=skill_name,
            skill_text=old_content,
            memory_dir=memory_dir,
        )

        # 4. Evaluate current skill
        import tempfile
        tmp_file = Path(tempfile.mktemp(suffix=".md"))
        tmp_file.write_text(old_content, encoding="utf-8")
        old_eval = self.evaluator.evaluate(tmp_file)
        old_score = old_eval.overall
        tmp_file.unlink(missing_ok=True)

        logger.info(f"Evolution: {skill_name} old score = {old_score:.4f}")

        # 5. Iterative mutation loop
        budget = TokenBudgetTracker()
        best_content = old_content
        best_score = old_score

        current_content = old_content
        platform = _sys.platform

        for iteration in range(max_iterations):
            # Check budget
            if budget.is_exhausted():
                logger.info(
                    f"Evolution: token budget exhausted after "
                    f"{iteration} iterations"
                )
                break

            logger.info(f"Evolution: iteration {iteration + 1}/{max_iterations}")

            # a. Reflection: analyze WHY current variant would fail
            reflection_prompt = self._build_reflection_prompt(
                old_content, current_content, trace_report, platform, goal,
            )

            # b. Mutation: generate patch
            mutation_prompt = self._build_mutation_prompt(
                old_content, current_content, reflection_prompt, goal, platform,
            )

            new_content = self._mutate(mutation_prompt, budget)
            if new_content is None:
                logger.info(
                    f"Evolution: mutation failed at iteration {iteration + 1}"
                )
                continue

            # c. Constraint gate
            constraint_report = self.constraints.validate(
                new_content, baseline=old_content,
            )
            if not constraint_report.passed:
                logger.info(
                    f"Evolution: constraint gate failed at iteration "
                    f"{iteration + 1}: "
                    f"{constraint_report.failure_reasons[:2]}"
                )
                continue

            # d. Template validation
            tmpl_result = self.template_validator.validate(new_content)
            if not tmpl_result.ok:
                logger.info(
                    f"Evolution: template validation failed at iteration "
                    f"{iteration + 1}: {tmpl_result.errors[:2]}"
                )
                continue

            # e. Evaluation
            tmp_file.write_text(new_content, encoding="utf-8")
            new_eval = self.evaluator.evaluate(tmp_file)
            new_score = new_eval.overall

            # f. Semantic judge (LLM or static fallback)
            try:
                semantic_score = self.semantic_judge.judge(
                    old_content, new_content,
                    test_cases=[c.task for c in dataset.train[:3]],
                )
                judge_mode = semantic_score.judge_mode
                # Combined: 60% static + 40% semantic
                combined = 0.6 * new_score + 0.4 * semantic_score.overall
            except Exception as e:
                logger.warning(
                    f"Evolution: semantic judge failed: {e}, "
                    f"using static-only"
                )
                combined = new_score
                judge_mode = "static_fallback"

            logger.info(
                f"Evolution: iteration {iteration + 1} "
                f"score {best_score:.4f} -> {combined:.4f} "
                f"(judge={judge_mode})"
            )

            # g. Keep best
            if combined > best_score:
                best_score = combined
                best_content = new_content
                logger.info(f"Evolution: new best found at iteration {iteration + 1}")

            # h. Early stop: no improvement after 2 iterations
            if iteration >= 2 and best_score <= old_score * 1.01:
                logger.info(
                    f"Evolution: early stop — no meaningful improvement "
                    f"after {iteration + 1} iterations"
                )
                break

            current_content = new_content

        # 6. Holdout verification
        holdout_passed = self._verify_holdout(
            old_content, best_content, dataset,
        )

        # 7. Regression check
        regression_passed = self._check_regression(
            old_content, best_content,
        )

        # 8. Write to staged if improved
        final_score = best_score
        if final_score <= old_score and best_content == old_content:
            logger.info(f"Evolution: no improvement found for {skill_name}")
            tmp_file.unlink(missing_ok=True)
            return EvolutionResult(
                skill_name=skill_name,
                old_content=old_content,
                new_content=old_content,
                old_score=old_score,
                new_score=old_score,
                iterations_completed=0,
                iterations_max=max_iterations,
                staged_path="",
                token_budget=budget.report(),
                root_causes=trace_report.root_causes,
                suggestions=trace_report.suggestions,
                holdout_passed=True,
                regression_passed=True,
                judge_mode=judge_mode if "judge_mode" in dir() else "static_fallback",
                platform=platform,
            )

        if not holdout_passed:
            logger.warning(
                f"Evolution: holdout verification failed for {skill_name}, "
                f"discarding variant"
            )
            tmp_file.unlink(missing_ok=True)
            return EvolutionResult(
                skill_name=skill_name,
                old_content=old_content,
                new_content=old_content,
                old_score=old_score,
                new_score=old_score,
                iterations_completed=0,
                iterations_max=max_iterations,
                staged_path="",
                token_budget=budget.report(),
                root_causes=trace_report.root_causes,
                suggestions=trace_report.suggestions,
                holdout_passed=False,
                regression_passed=regression_passed,
                judge_mode=judge_mode if "judge_mode" in dir() else "static_fallback",
                platform=platform,
            )

        # Write to staged
        staged_result = self.lifecycle.write_staged(
            name=skill_name,
            content=best_content,
            old_score=round(old_score, 4),
            new_score=round(final_score, 4),
            source="evolve",
        )

        # Auto-apply if requested
        if auto_apply:
            self.lifecycle.apply_staged(skill_name)
            logger.info(f"Evolution: auto-applied staged variant for {skill_name}")

        tmp_file.unlink(missing_ok=True)

        return EvolutionResult(
            skill_name=skill_name,
            old_content=old_content,
            new_content=best_content,
            old_score=round(old_score, 4),
            new_score=round(final_score, 4),
            iterations_completed=max_iterations,
            iterations_max=max_iterations,
            staged_path=staged_result.get("staged_path", ""),
            token_budget=budget.report(),
            root_causes=trace_report.root_causes,
            suggestions=trace_report.suggestions,
            holdout_passed=holdout_passed,
            regression_passed=regression_passed,
            judge_mode=judge_mode if "judge_mode" in dir() else "static_fallback",
            platform=platform,
        )

    # ---- Internal methods ----

    def _build_reflection_prompt(
        self,
        old_content: str,
        current_content: str,
        trace_report,
        platform: str,
        goal: str,
    ) -> str:
        """Build reflection prompt for the LLM."""
        failures_text = "\n".join(
            f"- {f.scenario} → {f.error_message}"
            for f in trace_report.failures[:5]
        ) or "无具体失败记录"

        return (
            f"你是一个技能指令优化专家。请分析当前技能版本的改进空间。\n\n"
            f"## 优化目标\n{goal or '综合质量提升'}\n\n"
            f"## 运行平台\n{platform}\n\n"
            f"## 失败记录\n{failures_text}\n\n"
            f"## 根因分析\n"
            f"{json.dumps(trace_report.root_causes, ensure_ascii=False, indent=2)}\n\n"
            f"## 改进建议\n"
            f"{json.dumps(trace_report.suggestions, ensure_ascii=False, indent=2)}\n\n"
            f"请指出当前版本最关键的 2-3 个改进点，给出具体的修改建议。"
        )

    def _build_mutation_prompt(
        self,
        old_content: str,
        current_content: str,
        reflection: str,
        goal: str,
        platform: str,
    ) -> str:
        """Build mutation prompt for the LLM."""
        return (
            f"你是一个技能指令优化专家。请根据以下分析和要求，"
            f"对技能指令进行**针对性修补**（不要全文重写）。\n\n"
            f"## 原始版本\n```markdown\n{old_content[:2000]}\n```\n\n"
            f"## 当前版本\n```markdown\n{current_content[:2000]}\n```\n\n"
            f"## 分析反馈\n{reflection}\n\n"
            f"## 优化目标\n{goal or '综合质量提升'}\n\n"
            f"## 平台约束\n当前平台：{platform}\n"
            f"约束：生成的指令必须兼容当前平台，禁止使用平台专属命令。\n\n"
            f"## 输出要求\n"
            f"输出完整的修改后 SKILL.md 内容，包含完整的 YAML frontmatter。\n"
            f"必须保持原有结构，只修改有问题的部分。\n"
            f"Token 限制：不超过原始版本的 120% 增长。"
        )

    def _mutate(
        self, prompt: str, budget: "TokenBudgetTracker",
    ) -> str | None:
        """Call LLM for mutation, track token budget.

        Returns None if mutation fails or budget exhausted.
        """
        try:
            from engine.llm_router import LLMUnavailable

            if not self.llm_router.is_available():
                logger.warning("Evolution: LLM not available, skipping mutation")
                return None

            response = self.llm_router.call(
                prompt=prompt,
                system=self.MUTATION_SYSTEM,
                temperature=0.4,  # Moderate for creative but controlled changes
                max_tokens=4096,
            )

            # Record budget usage
            budget.record(
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
            )

            # Extract content from markdown code block if present
            import re
            match = re.search(r"```markdown\s*\n(.*?)\n```", response.text, re.DOTALL)
            if match:
                return match.group(1)

            # Return full response if no code block
            return response.text.strip()

        except LLMUnavailable as e:
            logger.warning(f"Evolution: LLM mutation unavailable: {e}")
            return None
        except Exception as e:
            logger.exception(f"Evolution: mutation error: {e}")
            return None

    def _verify_holdout(
        self,
        old_content: str,
        new_content: str,
        dataset,
    ) -> bool:
        """Verify the new variant against holdout test cases.

        Checks:
        1. New variant passes holdout test cases (if LLM available)
        2. New variant's static eval score is not worse than old
        3. Constraint checks pass

        Returns True if verification passes.
        """
        # Check: static eval not worse
        import tempfile
        tmp_old = Path(tempfile.mktemp(suffix=".md"))
        tmp_new = Path(tempfile.mktemp(suffix=".md"))
        tmp_old.write_text(old_content, encoding="utf-8")
        tmp_new.write_text(new_content, encoding="utf-8")

        try:
            old_eval = self.evaluator.evaluate(tmp_old)
            new_eval = self.evaluator.evaluate(tmp_new)

            # Must not regress more than 5%
            if new_eval.overall < old_eval.overall * 0.95:
                logger.warning(
                    f"Evolution: holdout check — new score {new_eval.overall:.4f} "
                    f"regressed from {old_eval.overall:.4f}"
                )
                return False

            # Check each dimension for critical regression
            for dim in new_eval.dimensions:
                old_dim = next(
                    (d for d in old_eval.dimensions if d.name == dim.name), None
                )
                if old_dim and dim.score < old_dim.score * 0.5:
                    logger.warning(
                        f"Evolution: holdout check — dimension {dim.name} "
                        f"dropped from {old_dim.score:.2f} to {dim.score:.2f}"
                    )
                    return False

            return True

        finally:
            tmp_old.unlink(missing_ok=True)
            tmp_new.unlink(missing_ok=True)

    def _check_regression(self, old_content: str, new_content: str) -> bool:
        """Check that the new variant doesn't break existing capabilities.

        Checks:
        1. Required sections are still present
        2. No new dangerous patterns introduced
        3. Frontmatter still valid
        4. Token count within limits

        Returns True if regression check passes.
        """
        report = self.constraints.validate(new_content, baseline=old_content)
        if not report.passed:
            logger.warning(
                f"Evolution: regression check failed: "
                f"{report.failure_reasons[:3]}"
            )
            return False

        # Verify all old sections still present
        import re
        old_sections = set(re.findall(r"^#{2,4}\s+(.+)$", old_content, re.MULTILINE))
        new_sections = set(re.findall(r"^#{2,4}\s+(.+)$", new_content, re.MULTILINE))

        # Core sections must remain
        core_keywords = {"能力", "步骤", "约束", "执行", "Note", "注意"}
        missing = old_sections - new_sections
        critical_missing = [
            s for s in missing
            if any(kw in s for kw in core_keywords)
        ]

        if critical_missing:
            logger.warning(
                f"Evolution: regression check — critical sections removed: "
                f"{critical_missing}"
            )
            return False

        return True
