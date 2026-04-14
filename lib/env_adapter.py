# -*- coding: utf-8 -*-
"""Environment adapter — multi-agent path resolution.

No hardcoded 'default' paths. All paths resolved dynamically.
"""
import json
import os
import sys
from pathlib import Path


class EnvAdapter:
    """QwenPaw environment adapter — zero hardcoded paths."""

    @staticmethod
    def get_qwenpaw_base() -> Path:
        """Get QwenPaw root directory (~/.qwenpaw).

        Priority:
        1. QWENPAW_WORKING_DIR env var
        2. qwenpaw.constant.WORKING_DIR
        3. ~/.qwenpaw (fallback)
        """
        env_dir = os.environ.get("QWENPAW_WORKING_DIR")
        if env_dir and Path(env_dir).is_dir():
            return Path(env_dir)

        try:
            from qwenpaw.constant import WORKING_DIR
            ws = Path(WORKING_DIR).expanduser()
            if ws.is_dir():
                return ws
        except ImportError:
            pass

        return Path("~/.qwenpaw").expanduser()

    @staticmethod
    def resolve_agent_id() -> str:
        """Get current agent identifier.

        Priority:
        1. QWENPAW_AGENT_ID env var
        2. agent.json "id" field in first workspace
        3. Enumerate workspaces directory
        4. Fallback: "default"
        """
        agent_id = os.environ.get("QWENPAW_AGENT_ID")
        if agent_id:
            return agent_id

        # Try reading agent.json from workspaces
        base = EnvAdapter.get_qwenpaw_base()
        workspaces = base / "workspaces"
        if workspaces.is_dir():
            for ws_dir in workspaces.iterdir():
                if ws_dir.is_dir():
                    agent_json = ws_dir / "agent.json"
                    if agent_json.exists():
                        try:
                            config = json.loads(agent_json.read_text(encoding="utf-8"))
                            aid = config.get("id")
                            if aid:
                                return aid
                        except (json.JSONDecodeError, OSError):
                            pass
                    # Fallback: use workspace directory name
                    return ws_dir.name

        return "default"

    @staticmethod
    def resolve_workspace() -> Path:
        """Resolve current agent workspace path.

        Priority:
        1. QWENPAW_AGENT_ID env var -> ~/.qwenpaw/workspaces/<id>/
        2. Enumerate workspaces -> first available
        3. Fallback: ~/.qwenpaw/workspaces/default/
        """
        agent_id = EnvAdapter.resolve_agent_id()
        base = EnvAdapter.get_qwenpaw_base()
        workspace = base / "workspaces" / agent_id

        if workspace.is_dir():
            return workspace

        # Fallback: first available workspace
        workspaces_dir = base / "workspaces"
        if workspaces_dir.is_dir():
            for d in workspaces_dir.iterdir():
                if d.is_dir():
                    return d

        return workspaces_dir
