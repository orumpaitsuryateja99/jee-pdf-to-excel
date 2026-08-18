"""Machine-readable, resumable checkpoint (JSONL, one record per paper)."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Optional

from .config import CONFIG

_LOCK = threading.Lock()


class Checkpoint:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path or CONFIG.state_dir / "checkpoint.jsonl")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.records: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self.records[rec.get("rel_path", "")] = rec

    def done(self, rel_path: str, sha1: str, output: str | None = None) -> bool:
        rec = self.records.get(rel_path)
        if not rec or rec.get("status") != "ok":
            return False
        if rec.get("sha1") != sha1:
            return False
        out = output or rec.get("output")
        return bool(out) and Path(out).exists()

    def record(self, **kwargs: Any) -> None:
        with _LOCK:
            self.records[kwargs.get("rel_path", "")] = kwargs
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(kwargs, ensure_ascii=False, default=str) + "\n")

    def clear(self) -> None:
        self.records.clear()
        if self.path.exists():
            self.path.unlink()
