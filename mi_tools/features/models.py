"""Mine-imator model-document workflow primitives.

This is the first Model Tools feature boundary. It keeps the original JSON
document (including fields not yet understood by the importer) and exposes
the existing parsed ModelFile view. Editing and serialization operations will
be added only after their Modelbench semantics are verified.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from ..core import model_geometry


class ModelDocument:
    """Loss-preserving in-memory wrapper around a Mine-imator .mimodel file."""

    def __init__(self, data: dict[str, Any], source_path: str | os.PathLike | None = None):
        if not isinstance(data, dict):
            raise ValueError("Mine-imator model data must be a JSON object")
        if not isinstance(data.get("parts"), list):
            raise ValueError("Mine-imator model data must contain a parts array")

        self._data = copy.deepcopy(data)
        self.source_path = str(Path(source_path).expanduser().absolute()) if source_path else None

    @classmethod
    def load(cls, path: str | os.PathLike) -> "ModelDocument":
        """Load a .mimodel JSON document while retaining all original fields."""
        source = Path(path).expanduser()
        with source.open("r", encoding="utf-8-sig") as handle:
            try:
                data = json.load(handle, strict=False)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "Invalid Mine-imator model JSON in %s at line %d, column %d: %s"
                    % (source, exc.lineno, exc.colno, exc.msg)
                ) from exc
        return cls(data, source_path=source)

    @classmethod
    def from_data(
        cls,
        data: dict[str, Any],
        source_path: str | os.PathLike | None = None,
    ) -> "ModelDocument":
        """Create a document from already-decoded Mine-imator model data."""
        return cls(data, source_path=source_path)

    @property
    def data(self) -> dict[str, Any]:
        """Return a defensive copy of the original document data."""
        return copy.deepcopy(self._data)

    @property
    def name(self) -> str:
        value = self._data.get("name", "")
        return value if isinstance(value, str) else ""

    @property
    def model(self) -> model_geometry.ModelFile:
        """Build the current parsed MI model view from the retained document."""
        if self.source_path:
            return model_geometry.ModelFile(
                self._data, "file", os.path.dirname(self.source_path)
            )
        return model_geometry.ModelFile.load_data(self._data)

    def clone(self) -> "ModelDocument":
        """Return an independent document retaining the same source association."""
        return type(self)(self._data, source_path=self.source_path)

    def to_data(self) -> dict[str, Any]:
        """Return a loss-preserving JSON-compatible copy for future serializers."""
        return self.data
