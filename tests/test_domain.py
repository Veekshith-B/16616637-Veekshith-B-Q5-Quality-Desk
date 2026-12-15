from __future__ import annotations

from decimal import Decimal

import pytest

from app.db import SPECS
from app.domain import DeskError, classify, is_outlier, parse_measurement

SPECS_BY_PART = {s["part_no"]: s for s in SPECS}


@pytest.mark.parametrize(
    "part_no,value,expected",
    [
        ("PN-20417", "24.985", "PASS"),
        ("PN-20417", "25.015", "PASS"),
        ("PN-20417", "25.004", "PASS"),
        ("PN-20417", "24.984", "REWORK"),
        ("PN-20417", "24.972", "REWORK"),
        ("PN-20417", "24.960", "REWORK"),
        ("PN-20417", "24.959", "SCRAP"),
        ("PN-20417", "25.016", "SCRAP"),
        ("PN-20417", "25.028", "SCRAP"),
        ("PN-20533", "41.980", "PASS"),
        ("PN-20533", "42.020", "PASS"),
        ("PN-20533", "42.021", "REWORK"),
        ("PN-20533", "42.080", "REWORK"),
        ("PN-20533", "41.979", "SCRAP"),
        ("PN-20533", "42.081", "SCRAP"),
        ("PN-20901", "0", "PASS"),
        ("PN-20901", "0.030", "PASS"),
        ("PN-20901", "0.031", "REWORK"),
        ("PN-20901", "0.060", "REWORK"),
        ("PN-20901", "0.061", "SCRAP"),
    ],
)
def test_classification_bounds(part_no, value, expected):
    assert classify(SPECS_BY_PART[part_no], Decimal(value)) == expected


@pytest.mark.parametrize("value", [-1, "-0.001", "NaN", "Infinity", "abc", "", None, True])
def test_invalid_measurements_rejected(value):
    with pytest.raises(DeskError) as exc:
        parse_measurement(value)
    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "INVALID_MEASUREMENT"


def test_exact_decimal_parsing():
    assert parse_measurement("25.004") == Decimal("25.004")
    assert parse_measurement(25.004) == Decimal("25.004")


def test_outlier_detection():
    spec = SPECS_BY_PART["PN-20417"]
    assert is_outlier(spec, Decimal("250.04")) is True
    assert is_outlier(spec, Decimal("25.028")) is False
    assert is_outlier(spec, Decimal("0")) is True
