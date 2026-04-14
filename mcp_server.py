# -*- coding: utf-8 -*-
"""SkillEval MCP Server — FastMCP stdio mode (Path B, optional).

Run as:
    python3 -m mcp_server

Or inject into agent.json:
{
  "mcp": {
    "clients": {
      "skill_eval": {
        "name": "skill_eval_mcp",
        "enabled": true,
        "transport": "stdio",
        "command": "python3",
        "args": ["path/to/mcp_server.py"],
      }
    }
  }
}

Tools:
- list_skills: 列出所有技能（仅元数据）
- view_skill: 查看技能全文
- create_skill: 创建新技能
- update_skill: 更新技能（写入暂存区）
- evolve_skill: 进化技能（GEPA 反射式优化）
- get_report: 获取技能评估报告
- list_staged: 列出暂存区
- apply_staged: 应用暂存区变体
- reject_staged: 拒绝暂存区变体
"""
from __future__ import annotations

import hashlib
import json
import logging
import sys
import time
from pathlib import Path

from fastmcp import FastMCP

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

_plugin_dir = Path(__file__).resolve().parent
if str(_plugin_dir) not in sys.path:
    sys.path.insert(0, str(_plugin_dir))

# ---- Lazy imports (resolved at runtime) ----

_engine = None
_lifecycle = None


def _get_engine():
    global _engine
    if _engine is None:
        from engine import evaluator, constraints, semantic_judge, template_validator, dependency_detector
        _engine = type("Engine", (), {
            "evaluator": evaluator.SkillEvaluator(),
            "constraints": constraints.ConstraintValidator(),
            "semantic_judge": semantic_judge.SemanticJudge(),
            "template_validator": template_validator.TemplateValidator(),
            "dependency_detector": dependency_detector.DependencyDetector(),
        })()
    return _engine


def _get_lifecycle(workspace=None, global_sync=False):
    global _lifecycle
    if _lifecycle is None or workspace is not None:
        from lifecycle.manager import LifecycleManager
        _lifecycle = LifecycleManager(workspace=workspace, global_sync=global_sync)
    return _lifecycle


def _resolve_workspace() -> Path:
    """Dynamically resolve workspace path."""
    from lib.env_adapter import EnvAdapter
    return EnvAdapter.resolve_workspace()


# ---- MCP Server ----

mcp = FastMCP(
    name="skill_eval_mcp",
    instructions="QwenPaw 技能评估与进化引擎 — MCP 工具集",
    version="2.1.0",
)


@mcp.tool()
def list_skills() -> str:
    """列出所有技能（仅元数据：name, version, score, trust_tier）。渐进式披露，省 Token。"""
    lc = _get_lifecycle(workspace=_resolve_workspace())
    manifest_path = lc.workspace / "skill.json"

    skills = []
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for name, info in manifest.get("skills", {}).items():
                meta = info.get("metadata", {})
                skills.append({
                    "name": name,
                    "version": meta.get("version_text", ""),
                    "sha256": meta.get("signature", ""),
                    "trust_tier": meta.get("trust_tier", "untested"),
                    "score": meta.get("score", 0.0),
                    "enabled": info.get("enabled", True),
                    "source": info.get("source", "customized"),
                    "updated_at": meta.get("updated_at", ""),
                })
        except (json.JSONDecodeError, OSError):
            pass

    return json.dumps({"skills": skills, "total": len(skills)}, indent=2, ensure_ascii=False)


@mcp.tool()
def view_skill(name: str) -> str:
    """按需加载技能全文（渐进式披露第二层）。

    Args:
        name: 技能名称
    """
    lc = _get_lifecycle(workspace=_resolve_workspace())
    skill_path = lc.skills_dir / name / "SKILL.md"

    if not skill_path.exists():
        return json.dumps({"error": f"Skill not found: {name}"}, indent=2, ensure_ascii=False)

    content = skill_path.read_text(encoding="utf-8")
    estimated_tokens = len(content) // 3

    return json.dumps({
        "name": name,
        "content": content,
        "estimated_tokens": estimated_tokens,
        "sha256": hashlib.sha256(content.encode()).hexdigest(),
    }, indent=2, ensure_ascii=False)


@mcp.tool()
def create_skill(name: str, content: str, description: str = "", source: str = "manual") -> str:
    """创建技能 + 自动评估 + 约束检查 + 清单同步 + 热重载。

    Args:
        name: 技能名称
        content: SKILL.md 内容
        description: 技能描述
        source: 来源 (manual/builtin/from_context)
    """
    engine = _get_engine()
    lc = _get_lifecycle(workspace=_resolve_workspace())

    # Template validation
    tmpl_result = engine.template_validator.validate(content)
    if not tmpl_result.ok:
        return json.dumps({
            "status": "rejected",
            "reason": "template_validation_failed",
            "errors": tmpl_result.errors,
        }, indent=2, ensure_ascii=False)

    # Constraint check
    report = engine.constraints.validate(content)
    if not report.passed:
        return json.dumps({
            "status": "rejected",
            "reason": "constraint_check_failed",
            "failures": [{"name": r.name, "reason": r.reason} for r in report.failures],
        }, indent=2, ensure_ascii=False)

    # Create via lifecycle
    result = lc.create_skill(name=name, content=content, description=description, source=source)

    return json.dumps({
        "status": "created",
        "skill": name,
        "metadata": result.get("metadata", {}),
    }, indent=2, ensure_ascii=False)


@mcp.tool()
def update_skill(name: str, content: str) -> str:
    """更新技能 → 写入 .staged/ 暂存区 → 等用户确认。

    Args:
        name: 技能名称
        content: 新的 SKILL.md 内容
    """
    engine = _get_engine()
    lc = _get_lifecycle(workspace=_resolve_workspace())

    # Template validation
    tmpl_result = engine.template_validator.validate(content)
    if not tmpl_result.ok:
        return json.dumps({
            "status": "rejected",
            "reason": "template_validation_failed",
            "errors": tmpl_result.errors,
        }, indent=2, ensure_ascii=False)

    # Constraint check
    old_path = lc.skills_dir / name / "SKILL.md"
    old_content = ""
    if old_path.exists():
        old_content = old_path.read_text(encoding="utf-8")
        report = engine.constraints.validate(content, baseline=old_content)
    else:
        report = engine.constraints.validate(content)

    if not report.passed:
        return json.dumps({
            "status": "rejected",
            "reason": "constraint_check_failed",
            "failures": [{"name": r.name, "reason": r.reason} for r in report.failures],
        }, indent=2, ensure_ascii=False)

    # Write to staged
    staged_path = lc.staged_dir / name / "SKILL.md"
    staged_path.parent.mkdir(parents=True, exist_ok=True)
    staged_path.write_text(content, encoding="utf-8")

    # Write meta
    meta_path = lc.staged_dir / name / "meta.json"
    meta_path.write_text(
        json.dumps({
            "name": name,
            "old_score": 0.0,
            "new_score": 0.0,
            "source": "manual_update",
            "staged_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "sha256": hashlib.sha256(content.encode()).hexdigest(),
        }, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return json.dumps({
        "status": "staged",
        "skill": name,
        "staged_path": str(staged_path),
    }, indent=2, ensure_ascii=False)


@mcp.tool()
def evolve_skill(name: str, goal: str = "", iterations: int = 5, auto_apply: bool = False) -> str:
    """进化技能：Trace 根因 → 迭代优化 → Holdout 验证 → 写入暂存区。

    Args:
        name: 技能名称
        goal: 优化目标（更简洁/更完整/更安全/更清晰）
        iterations: 最大迭代次数
        auto_apply: 是否自动应用（默认 False）
    """
    try:
        from engine.evolution import EvolutionEngine
    except ImportError:
        return json.dumps({
            "status": "error",
            "reason": "evolution engine not available",
        }, indent=2, ensure_ascii=False)

    workspace = _resolve_workspace()
    evolution = EvolutionEngine(workspace=workspace, global_sync=False)

    try:
        result = evolution.evolve(
            skill_name=name, goal=goal,
            max_iterations=iterations, auto_apply=auto_apply,
        )
    except FileNotFoundError:
        return json.dumps({"error": f"Skill not found: {name}"}, indent=2, ensure_ascii=False)

    return json.dumps({
        "status": "staged" if result.staged_path else "no_improvement",
        "skill": name,
        "old_score": result.old_score,
        "new_score": result.new_score,
        "iterations_completed": result.iterations_completed,
        "iterations_max": result.iterations_max,
        "judge_mode": result.judge_mode,
        "holdout_passed": result.holdout_passed,
        "regression_passed": result.regression_passed,
        "staged_path": result.staged_path,
        "token_budget": result.token_budget,
    }, indent=2, ensure_ascii=False)


@mcp.tool()
def get_report(name: str) -> str:
    """获取技能详细评估报告 + 版本历史 + 根因分析。

    Args:
        name: 技能名称
    """
    engine = _get_engine()
    lc = _get_lifecycle(workspace=_resolve_workspace())
    tracer = _get_lifecycle(workspace=_resolve_workspace())  # lazy import workaround

    skill_path = lc.skills_dir / name / "SKILL.md"
    if not skill_path.exists():
        return json.dumps({"error": f"Skill not found: {name}"}, indent=2, ensure_ascii=False)

    content = skill_path.read_text(encoding="utf-8")
    eval_result = engine.evaluator.evaluate(skill_path)
    constraint_report = engine.constraints.validate(content)

    # Manifest info
    manifest_path = lc.workspace / "skill.json"
    manifest_info = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest_info = manifest.get("skills", {}).get(name, {})
        except (json.JSONDecodeError, OSError):
            pass

    # Backups
    bak_files = sorted(skill_path.parent.glob("SKILL.md.*.bak"))
    backups = [
        {"name": b.name, "size": b.stat().st_size}
        for b in bak_files
    ]

    return json.dumps({
        "name": name,
        "evaluation": {
            "overall": eval_result.overall,
            "dimensions": [
                {"name": d.name, "score": d.score, "weight": d.weight}
                for d in eval_result.dimensions
            ],
            "issues": eval_result.issues,
            "warnings": eval_result.warnings,
        },
        "constraints": {
            "passed": constraint_report.passed,
            "failures": [
                {"name": r.name, "reason": r.reason}
                for r in constraint_report.failures
            ],
        },
        "manifest": manifest_info,
        "backups": backups,
    }, indent=2, ensure_ascii=False)


@mcp.tool()
def list_staged() -> str:
    """列出暂存区中的待应用变体（名称、新旧评分对比）。"""
    lc = _get_lifecycle(workspace=_resolve_workspace())
    results = lc.list_staged()
    return json.dumps({"staged": results, "total": len(results)}, indent=2, ensure_ascii=False)


@mcp.tool()
def apply_staged(name: str) -> str:
    """应用暂存区变体 → 备份 → 原子写入 → 清单同步 → 热重载 → staged 清理。

    Args:
        name: 技能名称
    """
    lc = _get_lifecycle(workspace=_resolve_workspace())
    result = lc.apply_staged(name)

    if result.get("status") == "error":
        return json.dumps({
            "status": "error",
            "reason": result.get("reason", "Unknown error"),
        }, indent=2, ensure_ascii=False)

    return json.dumps(result, indent=2, ensure_ascii=False)


@mcp.tool()
def reject_staged(name: str) -> str:
    """拒绝暂存区变体 → 清理 .staged/ 目录。

    Args:
        name: 技能名称
    """
    lc = _get_lifecycle(workspace=_resolve_workspace())
    result = lc.reject_staged(name)
    return json.dumps(result, indent=2, ensure_ascii=False)


# ---- Entry Point ----

if __name__ == "__main__":
    import asyncio
    logger.info("Starting SkillEval MCP Server (stdio mode)...")
    asyncio.run(mcp.run_stdio_async())
