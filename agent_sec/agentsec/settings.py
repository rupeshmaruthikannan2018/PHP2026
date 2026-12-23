"""Choices made in the panel. Holds no secrets."""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel, ValidationError


class Settings(BaseModel):
    promptshield: str = ""  # project folder; empty means off
    report_to: str = ""  # address that also receives the report and audit log

    @classmethod
    def load(cls, folder: Path) -> "Settings":
        try:
            s = cls.model_validate_json((folder / "settings.json").read_text("utf-8"))
        except (OSError, ValidationError):
            s = cls()
        if os.environ.get("AGENTSEC_PROMPTSHIELD"):
            s.promptshield = os.environ["AGENTSEC_PROMPTSHIELD"]
        return s

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "settings.json").write_text(json.dumps(self.model_dump(), indent=2), "utf-8")
