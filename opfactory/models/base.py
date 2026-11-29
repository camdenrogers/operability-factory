from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import yaml
from pydantic import BaseModel, ConfigDict

T = TypeVar("T", bound="YamlModel")


class YamlModel(BaseModel):
    """Pydantic model that loads from and saves to YAML. Unknown keys are errors, so typos surface."""

    model_config = ConfigDict(extra="forbid")

    @classmethod
    def load(cls: type[T], path: str | Path) -> T:
        return cls.model_validate(yaml.safe_load(Path(path).read_text()) or {})

    def to_yaml(self) -> str:
        data = self.model_dump(mode="json", exclude_none=True)
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(self.to_yaml())
