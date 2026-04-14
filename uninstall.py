# -*- coding: utf-8 -*-
"""Uninstall script for qwenpaw-skill-evolution plugin (v2.1.0).

Removes all artifacts created by this plugin:
1. Plugin directory from ~/.qwenpaw/plugins/
2. ALL skills from every agent workspace (scans skills/, .staged/, backups)
3. Manifest entries removed from every skill.json (workspace + global pool)
4. Bin symlinks in ~/.qwenpaw/bin/ pointing to this plugin
5. Cron tasks owned by this plugin
6. Hot reload lock files

Usage:
    python3 uninstall.py [--dry-run] [--force-clean-symlinks]
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

PLUGIN_NAME = "qwenpaw-skill-evolution"
PLUGIN_FINGERPRINT = "qwenpaw-skill-evolution"  # installed_by marker


def _resolve_plugin_dir() -> Path | None:
    """Dynamically find installed plugin directory.

    Checks all candidates under ~/.qwenpaw/plugins/ since the installed
    name may differ from the source directory name.
    """
    base = get_qwenpaw_base()
    plugins_dir = base / "plugins"
    if not plugins_dir.exists():
        return None

    # Priority 1: exact match on common names
    for candidate in ["qwenpaw-skill-evolution", "qwenpaw-skill-eval",
                       "skill-evolution", "skill-eval"]:
        d = plugins_dir / candidate
        if d.is_dir():
            return d

    # Priority 2: scan for plugin.json with matching id/name
    for d in plugins_dir.iterdir():
        if not d.is_dir():
            continue
        plugin_json = d / "plugin.json"
        if plugin_json.exists():
            try:
                meta = json.loads(plugin_json.read_text())
                pid = meta.get("id", "") or meta.get("name", "")
                # Exact fingerprint match first (safest)
                if pid in ("qwenpaw-skill-evolution", "qwenpaw-skill-eval",
                           "skill-evolution", "skill-eval"):
                    return d
                # Fuzzy: must have BOTH skill+evolution/eval AND our fingerprint
                fp = meta.get("meta", {}).get("installation_fingerprint", "")
                if fp == PLUGIN_FINGERPRINT:
                    return d
            except (json.JSONDecodeError, OSError):
                pass

    return None


def get_qwenpaw_base() -> Path:
    """Get QwenPaw root directory."""
    env_dir = os.environ.get("QWENPAW_WORKING_DIR")
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir)
    return Path.home() / ".qwenpaw"


def _read_manifest(path: Path) -> dict | None:
    """Read a skill.json manifest, tolerating corruption."""
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8")
        return json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        logger.warning("Corrupted manifest at %s, skipping", path)
        return None


def _write_manifest(path: Path, manifest: dict):
    """Atomically write a skill.json manifest."""
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(str(tmp), str(path))


def _is_plugin_skill(skill_name: str, entry: dict) -> bool:
    """Check if this skill was installed by our plugin.

    Matches on metadata.installed_by == "qwenpaw-skill-evolution"
    (the fingerprint written by lifecycle/manager.py at install time).

    This prevents accidental deletion of skills created by other plugins
    or manually by the user.
    """
    if not isinstance(entry, dict):
        return False
    metadata = entry.get("metadata", {})
    if not isinstance(metadata, dict):
        return False
    return metadata.get("installed_by") == PLUGIN_FINGERPRINT


def uninstall_plugin(dry_run: bool = False) -> int:
    """Remove plugin directory. Returns count of removed items."""
    plugin_dir = _resolve_plugin_dir()

    if plugin_dir is None:
        logger.info("Plugin directory not found (already removed?)")
        return 0

    if dry_run:
        logger.info("[DRY-RUN] Would remove plugin: %s", plugin_dir)
        return 1

    shutil.rmtree(plugin_dir)
    logger.info("Removed plugin: %s", plugin_dir)
    return 1


def uninstall_skills_and_manifests(dry_run: bool = False) -> int:
    """Remove all plugin-created skills + clean manifests across all workspaces.

    Scans:
    - All agent workspaces under ~/.qwenpaw/workspaces/
    - Global skill pool at ~/.qwenpaw/skill_pool/skill.json

    For each workspace:
    1. Read skill.json, identify entries with source in ("create", "evolve")
    2. Remove matching skill directories
    3. Remove matching entries from skill.json
    4. Clean .staged/, backups, lock files
    """
    base = get_qwenpaw_base()
    workspaces_dir = base / "workspaces"
    removed = 0

    if not workspaces_dir.exists():
        logger.info("No workspaces found at %s", workspaces_dir)
        return 0

    # Collect all workspace paths (each agent workspace)
    workspace_paths = [
        d for d in workspaces_dir.iterdir() if d.is_dir()
    ]

    for workspace in workspace_paths:
        removed += _clean_workspace(workspace, dry_run)

    # Also clean global skill pool
    pool_manifest_path = base / "skill_pool" / "skill.json"
    if pool_manifest_path.exists():
        removed += _clean_manifest(pool_manifest_path, None, dry_run)

    return removed


def _clean_workspace(workspace: Path, dry_run: bool) -> int:
    """Clean a single workspace. Returns count of removed items."""
    removed = 0
    skill_json = workspace / "skill.json"
    skills_dir = workspace / "skills"

    if not skills_dir.exists():
        return 0

    # 1. Clean skill.json manifest entries
    removed += _clean_manifest(skill_json, skills_dir, dry_run)

    # 2. Remove .staged/ directory entirely (all staged variants)
    staged_dir = skills_dir / ".staged"
    if staged_dir.exists():
        if dry_run:
            logger.info("[DRY-RUN] Would remove staged: %s", staged_dir)
        else:
            shutil.rmtree(staged_dir)
            logger.info("Removed staged: %s", staged_dir)
        removed += 1

    # 3. Remove backup files (*.bak)
    for bak in skills_dir.glob("*.bak"):
        if dry_run:
            logger.info("[DRY-RUN] Would remove backup: %s", bak)
        else:
            bak.unlink()
            logger.info("Removed backup: %s", bak)
        removed += 1

    # 4. Remove hot reload lock file
    lock_file = skills_dir / ".reload.lock"
    if lock_file.exists():
        if dry_run:
            logger.info("[DRY-RUN] Would remove lock: %s", lock_file)
        else:
            lock_file.unlink()
            logger.info("Removed lock: %s", lock_file)
        removed += 1

    # 5. Remove .pytest_cache and coverage files if present (dev artifacts)
    for dev_artifact in [".pytest_cache", ".coverage", "htmlcov"]:
        dev_path = skills_dir / dev_artifact
        if dev_path.exists():
            if dry_run:
                logger.info("[DRY-RUN] Would remove dev artifact: %s", dev_path)
            else:
                if dev_path.is_dir():
                    shutil.rmtree(dev_path)
                else:
                    dev_path.unlink()
            removed += 1

    return removed


def _clean_manifest(manifest_path: Path, skills_dir: Path | None, dry_run: bool) -> int:
    """Remove plugin-created entries from a skill.json manifest.

    Also removes the corresponding skill directories if skills_dir is provided.
    Handles both Dict {"skills": {"name": {...}}} and List {"skills": [...]} schemas.
    """
    manifest = _read_manifest(manifest_path)
    if manifest is None:
        return 0

    skills = manifest.get("skills", {})
    if not skills:
        return 0

    removed = 0

    # --- Dict schema (current QwenPaw): {"skills": {"name": {...}}} ---
    if isinstance(skills, dict):
        to_remove = [
            name for name, entry in list(skills.items())
            if _is_plugin_skill(name, entry)
        ]
        for skill_name in to_remove:
            if skills_dir:
                skill_dir = skills_dir / skill_name
                if skill_dir.exists():
                    if dry_run:
                        logger.info("[DRY-RUN] Would remove skill dir: %s", skill_dir)
                    else:
                        shutil.rmtree(skill_dir)
                        logger.info("Removed skill directory: %s", skill_dir)
                    removed += 1
            if not dry_run:
                del skills[skill_name]
                logger.info("Removed manifest entry: %s -> %s",
                            manifest_path.name, skill_name)
            removed += 1

    # --- List schema (defensive): {"skills": [{"metadata": {...}}, ...]} ---
    elif isinstance(skills, list):
        to_remove = [
            i for i, entry in enumerate(skills)
            if isinstance(entry, dict) and _is_plugin_skill(
                entry.get("metadata", {}).get("name", f"_idx_{i}"), entry,
            )
        ]
        for i in reversed(to_remove):
            entry = skills[i]
            skill_name = entry.get("metadata", {}).get("name", f"_idx_{i}")
            if skills_dir:
                skill_dir = skills_dir / skill_name
                if skill_dir.exists():
                    if dry_run:
                        logger.info("[DRY-RUN] Would remove skill dir: %s", skill_dir)
                    else:
                        shutil.rmtree(skill_dir)
                        logger.info("Removed skill directory: %s", skill_dir)
                    removed += 1
            if not dry_run:
                skills.pop(i)
                logger.info("Removed manifest entry: %s -> %s",
                            manifest_path.name, skill_name)
            removed += 1

    if not dry_run and removed > 0:
        _write_manifest(manifest_path, manifest)

    return removed


def uninstall_bin_symlinks(dry_run: bool = False, force: bool = False) -> int:
    """Remove symlinks in ~/.qwenpaw/bin/ pointing to this plugin.

    If the plugin directory still exists, match by resolved target path.
    If the plugin directory was already deleted (e.g. user ran rm -rf first),
    fall back to scanning for broken symlinks and any symlink whose target
    path contains our plugin name patterns under .../plugins/...

    Args:
        force: When True and plugin_path is None, scan all symlinks by name
               pattern even if they aren't broken. Useful for blind cleanup.
    """
    base = get_qwenpaw_base()
    bin_dir = base / "bin"

    if not bin_dir.exists():
        logger.info("No bin directory at %s", bin_dir)
        return 0

    plugin_path = _resolve_plugin_dir()
    removed = 0

    for entry in bin_dir.iterdir():
        if not entry.is_symlink():
            continue

        is_ours = False
        try:
            target = entry.resolve()

            if plugin_path is not None:
                # Primary: check if target is within our plugin directory
                if plugin_path in target.parents or target == plugin_path:
                    is_ours = True
            elif force:
                # Force mode: blind name-pattern match (no /plugins/ guard)
                target_str = str(target).lower()
                if any(
                    pat in target_str
                    for pat in ["skill-evolution", "skill-eval", "skill_evolution", "skill_eval"]
                ):
                    is_ours = True
            else:
                # Fallback: plugin dir already gone, scan by path pattern
                logger.warning(
                    "Plugin directory not found; falling back to "
                    "pattern-based symlink matching for %s", entry.name,
                )
                target_str = str(target).lower()
                if "/plugins/" in target_str and any(
                    pat in target_str
                    for pat in ["skill-evolution", "skill-eval", "skill_evolution", "skill_eval"]
                ):
                    is_ours = True

            if is_ours:
                if dry_run:
                    logger.info("[DRY-RUN] Would remove symlink: %s -> %s",
                                entry, target)
                else:
                    entry.unlink()
                    logger.info("Removed bin symlink: %s -> %s", entry, target)
                removed += 1

        except (OSError, RuntimeError):
            # Broken symlink — check if name matches our plugin
            name_lower = entry.name.lower()
            is_broken_ours = any(
                pat in name_lower for pat in ["skill-evolution", "skill-eval",
                                               "skill_evolution", "skill_eval"]
            )
            if is_broken_ours:
                if dry_run:
                    logger.info("[DRY-RUN] Would remove broken symlink: %s",
                                entry)
                else:
                    entry.unlink()
                    logger.info("Removed broken bin symlink: %s", entry)
                removed += 1

    return removed


def uninstall_cron_tasks(dry_run: bool = False) -> int:
    """Remove cron tasks owned by this plugin.

    Runs `qwenpaw cron list` (JSON output), filters tasks whose command
    or name references this plugin, and removes them via `qwenpaw cron delete`.
    """
    qwenpaw_bin = shutil.which("qwenpaw")
    if not qwenpaw_bin:
        logger.info("qwenpaw command not found, skipping cron cleanup")
        return 0

    removed = 0

    try:
        # List cron tasks (plain text output, parse manually)
        result = subprocess.run(
            [qwenpaw_bin, "cron", "list"],
            capture_output=True, text=True, timeout=10,
        )

        if result.returncode != 0:
            logger.warning("qwenpaw cron list failed: %s",
                           result.stderr.strip()[:200])
            return 0

        # Parse cron list output — typically tabular or line-based
        # Format: "ID  NAME  SCHEDULE  COMMAND  STATUS"
        # We search for any line mentioning our plugin patterns
        task_ids_to_remove = []
        plugin_patterns = [PLUGIN_NAME, "qwenpaw-skill-eval",
                           "skill_evolution", "skill_eval"]

        for line in result.stdout.splitlines():
            line_lower = line.lower().strip()
            if not line_lower:
                continue

            is_ours = any(pat in line_lower for pat in plugin_patterns)
            if is_ours:
                # Try to extract task ID (first token on the line)
                tokens = line.split()
                if tokens:
                    task_ids_to_remove.append(tokens[0])

        if not task_ids_to_remove:
            return 0

        for task_id in task_ids_to_remove:
            if dry_run:
                logger.info("[DRY-RUN] Would delete cron task: %s", task_id)
            else:
                try:
                    subprocess.run(
                        [qwenpaw_bin, "cron", "delete", task_id, "--force"],
                        capture_output=True, text=True, timeout=10,
                    )
                    logger.info("Deleted cron task: %s", task_id)
                    removed += 1
                except subprocess.TimeoutExpired:
                    logger.warning("Failed to delete cron task %s: timeout",
                                   task_id)
                except Exception as e:
                    logger.warning("Failed to delete cron task %s: %s",
                                   task_id, e)

    except subprocess.TimeoutExpired:
        logger.warning("qwenpaw cron list timed out")
    except Exception as e:
        logger.warning("qwenpaw cron list failed: %s", e)

    return removed


PROTOCOL_FILENAME = "SKILL_EVOLUTION_PROTOCOL.md"  # injected by _inject_protocol


def uninstall_mcp_config(dry_run: bool = False) -> int:
    """Remove MCP client config injected into all agents' agent.json files.

    Enumerates all workspaces under ~/.qwenpaw/workspaces/ and removes
    the 'skill_eval' entry from mcp.clients in each agent.json.
    """
    base = get_qwenpaw_base()
    workspaces_dir = base / "workspaces"

    if not workspaces_dir.exists():
        logger.info("No workspaces found, skipping MCP config cleanup")
        return 0

    removed = 0
    for ws_dir in sorted(workspaces_dir.iterdir()):
        if not ws_dir.is_dir():
            continue

        agent_json = ws_dir / "agent.json"
        if not agent_json.exists():
            continue

        try:
            config = json.loads(agent_json.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            logger.warning("Failed to parse %s, skipping", agent_json)
            continue

        clients = config.get("mcp", {}).get("clients", {})
        if "skill_eval" not in clients:
            continue

        if dry_run:
            logger.info("[DRY-RUN] Would remove MCP client 'skill_eval' from %s/agent.json",
                        ws_dir.name)
        else:
            del clients["skill_eval"]
            logger.info("Removed MCP client 'skill_eval' from %s/agent.json", ws_dir.name)

            tmp_path = agent_json.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(config, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(str(tmp_path), str(agent_json))

        removed += 1

    return removed


def uninstall_protocol(dry_run: bool = False) -> int:
    """Remove protocol prompt files + system_prompt_files references.

    Enumerates all workspaces and:
    1. Deletes SKILL_EVOLUTION_PROTOCOL.md from workspace root.
    2. Removes the filename from system_prompt_files in agent.json.
    """
    base = get_qwenpaw_base()
    workspaces_dir = base / "workspaces"

    if not workspaces_dir.exists():
        logger.info("No workspaces found, skipping protocol cleanup")
        return 0

    removed = 0
    for ws_dir in sorted(workspaces_dir.iterdir()):
        if not ws_dir.is_dir():
            continue

        # 1. Delete protocol file
        protocol_path = ws_dir / PROTOCOL_FILENAME
        if protocol_path.exists():
            if dry_run:
                logger.info("[DRY-RUN] Would remove protocol file: %s", protocol_path)
            else:
                protocol_path.unlink()
                logger.info("Removed protocol file: %s/%s", ws_dir.name, PROTOCOL_FILENAME)
            removed += 1

        # 2. Remove from system_prompt_files in agent.json
        agent_json = ws_dir / "agent.json"
        if not agent_json.exists():
            continue

        try:
            config = json.loads(agent_json.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            logger.warning("Failed to parse %s, skipping", agent_json)
            continue

        prompt_files = config.get("system_prompt_files", [])
        if PROTOCOL_FILENAME in prompt_files:
            if dry_run:
                logger.info("[DRY-RUN] Would remove %s from system_prompt_files in %s/agent.json",
                            PROTOCOL_FILENAME, ws_dir.name)
            else:
                prompt_files.remove(PROTOCOL_FILENAME)
                config["system_prompt_files"] = prompt_files

                tmp_path = agent_json.with_suffix(".json.tmp")
                tmp_path.write_text(
                    json.dumps(config, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                os.replace(str(tmp_path), str(agent_json))
                logger.info(
                    "Removed %s from system_prompt_files in %s/agent.json",
                    PROTOCOL_FILENAME, ws_dir.name,
                )
            removed += 1

    return removed


def main():
    """Run uninstall with summary report."""
    dry_run = "--dry-run" in sys.argv
    force_symlinks = "--force-clean-symlinks" in sys.argv
    mode = "DRY-RUN" if dry_run else "EXECUTE"

    print("=" * 60)
    print(f"QwenPaw Skill Evolution — Uninstall v2.1.0 [{mode}]")
    print("=" * 60)

    stats = {
        "plugin_dirs": 0,
        "skill_artifacts": 0,
        "bin_symlinks": 0,
        "cron_tasks": 0,
        "mcp_configs": 0,
        "protocol_files": 0,
    }

    # 1. Remove skills + clean manifests (includes staged/backups/locks)
    stats["skill_artifacts"] = uninstall_skills_and_manifests(dry_run)

    # 2. Remove bin symlinks (needs plugin dir still present for target resolution)
    stats["bin_symlinks"] = uninstall_bin_symlinks(dry_run, force=force_symlinks)

    # 3. Remove cron tasks
    stats["cron_tasks"] = uninstall_cron_tasks(dry_run)

    # 4. Remove MCP config injected into agent.json files
    stats["mcp_configs"] = uninstall_mcp_config(dry_run)

    # 5. Remove protocol files + system_prompt_files references
    stats["protocol_files"] = uninstall_protocol(dry_run)

    # 6. Remove plugin directory itself (last step — other steps need it)
    stats["plugin_dirs"] = uninstall_plugin(dry_run)

    # Summary
    print("-" * 60)
    print("Removal summary:")
    for key, val in stats.items():
        label = key.replace("_", " ").title()
        print(f"  {label}: {val}")

    total = sum(stats.values())
    print(f"\nTotal items removed: {total}")

    if dry_run:
        print("\nThis was a DRY-RUN. No files were actually deleted.")
        print("Run without --dry-run to perform the actual uninstall.")
    else:
        print("\nUninstall complete.")
        # Trigger hot reload so Agent memory reflects removal
        qwenpaw_bin = shutil.which("qwenpaw")
        if qwenpaw_bin and total > 0:
            try:
                subprocess.run(
                    [qwenpaw_bin, "daemon", "reload-config"],
                    capture_output=True, text=True, timeout=5,
                )
                print("Hot reload triggered to clear cached skills.")
            except (subprocess.TimeoutExpired, Exception):
                pass
        print("Note: If hot reload didn't work, restart QwenPaw manually.")


if __name__ == "__main__":
    main()
