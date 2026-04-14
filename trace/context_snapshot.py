# -*- coding: utf-8 -*-
"""Context snapshot — extract structured context from session traces.

Extracts from:
1. agent.json active_model info
2. memory/*.md error reflections
3. Session trace files (sessions/*.jsonl)
4. Explicit <context> parameter from main agent

Output: ContextData with commands, errors, files, decisions, skill_hints.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class ContextData:
    """Structured context extracted from a session."""
    commands: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    skill_hints: list[str] = field(default_factory=list)
    platform: str = ""  # sys.platform
    skill_name: str = ""
    session_id: str = ""


class ContextSnapshot:
    """Extract structured context from agent session traces."""

    # Patterns for extracting structured info from text
    COMMAND_PATTERNS = [
        re.compile(r"`(?:\$ )?([\w][\w./_-]+(?:\s+[\w./_-]+)*)`"),  # Inline code
        re.compile(r"^(?:\$ |# )\s*(.+)$", re.MULTILINE),  # Command lines
    ]

    ERROR_PATTERNS = [
        re.compile(r"(Error|Exception|Failed|失败|错误|报错)[:\uff1a]?\s*(.+)$", re.MULTILINE),
        re.compile(r"Traceback \(most recent call last\):", re.MULTILINE),
        re.compile(r"ModuleNotFoundError|ImportError|KeyError|AttributeError"),
        re.compile(r"command not found|No such file or directory"),
    ]

    FILE_PATTERNS = [
        re.compile(r"(/[^\s`]{2,})"),  # File paths
        re.compile(r"`([^`]+\.(?:py|json|yaml|yml|md|toml|cfg|ini|conf|sh|txt))`"),
    ]

    DECISION_PATTERNS = [
        re.compile(r"(选择|决定|决策|decision|chose|decided)[:\uff1a]?\s*(.+)$", re.MULTILINE),
        re.compile(r"##\s*.*决策.*\n(.*?)(?=##|$)", re.DOTALL),
    ]

    SKILL_HINT_PATTERNS = [
        re.compile(r"(需要安装|依赖|require|需要)[:\uff1a]?\s*(.+)$", re.MULTILINE),
        re.compile(r"##\s*.*经验.*\n(.*?)(?=##|$)", re.DOTALL),
        re.compile(r"##\s*.*踩坑.*\n(.*?)(?=##|$)", re.DOTALL),
        re.compile(r"##\s*.*反思.*\n(.*?)(?=##|$)", re.DOTALL),
    ]

    def extract(
        self,
        session_id: str = "",
        skill_name: str = "",
        context_text: str = "",
        workspace: Path | None = None,
    ) -> ContextData:
        """Extract structured context from session traces.

        Args:
            session_id: Session identifier.
            skill_name: Target skill name.
            context_text: Raw <context> snippet from main agent.
            workspace: Agent workspace path.

        Returns:
            ContextData with extracted structured information.
        """
        import sys
        data = ContextData(
            session_id=session_id,
            skill_name=skill_name,
            platform=sys.platform,
        )

        # 1. Parse explicit context text if provided
        if context_text:
            self._parse_context_text(context_text, data)

        # 2. Scan memory/*.md for reflections
        if workspace:
            self._scan_memory(workspace, skill_name, data)

        # 3. Try session trace files
        if workspace and session_id:
            self._scan_session_trace(workspace, session_id, data)

        # Deduplicate
        data.commands = list(dict.fromkeys(data.commands))
        data.errors = list(dict.fromkeys(data.errors))
        data.files = list(dict.fromkeys(data.files))
        data.decisions = list(dict.fromkeys(data.decisions))
        data.skill_hints = list(dict.fromkeys(data.skill_hints))

        logger.info(
            f"ContextSnapshot: extracted {len(data.commands)} commands, "
            f"{len(data.errors)} errors, {len(data.files)} files "
            f"for skill={skill_name}"
        )
        return data

    def from_skill_evolution(
        self,
        skill_text: str,
        memory_dir: Path | None = None,
    ) -> ContextData:
        """Extract context specifically for skill evolution.

        Focuses on error patterns and hints from memory files.

        Args:
            skill_text: Current SKILL.md content.
            memory_dir: Path to memory/*.md directory.

        Returns:
            ContextData focused on evolution-relevant context.
        """
        data = ContextData(skill_name=self._extract_skill_name(skill_text))

        if memory_dir and memory_dir.is_dir():
            self._scan_memory(memory_dir, data.skill_name, data)

        # Extract hints from skill text itself (require_bins, etc.)
        self._extract_skill_hints(skill_text, data)

        return data

    # ---- Internal methods ----

    def _parse_context_text(self, text: str, data: ContextData):
        """Parse explicit <context> snippet."""
        # Extract commands
        for pattern in self.COMMAND_PATTERNS:
            for m in pattern.finditer(text):
                cmd = m.group(1) or m.group(0)
                if cmd and len(cmd) > 2:
                    data.commands.append(cmd.strip())

        # Extract errors
        for pattern in self.ERROR_PATTERNS:
            for m in pattern.finditer(text):
                error_text = m.group(0)
                if m.lastindex and m.group(m.lastindex):
                    error_text = f"{m.group(0)}: {m.group(m.lastindex)}"
                data.errors.append(error_text.strip()[:300])

        # Extract file paths
        for pattern in self.FILE_PATTERNS:
            for m in pattern.finditer(text):
                path = m.group(1)
                if path and len(path) > 3 and not path.startswith("http"):
                    data.files.append(path.strip())

        # Extract decisions
        for pattern in self.DECISION_PATTERNS:
            for m in pattern.finditer(text):
                decision = m.group(m.lastindex) if m.lastindex else m.group(0)
                data.decisions.append(decision.strip()[:200])

        # Extract skill hints
        for pattern in self.SKILL_HINT_PATTERNS:
            for m in pattern.finditer(text):
                hint = m.group(m.lastindex) if m.lastindex else m.group(0)
                data.skill_hints.append(hint.strip()[:300])

    def _scan_memory(
        self, workspace: Path, skill_name: str, data: ContextData,
    ):
        """Scan memory/*.md files for relevant reflections."""
        memory_dir = workspace / "memory"
        if not memory_dir.is_dir():
            return

        # Read recent memory files (last 7 days)
        import datetime
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=7)

        for mf in sorted(memory_dir.glob("*.md")):
            try:
                text = mf.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            # Check if this file mentions the skill
            if skill_name and skill_name.lower() not in text.lower():
                continue

            # Extract error reflections
            error_sections = re.findall(
                r"##\s*.*(?:踩坑|错误|失败|Error|Failed).*\n(.*?)(?=##|$)",
                text, re.DOTALL,
            )
            for section in error_sections:
                data.errors.append(section.strip()[:500])

            # Extract experience reflections
            exp_sections = re.findall(
                r"##\s*.*(?:经验|反思|Evolution|改进).*\n(.*?)(?=##|$)",
                text, re.DOTALL,
            )
            for section in exp_sections:
                data.skill_hints.append(section.strip()[:500])

    def _scan_session_trace(
        self, workspace: Path, session_id: str, data: ContextData,
    ):
        """Scan session trace JSONL files."""
        sessions_dir = workspace / "sessions"
        trace_file = sessions_dir / f"{session_id}.jsonl"

        if not trace_file.exists():
            # Try finding by partial match
            if sessions_dir.is_dir():
                matches = list(sessions_dir.glob(f"*{session_id}*"))
                if matches:
                    trace_file = matches[0]
                else:
                    return
            else:
                return

        try:
            with open(trace_file, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                        self._process_trace_entry(entry, data)
                    except json.JSONDecodeError:
                        continue
        except (OSError, UnicodeDecodeError) as e:
            logger.warning(f"Failed to read session trace: {e}")

    def _process_trace_entry(self, entry: dict, data: ContextData):
        """Process a single trace entry."""
        # Extract tool calls (shell commands)
        tool_use = entry.get("tool_use", {})
        if tool_use.get("name") in ("bash", "shell", "execute"):
            cmd = tool_use.get("input", {}).get("command", "")
            if cmd:
                data.commands.append(cmd[:200])

        # Extract errors
        if entry.get("type") == "error" or entry.get("is_error"):
            error_msg = str(entry.get("message", entry.get("error", "")))
            if error_msg:
                data.errors.append(error_msg[:300])

        # Extract file operations
        for tool_name in ("write", "edit", "read", "file_edit"):
            if tool_use.get("name") == tool_name:
                fpath = tool_use.get("input", {}).get("file_path", "")
                if fpath:
                    data.files.append(fpath)

    def _extract_skill_name(self, skill_text: str) -> str:
        """Extract skill name from frontmatter."""
        match = re.match(r"^---\n(.*?)\n---", skill_text, re.DOTALL)
        if match:
            for line in match.group(1).split("\n"):
                if line.startswith("name:"):
                    return line.split(":", 1)[1].strip().strip('"').strip("'")
        return ""

    def _extract_skill_hints(self, skill_text: str, data: ContextData):
        """Extract dependency hints from SKILL.md frontmatter."""
        match = re.match(r"^---\n(.*?)\n---", skill_text, re.DOTALL)
        if match:
            fm = match.group(1)
            for field_name in ("require_bins", "require_envs"):
                m = re.search(rf"{field_name}:\s*\[([^\]]*)\]", fm)
                if m:
                    for item in m.group(1).split(","):
                        item = item.strip().strip('"').strip("'")
                        if item:
                            data.skill_hints.append(f"requires {field_name}: {item}")
