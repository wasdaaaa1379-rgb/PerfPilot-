"""Common primitives, type aliases, and RFC 8785 (JCS) canonical JSON / SHA-256 helpers."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

SCHEMA_VERSION = "2.2.0"

RotationDeg = Literal[0, 90, 180, 270]
LocalSide = Literal["north", "south", "east", "west", "top"]
BoardEdge = Literal["any", "top", "bottom", "left", "right"]
ViewSide = Literal["top", "bottom_mirror"]


class PerfModel(BaseModel):
    """Base Pydantic v2 model with strict extra-field rejection by default."""

    model_config = ConfigDict(extra="forbid")


class GridPoint(PerfModel):
    """Integer hole coordinate on the perfboard (front-up, top-left is (0, 0), +x right, +y down)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    x: int
    y: int


class GridRect(PerfModel):
    """Axis-aligned integer grid rectangle."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    x_min: int
    y_min: int
    x_max: int
    y_max: int

    @model_validator(mode="after")
    def _validate_bounds(self) -> GridRect:
        if self.x_min > self.x_max:
            raise ValueError(f"GridRect x_min ({self.x_min}) > x_max ({self.x_max})")
        if self.y_min > self.y_max:
            raise ValueError(f"GridRect y_min ({self.y_min}) > y_max ({self.y_max})")
        return self


class PointMM(PerfModel):
    """2D coordinate in millimeters."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    x_mm: float
    y_mm: float


class RectMM(PerfModel):
    """2D axis-aligned bounding box in millimeters."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    x_min: float
    y_min: float
    x_max: float
    y_max: float

    @model_validator(mode="after")
    def _validate_bounds(self) -> RectMM:
        if self.x_min > self.x_max:
            raise ValueError(f"RectMM x_min ({self.x_min}) > x_max ({self.x_max})")
        if self.y_min > self.y_max:
            raise ValueError(f"RectMM y_min ({self.y_min}) > y_max ({self.y_max})")
        return self


def _normalize_jcs_value(value: Any) -> Any:
    """Recursively normalize values for deterministic RFC 8785 (JCS)-style JSON serialization."""
    if isinstance(value, BaseModel):
        return _normalize_jcs_value(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(k): _normalize_jcs_value(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_normalize_jcs_value(item) for item in value]
    if isinstance(value, set):
        normalized = [_normalize_jcs_value(item) for item in value]
        return sorted(normalized, key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False))
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError("NaN and Infinity are not allowed in RFC 8785 canonical JSON")
        if value == 0.0:
            return 0
        if value.is_integer() and abs(value) <= 9007199254740991:
            return int(value)
        return float(repr(value))
    raise TypeError(f"Unsupported type for canonical JSON serialization: {type(value)!r}")


def canonical_json_dumps(obj: Any) -> str:
    """Serialize an object to deterministic RFC 8785 (JCS)-style compact UTF-8 JSON."""
    normalized = _normalize_jcs_value(obj)
    return json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def compute_sha256_jcs(payload: Any) -> str:
    """Compute SHA-256 hex digest of RFC 8785 canonical JSON representation."""
    canonical = canonical_json_dumps(payload).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
