# -*- coding: utf-8 -*-
"""Zero-config bootstrap manager.

Handles first-run initialization: directory creation, config validation,
bundled skill installation.
"""
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class BootstrapManager:
    """Bootstrap manager — handles first-run setup."""

    @staticmethod
    def initialize():
        """Run bootstrap initialization."""
        from lib.env_adapter import EnvAdapter

        workspace = EnvAdapter.resolve_workspace()
        agent_id = EnvAdapter.resolve_agent_id()

        logger.info(f"Bootstrapping SkillEval for agent: {agent_id}")
        logger.info(f"Workspace: {workspace}")

        # Ensure plugin directories exist
        (workspace / "skills" / ".staged").mkdir(parents=True, exist_ok=True)
        (workspace / "skills").mkdir(parents=True, exist_ok=True)
