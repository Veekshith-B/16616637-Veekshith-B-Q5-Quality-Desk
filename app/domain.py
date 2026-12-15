"""Pure domain rules: measurement parsing, classification, outliers."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from .db import PASS, REWORK, SCRAP


class DeskError(Exception):
    """Domain/API error with a stable status code and structured detail."""

    def __init__(self, status_code: int, code: str, message: str, **extra: Any) -> None:
        self.status_code = status_code
        self.detail = {"code": code, "message": message, **extra}
        super().__init__(message)


def parse_measurement(value: Any) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise DeskError(422, "INVALID_MEASUREMENT", "measured_mm must be a number")
    if isinstance(value, (int, float, Decimal)):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise DeskError(422, "INVALID_MEASUREMENT", "measured_mm must be a number")
    if not text or len(text) > 64:
        raise DeskError(422, "INVALID_MEASUREMENT", "measured_mm must be a finite decimal number")
    try:
        measured = Decimal(text)
    except InvalidOperation:
        raise DeskError(422, "INVALID_MEASUREMENT", "measured_mm must be a finite decimal number")
    if not measured.is_finite():
        raise DeskError(422, "INVALID_MEASUREMENT", "measured_mm must be a finite decimal number")
    if measured < 0:
        raise DeskError(422, "INVALID_MEASUREMENT", "measured_mm must not be negative")
    return measured


def classify(spec: Mapping[str, Any], measured: Decimal) -> str:
    if measured < 0:
        raise DeskError(422, "INVALID_MEASUREMENT", "measured_mm must not be negative")
    pass_low = Decimal(str(spec["pass_low"]))
    pass_high = Decimal(str(spec["pass_high"]))
    if pass_low <= measured <= pass_high:
        return PASS
    if spec["rework_low"] is not None and spec["rework_high"] is not None:
        rework_low = Decimal(str(spec["rework_low"]))
        rework_high = Decimal(str(spec["rework_high"]))
        if rework_low <= measured <= rework_high:
            return REWORK
    return SCRAP


def is_outlier(spec: Mapping[str, Any], measured: Decimal) -> bool:
    """True when a value is more than 10x the pass band away from nominal."""
    nominal = Decimal(str(spec["nominal"]))
    band = Decimal(str(spec["pass_high"])) - Decimal(str(spec["pass_low"]))
    if band <= 0:
        band = Decimal("0.001")
    return abs(measured - nominal) > (band * Decimal("10"))


def decimal_text(value: Decimal) -> str:
    return format(value, "f")
