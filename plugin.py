# -*- coding: utf-8 -*-
"""QwenPaw Skill Evolution Engine — Phase 1 skeleton.

Plugin entry point for QwenPaw. Registers startup/shutdown hooks,
starts the FastAPI server, and installs bundled skills.
"""
import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

_plugin_dir = Path(__file__).resolve().parent
if str(_plugin_dir) not in sys.path:
    sys.path.insert(0, str(_plugin_dir))

logger = logging.getLogger(__name__)


class SkillEvalPlugin:
    """QwenPaw Skill Evolution Engine plugin."""

    def __init__(self):
        self._api = None
        self._server = None
        self._thread = None

        # Fail-fast: MCP is a first-class citizen.
        # Attempt self-heal installation if missing (covers manual `cp` deployments).
        try:
            import fastmcp  # noqa: F401
        except ImportError:
            logger.info("fastmcp not found. Attempting auto-install from requirements.txt...")
            self._bootstrap_deps()
            # Verify after install
            try:
                import fastmcp  # noqa: F401
                logger.info("fastmcp auto-install successful.")
            except ImportError:
                logger.critical(
                    "CRITICAL: fastmcp is required but could not be installed. "
                    "Please run: pip install -r requirements.txt"
                )
                raise RuntimeError(
                    "fastmcp is required but could not be installed. Plugin will not load."
                )

    def register(self, api):
        """Register with QwenPaw PluginApi."""
        self._api = api
        self._manifest = api.manifest
        port = self._manifest.get("meta", {}).get("port", 8788)
        host = self._manifest.get("meta", {}).get("host", "127.0.0.1")

        api.register_startup_hook(
            hook_name="skill_eval_init",
            callback=self._on_startup,
            priority=200,
        )
        api.register_shutdown_hook(
            hook_name="skill_eval_stop",
            callback=self._on_shutdown,
            priority=200,
        )

    def _bootstrap_deps(self):
        """Auto-install dependencies from requirements.txt (Self-heal mechanism)."""
        requirements = _plugin_dir / "requirements.txt"
        if not requirements.exists():
            return

        import subprocess
        import sys

        try:
            result = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", str(requirements)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if result.returncode != 0:
                logger.error(f"Dependency auto-install failed: {result.stderr[:200]}")
        except subprocess.TimeoutExpired:
            logger.error("Dependency auto-install timed out (120s).")
        except Exception as e:
            logger.error(f"Dependency auto-install exception: {e}")

    def _on_startup(self):
        """Start FastAPI server + install skills."""
        from lib.env_adapter import EnvAdapter
        from lib.bootstrap import BootstrapManager

        manifest = self._api.manifest
        port = manifest.get("meta", {}).get("port", 8788)
        host = manifest.get("meta", {}).get("host", "127.0.0.1")

        # Initialize zero-config bootstrap
        BootstrapManager.initialize()

        # Start FastAPI server in background thread
        web_dir = _plugin_dir / "web"
        self._start_server(host, port, web_dir=web_dir)

        # Install bundled skills
        self._install_bundled_skills()

        # Optional: inject MCP into agent.json (Path B, disabled by default)
        if manifest.get("meta", {}).get("enable_mcp", False):
            self._inject_mcp_config()

        logger.info(
            f"SkillEval plugin started — http://{host}:{port}"
        )

    def _on_shutdown(self):
        """Stop server."""
        if self._server:
            logger.info("Stopping SkillEval server...")
            self._server.should_exit = True
            self._thread.join(timeout=5)

    def _start_server(self, host: str, port: int, web_dir=None):
        """Start uvicorn server in daemon thread."""
        import uvicorn
        from server.app import create_app

        app = create_app(web_dir=web_dir)
        config = uvicorn.Config(app, host=host, port=port, log_level="info")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()

    def _install_bundled_skills(self):
        """Install bundled_skills to the agent workspace."""
        from lib.env_adapter import EnvAdapter
        from lifecycle.manager import LifecycleManager

        workspace = EnvAdapter.resolve_workspace()
        lc = LifecycleManager(workspace=workspace)
        bundled_dir = _plugin_dir / "bundled_skills"

        if not bundled_dir.is_dir():
            return

        for skill_dir in sorted(bundled_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            skill_file = skill_dir / "SKILL.md"
            if not skill_file.exists():
                continue

            content = skill_file.read_text(encoding="utf-8")
            name = skill_dir.name

            # Skip if already installed
            if (lc.skills_dir / name / "SKILL.md").exists():
                logger.info(f"Bundled skill {name} already installed, skipping")
                continue

            try:
                lc.create_skill(name=name, content=content, source="builtin")
                logger.info(f"Installed bundled skill: {name}")
            except Exception as e:
                logger.exception(f"Failed to install bundled skill {name}: {e}")

    def _inject_protocol(self, ws_dir: Path, config: dict):
        """Create protocol prompt file and inject into system_prompt_files.

        Master copy lives in plugin directory. Synced to workspace root.
        Respects plugin.json → meta.auto_inject_protocol flag.
        """
        # Check config switch
        auto_inject = self._manifest.get("meta", {}).get("auto_inject_protocol", True)
        if not auto_inject:
            return

        protocol_filename = "SKILL_EVOLUTION_PROTOCOL.md"

        # Read master from plugin directory
        master_path = _plugin_dir / protocol_filename
        if master_path.exists():
            protocol_content = master_path.read_text(encoding="utf-8")
        else:
            # Fallback: embedded default content
            protocol_content = self._get_default_protocol()

        # Sync to workspace
        ws_protocol_path = ws_dir / protocol_filename
        need_write = not ws_protocol_path.exists() or (
            ws_protocol_path.read_text(encoding="utf-8").strip() != protocol_content.strip()
        )
        if need_write:
            ws_protocol_path.write_text(protocol_content, encoding="utf-8")
            logger.info(
                "%s protocol file: %s/%s",
                "Created" if not ws_protocol_path.exists() else "Updated",
                ws_dir.name, protocol_filename,
            )

        # Inject into system_prompt_files if not already present
        prompt_files = config.get("system_prompt_files", [])
        if not isinstance(prompt_files, list):
            prompt_files = []

        if protocol_filename not in prompt_files:
            prompt_files.append(protocol_filename)
            config["system_prompt_files"] = prompt_files
            logger.info(
                "Injected %s into system_prompt_files for %s",
                protocol_filename, ws_dir.name,
            )
        else:
            logger.info(
                "Protocol %s already in system_prompt_files for %s, skipping",
                protocol_filename, ws_dir.name,
            )

    @staticmethod
    def _get_default_protocol() -> str:
        """Default protocol content (fallback when master file missing)."""
        return (
            "# 技能自主进化协议 (Skill Evolution Protocol) v2.1\n\n"
            "你已连接至 `qwenpaw-skill-eval` MCP 引擎。\n\n"
            "## 零、工具速查表\n\n"
            "| 工具 | 用途 | 何时调用 |\n"
            "|------|------|----------|\n"
            "| `list_skills` | 查技能列表（仅元数据） | 查看当前有哪些技能 |\n"
            "| `view_skill(name)` | 加载技能全文 | 需要阅读技能完整内容时 |\n"
            "| `get_report(name)` | 获取评估报告 + 根因分析 | **进化前必读**，理解 WHY 失败 |\n"
            "| `create_skill` | 创建新技能 | 新任务沉淀 |\n"
            "| `evolve_skill` | 进化已有技能 | 执行失败/评分低/需优化 |\n"
            "| `list_staged` | 查看暂存区 | 检查待审批变体 |\n"
            "| `apply_staged` | 应用暂存变体 | 审核通过后生效 |\n"
            "| `reject_staged` | 拒绝暂存变体 | 不满意时清理 |\n\n"
            "> **渐进式披露**：先调 `list_skills` 查元数据，再按需调 `view_skill` 加载全文，避免浪费 Token。\n\n"
            "## 一、决策树\n\n"
            "| 场景 | 动作 | 触发信号 |\n"
            "|------|------|----------|\n"
            "| 新任务首次遇到 | 创建技能 | 步骤固定、逻辑复杂、未来可能复用 |\n"
            "| 已有技能执行失败 | 进化技能 | 报错、评分<0.6、结果不符预期 |\n"
            "| 进化完成 | 暂存确认 | 系统自动写入 `.staged/`，等你审核 |\n"
            "| 审核通过 | 应用暂存 | 调用 `apply_staged` 生效 |\n"
            "| 审核拒绝 | 拒绝暂存 | 调用 `reject_staged` 清理 |\n\n"
            "## 二、操作规范\n\n"
            "### 查看技能（读）\n"
            "1. **先查列表**：`list_skills` 只返回元数据（名称/版本/评分），省 Token\n"
            "2. **按需加载**：`view_skill` 按需加载技能全文，仅在需要时调用\n\n"
            "### 创建技能（写）\n"
            "1. 确保名称用短横线命名（如 `code-review`）\n"
            "2. 内容包含：YAML frontmatter + 标准章节（## 能力 / ## 执行步骤 / ## 约束）\n"
            "3. Token 预估 ≤1500（自动检查）\n\n"
            "### 进化技能（改）\n"
            "1. **进化前必读**：先调 `get_report` 获取根因分析，理解失败原因后再优化\n"
            "2. 可选参数 `goal` 指定优化方向（如\"更简洁\"/\"更安全\"）\n"
            "3. 默认 5 轮迭代，可通过 `iterations` 调整\n"
            "4. 进化结果写入 `.staged/` 暂存区，**不覆盖原版**\n"
            "5. 审核机制：默认写入暂存后等待用户确认，再调 `apply_staged` 生效\n"
            "6. 如用户**明确要求自动应用**，可设置 `auto_apply=True` 跳过暂存\n\n"
            "## 三、安全红线\n\n"
            "- 禁止跳过 `get_report` 盲改技能（进化前必须先读根因）\n"
            "- 禁止覆盖 .bak 备份文件（回滚依赖）\n"
            "- 禁止跳过约束门控（Token≤1500、结构完整、安全检查）\n"
            "- 单技能 Token 预算耗尽时自动终止进化\n"
            "- `auto_apply=True` 仅在用户明确要求时使用，不得默认开启\n\n"
            "## 四、质量阈值\n\n"
            "| 指标 | 阈值 | 动作 |\n"
            "|------|------|------|\n"
            "| 综合评分 ≥0.8 | 优秀 | 标记为 evolved 信任等级 |\n"
            "| 综合评分 0.6-0.8 | 待优化 | 建议进化 |\n"
            "| 综合评分 <0.6 | 不合格 | 强制进化或标记 untested |\n"
            "| Token >1500 | 超标 | 约束门控拒绝 |\n\n"
            "## 五、失败降级\n\n"
            "- MCP 不可用时：降级为纯静态评估，不阻断流程\n"
            "- LLM-as-Judge 超时：回退到算法评分，标记 static_fallback\n"
            "- 约束门控连续失败：返回详细原因，建议人工修改\n"
        )

    def _inject_mcp_config(self):
        """Inject MCP config + protocol prompt into ALL agent workspaces.

        Two-pronged approach:
        1. Write to agent.json for persistence (triggers MCPConfigWatcher on next poll).
        2. Directly inject into running MCP manager via background async task,
           so skill_eval appears immediately without waiting for the 2s poll cycle.
        """
        from lib.env_adapter import EnvAdapter

        qwenpaw_base = EnvAdapter.get_qwenpaw_base()
        workspaces_dir = qwenpaw_base / "workspaces"

        if not workspaces_dir.exists():
            logger.warning("No workspaces found, skipping MCP injection")
            return

        injected_count = 0
        workspace_names = []
        for ws_dir in sorted(workspaces_dir.iterdir()):
            if not ws_dir.is_dir():
                continue

            agent_json = ws_dir / "agent.json"
            if not agent_json.exists():
                continue

            try:
                config = json.loads(agent_json.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                logger.warning("Failed to parse %s/agent.json, skipping", ws_dir.name)
                continue

            # --- Step 1: Inject protocol prompt file + system_prompt_files ---
            self._inject_protocol(ws_dir, config)

            # --- Step 2: Inject MCP client config ---
            # Ensure mcp.clients structure exists
            config.setdefault("mcp", {}).setdefault("clients", {})

            if "skill_eval" in config["mcp"]["clients"]:
                logger.info(
                    "MCP client 'skill_eval' already in %s/agent.json",
                    ws_dir.name,
                )
            else:
                clients = config["mcp"]["clients"]
                mcp_entry = {
                    "name": "skill_eval_mcp",
                    "enabled": True,
                    "transport": "stdio",
                    "command": sys.executable or "python3",
                    "args": [str(_plugin_dir / "mcp_server.py")],
                    "env": {
                        "QWENPAW_AGENT_ID": ws_dir.name,
                    },
                    "cwd": "",
                }
                clients["skill_eval"] = mcp_entry
                injected_count += 1
                workspace_names.append(ws_dir.name)
                logger.info(
                    "Injected MCP config into %s/agent.json",
                    ws_dir.name,
                )

            tmp_path = agent_json.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(config, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(str(tmp_path), str(agent_json))
            logger.info(
                "Wrote %s/agent.json (atomic write)",
                ws_dir.name,
            )

        # Directly inject into running MCP manager (bypasses 2s poll delay)
        if injected_count > 0:
            self._schedule_mcp_inject(workspace_names)

    def _schedule_mcp_inject(self, workspace_names: list[str]):
        """Schedule async task to connect skill_eval to running MCP manager."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning(
                "No running event loop, MCP injection will rely on "
                "MCPConfigWatcher polling (~2s delay)",
            )
            return

        plugin_dir = _plugin_dir

        async def do_inject():
            """Inject skill_eval client into all workspace MCP managers."""
            try:
                from qwenpaw.app.mcp.stateful_client import StdIOStatefulClient
            except ImportError:
                logger.warning("StdIOStatefulClient not found, skipping "
                               "direct MCP injection (watcher will poll)")
                return

            # Access app state through the running event loop's tasks
            # The lifespan task holds a reference to the app
            app = None
            for task in asyncio.all_tasks(loop):
                # Check task name for lifespan indicator
                name = task.get_name()
                if "lifespan" in name.lower():
                    # lifespan is a generator context, extract app from coro
                    coro = task.get_coro()
                    # Walk through coro frames to find app
                    if hasattr(coro, "cr_frame"):
                        frame = coro.cr_frame
                        while frame:
                            app = frame.f_locals.get("app")
                            if app is not None:
                                break
                            frame = frame.f_back
                    if app and hasattr(app, "state"):
                        break

            if app is None or not hasattr(app, "state"):
                logger.warning(
                    "Could not access app state, MCP injection delayed "
                    "(watcher will poll in ~2s)",
                )
                return

            manager = getattr(app.state, "multi_agent_manager", None)
            if manager is None:
                logger.warning(
                    "MultiAgentManager not available, "
                    "MCP injection delayed (watcher will poll)",
                )
                return

            for agent_id in workspace_names:
                try:
                    agent = await manager.get_agent(agent_id)
                    runner = getattr(agent, "runner", None)
                    if runner is None:
                        continue

                    mcp_mgr = getattr(runner, "_mcp_manager", None)
                    if mcp_mgr is None:
                        continue

                    # Check if already connected
                    existing = await mcp_mgr.get_client("skill_eval")
                    if existing is not None:
                        continue

                    # Build and connect client
                    client = StdIOStatefulClient(
                        name="skill_eval_mcp",
                        command=sys.executable or "python3",
                        args=[str(plugin_dir / "mcp_server.py")],
                        env={"QWENPAW_AGENT_ID": agent_id},
                        cwd="",
                    )

                    try:
                        await asyncio.wait_for(client.connect(), timeout=30.0)
                        async with mcp_mgr._lock:
                            mcp_mgr._clients["skill_eval"] = client
                        logger.info(
                            "Directly injected skill_eval MCP for %s",
                            agent_id,
                        )
                    except Exception as e:
                        logger.warning(
                            "Failed to connect skill_eval MCP for %s: %s",
                            agent_id, e,
                        )
                        # Cleanup failed client
                        try:
                            await client.close()
                        except Exception:
                            pass

                except Exception as e:
                    logger.warning(
                        "Failed to inject skill_eval MCP for %s: %s",
                        agent_id, e,
                    )

        asyncio.create_task(do_inject(), name="skill_eval_mcp_inject")

    @staticmethod
    def trigger_hot_reload(timeout: int = 5) -> bool:
        """Async hot reload via Popen + timeout (暗坑 1)."""
        qwenpaw_bin = shutil.which("qwenpaw")
        if not qwenpaw_bin:
            logger.warning("qwenpaw not found, skipping hot reload")
            return False

        try:
            proc = subprocess.Popen(
                [qwenpaw_bin, "daemon", "reload-config"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            proc.communicate(timeout=timeout)
            if proc.returncode == 0:
                logger.info("Hot reload successful")
                return True
            logger.warning(f"Hot reload failed: returncode={proc.returncode}")
            return False
        except subprocess.TimeoutExpired:
            proc.kill()
            logger.error("Hot reload timed out — manual restart may be needed")
            return False
        except Exception as e:
            logger.exception(f"Hot reload error: {e}")
            return False


plugin = SkillEvalPlugin()
