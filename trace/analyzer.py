# -*- coding: utf-8 -*-
"""TraceAnalyzer — failure logs → root cause report.

Reads recent failure records from:
- memory/*.md (踩坑记录, 经验反思 sections)
- Structured trace logs (sessions/*.jsonl)

Outputs: Root cause report with failure scenario, root cause analysis,
and improvement suggestions. Injects sys.platform for platform awareness.

GEPA-aligned: This is the REFLECTION phase — understand WHY failure
before generating patches.
"""
from __future__ import annotations

import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class FailureTrace:
    """A single failure extracted from logs."""
    scenario: str = ""        # What was the user trying to do?
    wrong_action: str = ""    # What did the agent do wrong?
    error_message: str = ""   # System error / user correction
    skill_used: str = ""      # Which skill was used
    timestamp: str = ""       # When did this happen


@dataclass
class RootCauseReport:
    """Root cause analysis for a skill."""
    skill_name: str
    failures: list[FailureTrace] = field(default_factory=list)
    root_causes: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    platform: str = ""
    summary: str = ""

    @property
    def has_failures(self) -> bool:
        return len(self.failures) > 0


class TraceAnalyzer:
    """Analyze failure traces and generate root cause reports.

    GEPA Reflection Mode:
    1. Extract failure traces from memory/logs
    2. Analyze WHY the failure happened
    3. Generate targeted improvement suggestions
    4. Inject platform awareness (sys.platform)
    """

    # Patterns for extracting failure info from memory files
    FAILURE_SECTION_PATTERNS = [
        (r"##\s*.*踩坑.*?\n(.*?)(?=##|$)", "踩坑记录"),
        (r"##\s*.*失败.*?\n(.*?)(?=##|$)", "失败记录"),
        (r"##\s*.*错误.*?\n(.*?)(?=##|$)", "错误记录"),
        (r"##\s*.*(?:Error|Failed|Failure).*?\n(.*?)(?=##|$)", "Error log"),
        (r"##\s*.*经验反思.*?\n(.*?)(?=##|$)", "经验反思"),
        (r"##\s*.*教训.*?\n(.*?)(?=##|$)", "教训"),
    ]

    # Patterns for extracting structured info from sections
    INTENT_PATTERN = re.compile(r"(意图|目标|想|需要|尝试)[:\uff1a]?\s*(.+)$", re.MULTILINE)
    ERROR_PATTERN = re.compile(r"(报错|错误|失败|Error|Exception|Failed)[:\uff1a]?\s*(.+)$", re.MULTILINE)
    ACTION_PATTERN = re.compile(r"(执行|操作|动作|行动|做了)[:\uff1a]?\s*(.+)$", re.MULTILINE)
    CORRECTION_PATTERN = re.compile(r"(纠正|改正|修正|修复|改为|应该)[:\uff1a]?\s*(.+)$", re.MULTILINE)
    LESSON_PATTERN = re.compile(r"(教训|经验|反思|改进|建议|总结|learned)[:\uff1a]?\s*(.+)$", re.MULTILINE)

    def analyze(
        self,
        skill_name: str,
        memory_dir: Path | None = None,
        max_traces: int = 5,
        use_llm_fallback: bool = True,
    ) -> RootCauseReport:
        """Analyze failures for a specific skill.

        Args:
            skill_name: Name of the skill to analyze.
            memory_dir: Path to memory/*.md directory.
            max_traces: Maximum number of recent failures to analyze.
            use_llm_fallback: If True, use LLM extraction when regex fails.

        Returns:
            RootCauseReport with analysis and suggestions.
        """
        report = RootCauseReport(
            skill_name=skill_name,
            platform=sys.platform,
        )

        # 1. Scan memory files for failure traces
        if memory_dir and memory_dir.is_dir():
            failures = self._scan_memory(memory_dir, skill_name)

            # P1 fix: LLM fallback when regex returns empty
            if not failures and use_llm_fallback:
                failures = self._llm_extract_failures(
                    memory_dir, skill_name,
                )

            report.failures = failures[:max_traces]

        # 2. If no failures found, report is empty but valid
        if not report.failures:
            report.summary = f"未找到 {skill_name} 的失败记录"
            logger.info(f"TraceAnalyzer: no failures found for {skill_name}")
            return report

        # 3. Generate root cause analysis
        report.root_causes = self._analyze_root_causes(report.failures)
        report.suggestions = self._generate_suggestions(report.failures, report.root_causes)
        report.summary = self._build_summary(report)

        logger.info(
            f"TraceAnalyzer: analyzed {len(report.failures)} failures for "
            f"{skill_name}, found {len(report.root_causes)} root causes"
        )
        return report

    def generate_reflection_prompt(self, report: RootCauseReport) -> str:
        """Generate a reflection prompt for the LLM to analyze failures.

        This is the GEPA-style reflection prompt:
        "Why did execution fail? What is the root cause? How to fix it?"

        Args:
            report: RootCauseReport from analyze().

        Returns:
            Prompt text for LLM reflection.
        """
        failures_text = "\n\n".join(
            f"### 失败场景 {i+1}\n"
            f"意图：{f.scenario}\n"
            f"执行动作：{f.wrong_action}\n"
            f"错误信息：{f.error_message}\n"
            f"涉及技能：{f.skill_used}"
            for i, f in enumerate(report.failures)
        )

        return f"""你是一个技能指令优化专家。请分析以下失败场景，找出根因并给出针对性的修改建议。

## 失败现场

{failures_text}

## 运行平台

当前平台：{report.platform}

## 分析要求

请按以下格式输出 JSON：
{{
  "root_causes": [
    "根因1：具体描述哪里错了",
    "根因2：..."
  ],
  "suggestions": [
    "建议1：针对性改进，不是全文重写",
    "建议2：..."
  ],
  "summary": "一句话总结核心问题"
}}

注意：
1. 不要泛泛而谈，要针对具体失败场景
2. 改进建议应该是指令层面的修补，不是全文重写
3. 考虑平台兼容性（当前平台：{report.platform}）
"""

    # ---- Internal methods ----

    def _scan_memory(
        self, memory_dir: Path, skill_name: str,
    ) -> list[FailureTrace]:
        """Scan memory/*.md for failure traces related to skill."""
        failures: list[FailureTrace] = []

        # Sort by modification time, newest first
        mem_files = sorted(memory_dir.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)

        for mf in mem_files:
            try:
                text = mf.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            # Check if skill is mentioned
            if skill_name.lower() not in text.lower():
                continue

            # Extract failure sections
            for pattern, label in self.FAILURE_SECTION_PATTERNS:
                for section_match in re.finditer(pattern, text, re.DOTALL):
                    section_text = section_match.group(1)

                    failure = FailureTrace(
                        skill_used=skill_name,
                        timestamp=mf.name[:10],  # Extract date from filename
                    )

                    # Extract structured info
                    intent_match = self.INTENT_PATTERN.search(section_text)
                    if intent_match:
                        failure.scenario = intent_match.group(2).strip()[:200]

                    error_match = self.ERROR_PATTERN.search(section_text)
                    if error_match:
                        failure.error_message = error_match.group(2).strip()[:300]

                    action_match = self.ACTION_PATTERN.search(section_text)
                    if action_match:
                        failure.wrong_action = action_match.group(2).strip()[:200]

                    # If no structured info found, use section text
                    if not failure.scenario and not failure.error_message:
                        # Take first 300 chars as context
                        failure.scenario = section_text.strip()[:300]

                    if failure.scenario or failure.error_message:
                        failures.append(failure)

            # Stop if we have enough traces
            if len(failures) >= 20:
                break

        return failures

    def _llm_extract_failures(
        self, memory_dir: Path, skill_name: str,
    ) -> list[FailureTrace]:
        """P1 fix: LLM fallback when regex extraction returns empty.

        Sends the raw file content to LLM and asks it to extract structured
        failure info (intent, error, action, lesson).

        Args:
            memory_dir: Path to memory/*.md directory.
            skill_name: Name of the skill.

        Returns:
            List of FailureTrace objects extracted by LLM.
        """
        import json as _json

        # Collect relevant file content
        snippets: list[str] = []
        mem_files = sorted(memory_dir.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)[:5]

        for mf in mem_files:
            try:
                text = mf.read_text(encoding="utf-8")
                if skill_name.lower() not in text.lower():
                    continue
                # Take the full file (truncated to avoid token overflow)
                snippets.append(f"=== {mf.name} ===\n{text[:2000]}")
            except (OSError, UnicodeDecodeError):
                continue

        if not snippets:
            return []

        snippets_text = "\n\n".join(snippets)
        prompt = f"""你是一个结构化信息提取专家。请从以下日志片段中提取与该技能相关的失败记录。

目标技能：{skill_name}

## 日志片段

{snippets_text}

## 提取要求

请提取所有与该技能相关的失败记录，输出 JSON 数组：
[
  {{
    "scenario": "用户想做什么（意图/目标）",
    "error_message": "报了什么错",
    "wrong_action": "Agent 做了什么错误操作",
    "lesson": "总结/教训/经验"
  }}
]

如果没有相关记录，输出空数组 []。
只输出 JSON，不要其他内容。
"""
        try:
            raw = self._call_llm_for_extraction(prompt)
            if raw is None:
                logger.warning("TraceAnalyzer: LLM extraction returned empty")
                return []

            # Parse response
            parsed = self._parse_llm_extraction(raw)
            failures: list[FailureTrace] = []
            for item in parsed:
                failure = FailureTrace(
                    skill_used=skill_name,
                    scenario=item.get("scenario", "")[:200],
                    error_message=item.get("error_message", "")[:300],
                    wrong_action=item.get("wrong_action", "")[:200],
                    timestamp="llm_extracted",
                )
                if failure.scenario or failure.error_message:
                    failures.append(failure)

            logger.info(
                f"TraceAnalyzer: LLM extraction found {len(failures)} failures "
                f"(regex found 0) for {skill_name}"
            )
            return failures

        except Exception as e:
            logger.warning(f"TraceAnalyzer: LLM extraction failed: {e}")
            return []

    def _call_llm_for_extraction(self, prompt: str) -> str | None:
        """Call LLM for trace extraction (Phase 4 wired)."""
        try:
            from engine.llm_router import LLMRouter, LLMUnavailable

            router = LLMRouter(workspace=self._resolve_workspace())
            if not router.is_available():
                return None

            response = router.call(
                prompt=prompt,
                system="你是一个结构化信息提取专家。只输出 JSON，不要其他内容。",
                temperature=0.1,
                max_tokens=4096,
            )
            return response.text

        except ImportError:
            logger.warning("LLM router not available — openai package missing")
            return None
        except Exception as e:
            logger.warning(f"TraceAnalyzer: _call_llm_for_extraction failed: {e}")
            return None

    def _parse_llm_extraction(self, raw_text: str) -> list[dict]:
        """Parse LLM response for structured failure extraction.

        3-tier JSON parsing (same as SemanticJudge).
        """
        import json as _json

        # Tier 1: direct parse
        try:
            data = _json.loads(raw_text)
            if isinstance(data, list):
                return data
        except _json.JSONDecodeError:
            pass

        # Tier 2: markdown code block
        match = re.search(r"```(?:json)?\s*\n(.*?)\n```", raw_text, re.DOTALL)
        if match:
            try:
                data = _json.loads(match.group(1))
                if isinstance(data, list):
                    return data
            except _json.JSONDecodeError:
                pass

        # Tier 3: curly braces
        start = raw_text.find("[")
        end = raw_text.rfind("]") + 1
        if start >= 0 and end > start:
            try:
                data = _json.loads(raw_text[start:end])
                if isinstance(data, list):
                    return data
            except _json.JSONDecodeError:
                pass

        return []

    def _analyze_root_causes(
        self, failures: list[FailureTrace],
    ) -> list[str]:
        """Analyze root causes from failure traces."""
        root_causes: list[str] = []
        seen: set[str] = set()

        for f in failures:
            # Categorize failure type
            error_lower = f.error_message.lower()

            if any(kw in error_lower for kw in ["not found", "不存在", "no such", "command not found"]):
                cause = "命令或工具不存在 — 技能未检查前置依赖"
            elif any(kw in error_lower for kw in ["permission", "权限", "denied", "拒绝"]):
                cause = "权限不足 — 技能未说明所需权限"
            elif any(kw in error_lower for kw in ["timeout", "超时", "timed out"]):
                cause = "超时 — 技能未处理长时间运行场景"
            elif any(kw in error_lower for kw in ["syntax", "语法", "parse", "解析"]):
                cause = "语法/格式错误 — 技能指令不清晰"
            elif any(kw in error_lower for kw in ["platform", "平台", "osascript", "pbcopy", "apt-get"]):
                cause = f"平台兼容性 — 在 {self._current_platform} 上使用了不兼容命令"
            elif any(kw in error_lower for kw in ["依赖", "dependency", "import", "module", "install"]):
                cause = "依赖缺失 — 技能未声明或安装依赖"
            elif any(kw in error_lower for kw in ["空", "empty", "无结果", "no result"]):
                cause = "边界情况 — 技能未处理空结果场景"
            else:
                # Generic: use error message as cause
                cause = f"执行失败：{f.error_message[:100]}"

            if cause not in seen:
                seen.add(cause)
                root_causes.append(cause)

        return root_causes[:5]

    def _generate_suggestions(
        self,
        failures: list[FailureTrace],
        root_causes: list[str],
    ) -> list[str]:
        """Generate targeted improvement suggestions."""
        suggestions: list[str] = []
        seen: set[str] = set()

        for cause in root_causes:
            if "不存在" in cause or "依赖" in cause:
                suggestion = "在 ## 约束 中增加依赖声明，列出所需工具/环境"
            elif "权限" in cause:
                suggestion = "在 ## 约束 中说明所需权限级别"
            elif "超时" in cause:
                suggestion = "添加超时处理说明和 fallback 方案"
            elif "语法" in cause or "不清晰" in cause:
                suggestion = "简化执行步骤描述，使用编号列表，每步一个动作"
            elif "平台兼容" in cause:
                suggestion = f"声明支持的平台，避免在指令中使用平台专属命令"
            elif "边界" in cause or "空结果" in cause:
                suggestion = "添加边界情况处理：空输入、无匹配结果、异常数据格式"
            else:
                suggestion = f"针对失败场景添加特判说明"

            if suggestion not in seen:
                seen.add(suggestion)
                suggestions.append(suggestion)

        return suggestions

    @property
    def _current_platform(self) -> str:
        return sys.platform

    def _resolve_workspace(self) -> Path | None:
        """Resolve workspace path for LLMRouter."""
        try:
            from lib.env_adapter import EnvAdapter
            return EnvAdapter.resolve_workspace()
        except Exception:
            return None

    def _build_summary(self, report: RootCauseReport) -> str:
        """Build a human-readable summary of the analysis."""
        if not report.failures:
            return "无失败记录"

        return (
            f"发现 {len(report.failures)} 次失败，"
            f"{len(report.root_causes)} 个根因，"
            f"生成 {len(report.suggestions)} 条改进建议"
        )
