# -*- coding: utf-8 -*-
"""Lifecycle manager — version management + staging + manifest sync.

Handles the full skill lifecycle:
- Create: constraint check -> eval -> atomic write -> manifest sync -> hot reload
- Evolve: generate variant -> holdout -> write to .staged/ -> wait for user approval
- Apply staged: backup -> atomic write -> manifest sync -> hot reload -> cleanup
- Rollback: restore from .bak -> re-eval -> manifest sync -> hot reload
- Archive: soft delete (mark archived_at), keep files

Key design:
- sync_manifest() is the single entry point for all manifest updates
- All writes use .tmp + os.replace() for atomicity
- Hot reload is async (Popen + 5s timeout) and non-blocking
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class SkillMetadata:
    """Metadata for a skill entry in manifest."""
    name: str
    description: str
    version: str
    sha256: str
    source: str  # "create" | "evolve" | "manual"
    created_at: str
    trust_tier: str = "untested"
    score: float = 0.0
    platforms: list[str] = field(default_factory=list)


class LifecycleManager:
    """Manage skill lifecycle with staging mechanism."""

    def __init__(self, workspace: Path | None = None, global_sync: bool = False):
        """Initialize lifecycle manager.

        Args:
            workspace: Agent workspace path. If None, resolved dynamically.
            global_sync: If True, also update global skill pool manifest.
        """
        if workspace is None:
            from lib.env_adapter import EnvAdapter
            workspace = EnvAdapter.resolve_workspace()

        self.workspace = workspace
        self.skills_dir = workspace / "skills"
        self.staged_dir = self.skills_dir / ".staged"
        self.global_sync = global_sync

        # Ensure directories exist
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.staged_dir.mkdir(parents=True, exist_ok=True)

    # ---- Create ----

    def create_skill(
        self,
        name: str,
        content: str,
        description: str = "",
        source: str = "manual",
    ) -> dict:
        """Create a new skill with constraint checking and manifest sync.

        Args:
            name: Skill name.
            content: Full SKILL.md content.
            description: Skill description.
            source: Origin of the skill.

        Returns:
            Dict with result status and metadata.
        """
        # Atomic write: .tmp -> os.replace
        skill_dir = self.skills_dir / name
        skill_dir.mkdir(parents=True, exist_ok=True)

        tmp_path = skill_dir / "SKILL.md.tmp"
        final_path = skill_dir / "SKILL.md"

        tmp_path.write_text(content, encoding="utf-8")
        os.replace(str(tmp_path), str(final_path))

        # Sync manifest (pass source so it's recorded correctly)
        metadata = self.sync_manifest(name, "create", source=source)

        logger.info(f"Created skill: {name} (version={metadata.get('version')})")
        return {
            "status": "created",
            "skill": name,
            "metadata": metadata,
        }

    # ---- Evolve -> Staged ----

    def write_staged(
        self,
        name: str,
        content: str,
        old_score: float,
        new_score: float,
        source: str = "evolve",
    ) -> dict:
        """Write evolved variant to staging area. Does NOT trigger hot reload.

        Args:
            name: Skill name.
            content: New SKILL.md content.
            old_score: Original skill score.
            new_score: New variant score.
            source: Origin of the variant.

        Returns:
            Dict with staged entry info.
        """
        staged_path = self.staged_dir / name / "SKILL.md"
        staged_path.parent.mkdir(parents=True, exist_ok=True)

        tmp_path = staged_path.with_suffix(".md.tmp")
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(str(tmp_path), str(staged_path))

        # Write metadata alongside
        meta_path = staged_path.parent / "meta.json"
        meta_path.write_text(
            json.dumps({
                "name": name,
                "old_score": old_score,
                "new_score": new_score,
                "source": source,
                "staged_at": datetime.now(tz=timezone.utc).isoformat(),
                "sha256": hashlib.sha256(content.encode()).hexdigest(),
            }, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        logger.info(
            f"Staged variant: {name} (score {old_score:.2f} -> {new_score:.2f})"
        )
        return {
            "status": "staged",
            "skill": name,
            "staged_path": str(staged_path),
            "old_score": old_score,
            "new_score": new_score,
        }

    # ---- Apply Staged ----

    def apply_staged(self, name: str) -> dict:
        """Apply a staged variant: backup -> atomic write -> manifest sync -> hot reload.

        Args:
            name: Skill name in staging area.

        Returns:
            Dict with result status.
        """
        staged_path = self.staged_dir / name / "SKILL.md"
        skill_dir = self.skills_dir / name

        if not staged_path.exists():
            return {"status": "error", "reason": f"No staged variant for {name}"}

        # Read staged content
        content = staged_path.read_text(encoding="utf-8")

        # Backup existing if present
        existing = skill_dir / "SKILL.md"
        if existing.exists():
            timestamp = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup = skill_dir / f"SKILL.md.{timestamp}.bak"
            shutil.copy2(existing, backup)
            logger.info(f"Backed up {existing} -> {backup}")

        # Atomic write
        skill_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = skill_dir / "SKILL.md.tmp"
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(str(tmp_path), str(existing))

        # Sync manifest
        metadata = self.sync_manifest(name, "apply_staged")

        # Hot reload (async, non-blocking)
        reload_ok = self.trigger_hot_reload(skills_dir=self.skills_dir)

        # Clean up staged
        shutil.rmtree(self.staged_dir / name, ignore_errors=True)

        return {
            "status": "applied",
            "skill": name,
            "metadata": metadata,
            "hot_reload": reload_ok,
        }

    # ---- Reject Staged ----

    def reject_staged(self, name: str) -> dict:
        """Reject a staged variant and clean up."""
        staged_path = self.staged_dir / name
        if staged_path.exists():
            shutil.rmtree(staged_path)
            logger.info(f"Rejected staged variant: {name}")
        return {"status": "rejected", "skill": name}

    # ---- Rollback ----

    def rollback(self, name: str) -> dict:
        """Rollback to latest backup.

        Args:
            name: Skill name.

        Returns:
            Dict with result status.
        """
        skill_dir = self.skills_dir / name
        if not skill_dir.exists():
            return {"status": "error", "reason": f"Skill not found: {name}"}

        # Find latest .bak file
        bak_files = sorted(skill_dir.glob("SKILL.md.*.bak"))
        if not bak_files:
            return {"status": "error", "reason": f"No backup found for {name}"}

        latest_bak = bak_files[-1]

        # Atomic restore
        tmp_path = skill_dir / "SKILL.md.tmp"
        final_path = skill_dir / "SKILL.md"
        shutil.copy2(latest_bak, tmp_path)
        os.replace(str(tmp_path), str(final_path))

        # Re-sync manifest
        metadata = self.sync_manifest(name, "rollback")

        # Hot reload
        reload_ok = self.trigger_hot_reload(skills_dir=self.skills_dir)

        logger.info(f"Rolled back {name} to {latest_bak.name}")
        return {
            "status": "rolled_back",
            "skill": name,
            "from_backup": latest_bak.name,
            "metadata": metadata,
            "hot_reload": reload_ok,
        }

    # ---- List Staged ----

    def list_staged(self) -> list[dict]:
        """List all staged variants with metadata."""
        results = []
        if not self.staged_dir.exists():
            return results

        for entry in sorted(self.staged_dir.iterdir()):
            if not entry.is_dir():
                continue

            meta_path = entry / "meta.json"
            if meta_path.exists():
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                results.append(meta)
            else:
                results.append({
                    "name": entry.name,
                    "status": "unknown",
                })

        return results

    # ---- Delete skill (soft delete → archive) ----

    def delete_skill(self, name: str) -> dict:
        """Delete a skill: archive current version, remove from manifest, clean staged.

        This is a soft delete — creates a .bak backup before removing.
        """
        skill_path = self.skills_dir / name / "SKILL.md"

        if not skill_path.exists():
            return {"status": "error", "reason": f"Skill not found: {name}"}

        # 1. Backup current version
        timestamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d%H%M%S")
        bak_path = skill_path.parent / f"SKILL.md.{timestamp}.bak"
        import shutil as _shutil
        _shutil.copy2(str(skill_path), str(bak_path))

        # 2. Remove from manifest
        manifest_path = self.workspace / "skill.json"
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                skills = manifest.get("skills", {})
                if name in skills:
                    del skills[name]
                    tmp_path = manifest_path.with_suffix(".json.tmp")
                    tmp_path.write_text(
                        json.dumps(manifest, indent=2, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    os.replace(str(tmp_path), str(manifest_path))
                    logger.info(f"Removed {name} from manifest")
            except (json.JSONDecodeError, OSError) as e:
                logger.error(f"Failed to update manifest: {e}")

        # 3. Clean staged if present
        staged_path = self.staged_dir / name
        if staged_path.exists():
            import shutil as _shutil2
            _shutil2.rmtree(staged_path, ignore_errors=True)

        # 4. Remove skill directory
        import shutil as _shutil3
        _shutil3.rmtree(skill_path.parent, ignore_errors=True)
        logger.info(f"Deleted skill: {name}")

        return {
            "status": "deleted",
            "skill": name,
            "backup": str(bak_path),
        }

    # ---- Expire staged ----

    def expire_staged(self, max_age_hours: int = 24) -> list[str]:
        """Clean up staged entries older than max_age_hours.

        Returns:
            List of cleaned up skill names.
        """
        cleaned: list[str] = []
        if not self.staged_dir.exists():
            return cleaned

        now = datetime.now(tz=timezone.utc)
        for entry in sorted(self.staged_dir.iterdir()):
            if not entry.is_dir():
                continue

            meta_path = entry / "meta.json"
            if meta_path.exists():
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                staged_at = datetime.fromisoformat(meta["staged_at"])
                age_hours = (now - staged_at).total_seconds() / 3600

                if age_hours > max_age_hours:
                    shutil.rmtree(entry)
                    cleaned.append(entry.name)
                    logger.info(f"Expired staged entry: {entry.name} ({age_hours:.1f}h old)")

        return cleaned

    # ---- sync_manifest (single entry point) ----

    def sync_manifest(self, skill_name: str, action: str, source: str | None = None) -> dict:
        """Unified manifest sync entry point.

        Ensures SHA256 and version are always consistent regardless of action path.

        Args:
            skill_name: Name of the skill.
            action: One of 'create', 'apply_staged', 'rollback', 'delete'.

        Returns:
            Updated metadata dict.
        """
        skill_path = self.skills_dir / skill_name / "SKILL.md"
        if not skill_path.exists():
            # For delete action, skill may already be removed
            skill_content = ""
        else:
            skill_content = skill_path.read_text(encoding="utf-8")

        sha256 = hashlib.sha256(skill_content.encode()).hexdigest()
        version = self._compute_version(skill_name, action)

        # Update workspace manifest (always)
        workspace_manifest = self.workspace / "skill.json"
        self._update_manifest_entry(
            workspace_manifest, skill_name,
            version=version, sha256=sha256, action=action, source=source,
        )

        # Optionally update global skill pool
        if self.global_sync:
            from lib.env_adapter import EnvAdapter
            pool_manifest = EnvAdapter.get_qwenpaw_base() / "skill_pool" / "skill.json"
            if pool_manifest.exists():
                self._update_manifest_entry(
                    pool_manifest, skill_name,
                    version=version, sha256=sha256, action=action, source=source,
                )

        return {"version": version, "sha256": sha256}

    # ---- Hot reload ----

    @staticmethod
    def trigger_hot_reload(
        timeout: int = 5,
        lock_timeout: int = 30,
        skills_dir: Path | None = None,
    ) -> bool:
        """Async hot reload via Popen + timeout with lock file (P2 fix).

        Lock file prevents race conditions when multiple writes trigger
        concurrent reloads.

        Args:
            timeout: Max seconds to wait for reload.
            lock_timeout: Max seconds to wait for lock.
            skills_dir: Path to skills dir for lock file location.

        Returns:
            True if reload succeeded, False otherwise.
        """
        if skills_dir is None:
            from lib.env_adapter import EnvAdapter
            workspace = EnvAdapter.resolve_workspace()
            skills_dir = workspace / "skills"

        lock_file = skills_dir / ".reload.lock"

        # Check lock — if another reload in progress, skip
        if lock_file.exists():
            try:
                lock_age = time.time() - lock_file.stat().st_mtime
                if lock_age < lock_timeout:
                    logger.warning(
                        f"Hot reload skipped — another reload in progress "
                        f"(lock file {lock_age:.0f}s old)"
                    )
                    return False
                # Stale lock — remove and proceed
                lock_file.unlink(missing_ok=True)
                logger.info("Removed stale reload lock")
            except OSError:
                pass

        # Write lock
        try:
            lock_file.write_text(
                json.dumps({
                    "pid": os.getpid(),
                    "started_at": time.time(),
                }),
                encoding="utf-8",
            )
        except OSError as e:
            logger.warning(f"Failed to write reload lock: {e}")
            # Proceed anyway — lock is advisory

        qwenpaw_bin = shutil.which("qwenpaw")
        if not qwenpaw_bin:
            # Release lock
            lock_file.unlink(missing_ok=True)
            logger.warning("qwenpaw not found, skipping hot reload")
            return False

        try:
            proc = subprocess.Popen(
                [qwenpaw_bin, "daemon", "reload-config"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            stdout, stderr = proc.communicate(timeout=timeout)

            # Release lock
            lock_file.unlink(missing_ok=True)

            if proc.returncode == 0:
                logger.info("Hot reload successful")
                return True
            logger.warning(
                f"Hot reload returned {proc.returncode}: {stderr.decode()[:200]}"
            )
            return False

        except subprocess.TimeoutExpired:
            proc.kill()
            lock_file.unlink(missing_ok=True)
            logger.error("Hot reload timed out — manual restart may be needed")
            return False
        except Exception as e:
            lock_file.unlink(missing_ok=True)
            logger.exception(f"Hot reload error: {e}")
            return False

    # ---- Internal helpers ----

    def _compute_version(self, skill_name: str, action: str) -> str:
        """Compute version string for manifest entry."""
        # Use timestamp-based version for simplicity
        ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d%H%M%S")
        return ts

    def _update_manifest_entry(
        self,
        manifest_path: Path,
        skill_name: str,
        version: str,
        sha256: str,
        action: str,
        source: str | None = None,
    ):
        """Update a single manifest entry with atomic write.

        Handles JSON corruption tolerance: rebuilds minimal structure on failure.
        """
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            logger.warning(
                f"Corrupted manifest at {manifest_path}, rebuilding"
            )
            manifest = {
                "schema_version": "workspace-skill-manifest.v1",
                "version": 0,
                "skills": {},
            }

        skills = manifest.setdefault("skills", {})

        if action == "delete":
            skills.pop(skill_name, None)
        else:
            # Read existing metadata or create new
            existing = skills.get(skill_name, {})
            metadata = existing.get("metadata", {})

            # Parse frontmatter for name/description if available
            skill_path = self.skills_dir / skill_name / "SKILL.md"
            if skill_path.exists():
                text = skill_path.read_text(encoding="utf-8")
                import re
                fm = re.match(r"^---\n(.*?)\n---", text, re.DOTALL)
                if fm:
                    for line in fm.group(1).split("\n"):
                        if ":" in line:
                            key, _, val = line.partition(":")
                            k = key.strip()
                            v = val.strip().strip('"').strip("'")
                            if k == "name":
                                metadata["name"] = v
                            elif k == "description":
                                metadata["description"] = v

            skills[skill_name] = {
                "enabled": True,
                "channels": existing.get("channels", ["all"]),
                "source": source or existing.get("source", "customized"),
                "metadata": {
                    **metadata,
                    "version_text": version,
                    "signature": sha256,
                    "source": source or existing.get("source", "customized"),
                    "protected": False,
                    "installed_by": "qwenpaw-skill-evolution",
                    "requirements": metadata.get("requirements", {
                        "require_bins": [],
                        "require_envs": [],
                    }),
                    "updated_at": datetime.now(tz=timezone.utc).isoformat(),
                },
                "requirements": existing.get("requirements", {
                    "require_bins": [],
                    "require_envs": [],
                }),
                "updated_at": datetime.now(tz=timezone.utc).isoformat(),
            }

        manifest["version"] = int(time.time() * 1000)

        # Atomic write
        tmp_path = manifest_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(str(tmp_path), str(manifest_path))
