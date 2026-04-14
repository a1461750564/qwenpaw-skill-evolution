# -*- coding: utf-8 -*-
"""SkillEval FastAPI application — 10 endpoints."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

logger = logging.getLogger(__name__)

# Add project root to path for imports
_project_root = Path(__file__).resolve().parent.parent
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

# Lazy imports — resolved at runtime
_engine = None
_lifecycle = None  # dict: workspace_path_str -> LifecycleManager
_trace = None
_lib = None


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
    """Get or create LifecycleManager keyed by workspace."""
    global _lifecycle
    if _lifecycle is None:
        _lifecycle = {}
    key = str(workspace) if workspace else "__default__"
    if key not in _lifecycle:
        from lifecycle.manager import LifecycleManager
        _lifecycle[key] = LifecycleManager(workspace=workspace, global_sync=global_sync)
    return _lifecycle[key]


def _get_trace():
    global _trace
    if _trace is None:
        from trace import analyzer, dataset, context_snapshot
        _trace = type("Trace", (), {
            "analyzer": analyzer.TraceAnalyzer(),
            "dataset_builder": dataset.DatasetBuilder(),
            "context_snapshot": context_snapshot.ContextSnapshot(),
        })()
    return _trace


def _get_lib():
    global _lib
    if _lib is None:
        from lib.env_adapter import EnvAdapter
        _lib = type("Lib", (), {
            "env_adapter": EnvAdapter(),
        })()
    return _lib


def _resolve_workspace(agent_id: str | None) -> Path | None:
    """Resolve agent_id to workspace Path. None = use default."""
    if not agent_id or agent_id == "default":
        return None
    base = _get_lib().env_adapter.get_qwenpaw_base()
    ws = base / "workspaces" / agent_id
    return ws if ws.is_dir() else None


def _scan_agents() -> list[dict]:
    """Scan all workspaces and return agent list."""
    base = _get_lib().env_adapter.get_qwenpaw_base()
    ws_dir = base / "workspaces"
    agents = []
    if ws_dir.is_dir():
        for d in sorted(ws_dir.iterdir()):
            if not d.is_dir():
                continue
            agent_json = d / "agent.json"
            agent_id = None
            if agent_json.exists():
                try:
                    cfg = json.loads(agent_json.read_text(encoding="utf-8"))
                    agent_id = cfg.get("id")
                except (json.JSONDecodeError, OSError):
                    pass
            agents.append({
                "id": agent_id or d.name,
                "label": agent_id or d.name,
                "workspace": str(d),
                "skill_count": _count_skills(d),
            })
    return agents


def _count_skills(ws_path: Path) -> int:
    manifest = ws_path / "skill.json"
    if manifest.exists():
        try:
            return len(json.loads(manifest.read_text(encoding="utf-8")).get("skills", {}))
        except (json.JSONDecodeError, OSError):
            pass
    # Fallback: count skill directories
    skills_dir = ws_path / "skills"
    if skills_dir.is_dir():
        return sum(1 for d in skills_dir.iterdir() if d.is_dir() and (d / "SKILL.md").exists())
    return 0


# ---- Pydantic Models ----

class CreateSkillRequest(BaseModel):
    name: str
    content: str
    description: str = ""
    source: str = "manual"


class UpdateSkillRequest(BaseModel):
    name: str
    content: str


class EvolveSkillRequest(BaseModel):
    name: str
    goal: str = ""
    iterations: int = 5
    auto_apply: bool = False


class ApplyStagedRequest(BaseModel):
    name: str


class DeleteSkillRequest(BaseModel):
    name: str


class CreateFromContextRequest(BaseModel):
    context: dict = {}
    goal: str = ""


# ---- App Factory ----

def create_app(
    workspace: Path | None = None,
    global_sync: bool = False,
    web_dir: Path | None = None,
) -> FastAPI:
    """Create FastAPI application.

    Args:
        workspace: Agent workspace path.
        global_sync: Whether to sync to global skill pool.
        web_dir: Path to web/ directory for static files.
    """
    app = FastAPI(
        title="SkillEval Engine",
        description="QwenPaw 技能评估与进化引擎",
        version="2.1.0",
    )

    # CORS for local dev
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Dev: disable browser caching for static files during development
    @app.middleware("http")
    async def add_no_cache_header(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return response

    # Store config on app state
    app.state.workspace = workspace
    app.state.global_sync = global_sync
    app.state.web_dir = web_dir

    # P2 fix: Global exception handlers with error_type distinction
    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        """Handle HTTP errors — marked as business_error for validation failures."""
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error_type": "business_error",
                "status_code": exc.status_code,
                "detail": exc.detail,
            },
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError,
    ):
        """Handle request validation errors."""
        return JSONResponse(
            status_code=422,
            content={
                "error_type": "validation_error",
                "status_code": 422,
                "detail": exc.errors(),
            },
        )

    @app.exception_handler(Exception)
    async def internal_exception_handler(request: Request, exc: Exception):
        """Catch-all for unexpected errors — marked as internal_error for debugging."""
        logger.exception(f"Internal error: {exc}")
        return JSONResponse(
            status_code=500,
            content={
                "error_type": "internal_error",
                "status_code": 500,
                "detail": "Internal server error",
                # Only include exception details in debug mode
                "exception": str(exc) if os.environ.get("DEBUG") else None,
            },
        )

    # Register routes
    _register_basic_routes(app)
    _register_eval_routes(app)
    _register_staging_routes(app)
    _register_context_routes(app)

    # Mount static files
    if web_dir is None:
        web_dir = _project_root / "web"
    if web_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    return app


# ---- Route Registrars ----

def _register_basic_routes(app: FastAPI):
    """Basic routes: root, health, serve web UI, dashboard summary."""

    @app.get("/", response_class=HTMLResponse)
    async def root():
        """Serve the web console."""
        web_dir = app.state.web_dir or (_project_root / "web")
        index_file = web_dir / "index.html"
        if index_file.exists():
            return HTMLResponse(content=index_file.read_text(encoding="utf-8"))
        return HTMLResponse(content="<h1>SkillEval Engine</h1><p>Web UI not found.</p>")

    @app.get("/health")
    async def health():
        """Health check."""
        return {"status": "ok", "timestamp": time.time()}

    @app.get("/api/config")
    async def get_config(agent_id: str | None = Query(None)):
        """Get server configuration."""
        ws = _resolve_workspace(agent_id) or app.state.workspace
        lc = _get_lifecycle(ws, app.state.global_sync)
        lib = _get_lib()
        return {
            "workspace": str(lc.workspace),
            "skills_dir": str(lc.skills_dir),
            "staged_dir": str(lc.staged_dir),
            "platform": sys.platform,
            "agent_id": lc.workspace.name,
        }

    @app.get("/api/list_agents")
    async def api_list_agents():
        """List all available agents/workspaces."""
        agents = _scan_agents()
        return {"agents": agents, "total": len(agents)}

    @app.get("/api/dashboard_summary")
    async def api_dashboard_summary(agent_id: str | None = Query(None)):
        """Aggregated dashboard data: stats + skills + staged in one request."""
        ws = _resolve_workspace(agent_id) or app.state.workspace
        lc = _get_lifecycle(ws, app.state.global_sync)
        engine = _get_engine()

        # Skills list
        skills = []
        manifest_path = lc.workspace / "skill.json"
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                for name, info in manifest.get("skills", {}).items():
                    meta = info.get("metadata", {})
                    desc = meta.get("description", "")
                    # Truncate description for list view
                    if len(desc) > 60:
                        desc = desc[:59] + "…"

                    # Evaluate skill on demand to get real score
                    skill_path = lc.skills_dir / name / "SKILL.md"
                    if skill_path.exists():
                        try:
                            result = engine.evaluator.evaluate(skill_path)
                            score = result.overall
                        except Exception:
                            score = 0.0
                    else:
                        score = 0.0

                    skills.append({
                        "name": name,
                        "description": desc,
                        "version": meta.get("version_text", ""),
                        "sha256": meta.get("signature", ""),
                        "trust_tier": meta.get("trust_tier", "untested"),
                        "score": score,
                        "enabled": info.get("enabled", True),
                        "source": info.get("source", "customized"),
                        "updated_at": meta.get("updated_at", ""),
                        "score_color": "success" if score >= 0.8 else (
                            "warning" if score >= 0.6 else "error"
                        ),
                    })
            except (json.JSONDecodeError, OSError):
                pass

        # Scan unlisted skills
        if lc.skills_dir.is_dir():
            for skill_dir in sorted(lc.skills_dir.iterdir()):
                if skill_dir.is_dir() and not skill_dir.name.startswith("."):
                    if (skill_dir / "SKILL.md").exists():
                        if not any(s["name"] == skill_dir.name for s in skills):
                            skills.append({
                                "name": skill_dir.name,
                                "description": "",
                                "version": "",
                                "sha256": "",
                                "trust_tier": "untested",
                                "score": 0.0,
                                "enabled": True,
                                "source": "unknown",
                                "updated_at": "",
                                "score_color": "error",
                            })

        # Staged list
        staged = []
        try:
            staged_results = lc.list_staged()
            staged = staged_results or []
        except Exception:
            pass

        # Stats
        total = len(skills)
        avg_score = (
            round(sum(s["score"] for s in skills) / total, 2) if total > 0 else 0.0
        )
        staged_pending = len(staged)
        last_updated = ""
        for s in skills:
            if s["updated_at"] and (not last_updated or s["updated_at"] > last_updated):
                last_updated = s["updated_at"]

        return {
            "stats": {
                "total_skills": total,
                "avg_score": avg_score,
                "staged_pending": staged_pending,
                "last_updated": last_updated,
                "plugin_version": "2.1.0",
                "platform": sys.platform,
                "agent_id": lc.workspace.name,
            },
            "skills": skills,
            "staged": staged,
        }


def _register_eval_routes(app: FastAPI):
    """Evaluation routes: list, view, create, update, evolve, report."""

    @app.post("/api/eval/list_skills")
    async def api_list_skills(agent_id: str | None = Query(None)):
        """List skills with metadata only (progressive disclosure)."""
        ws = _resolve_workspace(agent_id) or app.state.workspace
        lc = _get_lifecycle(ws, app.state.global_sync)
        manifest_path = lc.workspace / "skill.json"

        skills = []
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                for name, info in manifest.get("skills", {}).items():
                    meta = info.get("metadata", {})
                    skills.append({
                        "name": name,
                        "description": meta.get("description", ""),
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

        # Also scan skills directory for unlisted skills
        if lc.skills_dir.is_dir():
            for skill_dir in sorted(lc.skills_dir.iterdir()):
                if skill_dir.is_dir() and skill_dir.name.startswith("."):
                    continue
                if skill_dir.is_dir() and (skill_dir / "SKILL.md").exists():
                    if not any(s["name"] == skill_dir.name for s in skills):
                        skills.append({
                            "name": skill_dir.name,
                            "description": "",
                            "version": "",
                            "sha256": "",
                            "trust_tier": "untested",
                            "score": 0.0,
                            "enabled": True,
                            "source": "unknown",
                            "updated_at": "",
                        })

        return {"skills": skills, "total": len(skills)}

    @app.post("/api/eval/view_skill")
    async def api_view_skill(req: ApplyStagedRequest, agent_id: str | None = Query(None)):
        """View skill full content (progressive disclosure layer 2)."""
        name = req.name
        ws = _resolve_workspace(agent_id) or app.state.workspace
        lc = _get_lifecycle(ws, app.state.global_sync)
        skill_path = lc.skills_dir / name / "SKILL.md"

        if not skill_path.exists():
            raise HTTPException(status_code=404, detail=f"Skill not found: {name}")

        content = skill_path.read_text(encoding="utf-8")
        estimated_tokens = len(content) // 3

        return {
            "name": name,
            "content": content,
            "estimated_tokens": estimated_tokens,
            "sha256": hashlib.sha256(content.encode()).hexdigest(),
        }

    @app.post("/api/eval/create_skill")
    async def api_create_skill(req: CreateSkillRequest):
        """[已禁用] 写操作已移除，WebUI 改为只读模式。"""
        raise HTTPException(status_code=501, detail="写操作已禁用。请通过 MCP 工具调用。")

    @app.post("/api/eval/update_skill")
    async def api_update_skill(req: UpdateSkillRequest):
        """[已禁用] 写操作已移除，WebUI 改为只读模式。"""
        raise HTTPException(status_code=501, detail="写操作已禁用。请通过 MCP 工具调用。")

    @app.post("/api/eval/evolve_skill")
    async def api_evolve_skill(req: EvolveSkillRequest):
        """[已禁用] 写操作已移除，WebUI 改为只读模式。

        如需触发进化，请通过 MCP 工具调用。
        """
        raise HTTPException(status_code=501, detail="写操作已禁用。请通过 MCP 工具调用。")

    @app.post("/api/eval/get_report")
    async def api_get_report(req: ApplyStagedRequest, agent_id: str | None = Query(None)):
        """Get skill evaluation report + version history + root cause analysis."""
        name = req.name
        ws = _resolve_workspace(agent_id) or app.state.workspace
        lc = _get_lifecycle(ws, app.state.global_sync)
        lc = _get_lifecycle(app.state.workspace, app.state.global_sync)
        engine = _get_engine()
        tracer = _get_trace()

        skill_path = lc.skills_dir / name / "SKILL.md"
        if not skill_path.exists():
            raise HTTPException(status_code=404, detail=f"Skill not found: {name}")

        content = skill_path.read_text(encoding="utf-8")

        # Evaluation
        eval_result = engine.evaluator.evaluate(skill_path)

        # Constraints
        constraint_report = engine.constraints.validate(content)

        # Trace analysis
        memory_dir = lc.workspace / "memory"
        trace_report = tracer.analyzer.analyze(
            skill_name=name,
            memory_dir=memory_dir if memory_dir.is_dir() else None,
        )

        # Manifest info
        manifest_path = lc.workspace / "skill.json"
        manifest_info = {}
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest_info = manifest.get("skills", {}).get(name, {})
            except (json.JSONDecodeError, OSError):
                pass

        # Backup files
        bak_files = sorted(skill_path.parent.glob("SKILL.md.*.bak"))
        backups = [
            {"name": b.name, "size": b.stat().st_size, "modified": b.stat().st_mtime}
            for b in bak_files
        ]

        return {
            "name": name,
            "source": manifest_info.get("source", "unknown"),
            "evaluation": {
                "overall": eval_result.overall,
                "dimensions": [
                    {"name": d.name, "score": d.score, "weight": d.weight, "details": d.details}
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
            "trace": {
                "has_failures": trace_report.has_failures,
                "root_causes": trace_report.root_causes,
                "suggestions": trace_report.suggestions,
            },
            "manifest": manifest_info,
            "backups": backups,
        }


def _register_staging_routes(app: FastAPI):
    """Staging routes: list, apply, reject."""

    @app.post("/api/eval/list_staged")
    async def api_list_staged(agent_id: str | None = Query(None)):
        """List staged variants with metadata."""
        ws = _resolve_workspace(agent_id) or app.state.workspace
        lc = _get_lifecycle(ws, app.state.global_sync)
        results = lc.list_staged()
        return {"staged": results, "total": len(results)}

    @app.post("/api/eval/apply_staged")
    async def api_apply_staged(req: ApplyStagedRequest, agent_id: str | None = Query(None)):
        """Apply staged variant → backup → atomic write → manifest sync → hot reload."""
        ws = _resolve_workspace(agent_id) or app.state.workspace
        lc = _get_lifecycle(ws, app.state.global_sync)
        result = lc.apply_staged(req.name)

        if result.get("status") == "error":
            raise HTTPException(status_code=400, detail=result.get("reason", "Unknown error"))

        return result

    @app.post("/api/eval/reject_staged")
    async def api_reject_staged(req: ApplyStagedRequest, agent_id: str | None = Query(None)):
        """Reject staged variant → cleanup."""
        ws = _resolve_workspace(agent_id) or app.state.workspace
        lc = _get_lifecycle(ws, app.state.global_sync)
        result = lc.reject_staged(req.name)
        return result

    @app.post("/api/eval/delete_skill")
    async def api_delete_skill(req: DeleteSkillRequest):
        """[已禁用] 写操作已移除，WebUI 改为只读模式。"""
        raise HTTPException(status_code=501, detail="写操作已禁用。请通过 MCP 工具调用。")


def _register_context_routes(app: FastAPI):
    """Context routes: create_skill_from_context."""

    @app.post("/api/eval/create_skill_from_context")
    async def api_create_skill_from_context(req: CreateFromContextRequest):
        """[已禁用] 写操作已移除，WebUI 改为只读模式。

        如需从上下文创建技能，请通过 MCP 工具调用。
        """
        raise HTTPException(status_code=501, detail="写操作已禁用。请通过 MCP 工具调用。")
