from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any


class VirtualFileSystem:
    """Stores large agent artifacts outside the LangGraph state."""

    def __init__(self, root: str | Path | None = None) -> None:
        configured_root = os.getenv("STOCK_RESEARCH_VFS_ROOT")
        self.root = Path(root or configured_root or (
            Path(__file__).resolve().parents[1] / "virtual_filesystem"
        ))

    @staticmethod
    def _safe_segment(value: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip())
        return cleaned.strip("-.") or "unknown"

    def path_for(self, *, run_id: str, agent_name: str, filename: str) -> Path:
        """Path of a file of a run, in a folder that exists."""
        destination = (
            self.root
            / "runs"
            / self._safe_segment(run_id)
            / self._safe_segment(agent_name)
            / self._safe_segment(filename)
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        return destination

    def write_json(
        self,
        *,
        run_id: str,
        agent_name: str,
        filename: str,
        payload: dict[str, Any],
    ) -> dict[str, str]:
        destination = self.path_for(run_id=run_id, agent_name=agent_name, filename=filename)
        destination.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
        return {
            "uri": f"vfs://{destination.relative_to(self.root).as_posix()}",
            "path": str(destination),
        }
