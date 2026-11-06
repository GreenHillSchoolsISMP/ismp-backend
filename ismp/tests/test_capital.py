"""Tests for the capital procurement rule (DH-04)."""

from decimal import Decimal

import pytest

from ismp.capital import capital_threshold, is_capital


@pytest.mark.parametrize(
    "value", [None, "", "   ", "abc", "0", "-5", "NaN", "Infinity"]
)
def test_nothing_is_capital_without_a_usable_threshold(settings, value):
    settings.CAPITAL_PROCUREMENT_THRESHOLD = value

    assert capital_threshold() is None
    assert is_capital(Decimal("999999999")) is False # noqa: FURB157


def test_the_threshold_is_read_as_a_decimal(settings):
    settings.CAPITAL_PROCUREMENT_THRESHOLD = " 5000000 "

    assert capital_threshold() == Decimal("5000000") # noqa: FURB157


@pytest.mark.parametrize(
    "cost, expected",
    [
        ("4999999.99", False),
        ("5000000", True),
        ("5000000.01", True),
        ("0", False),
    ],
)
def test_a_cost_is_capital_from_the_threshold_upwards(settings, cost, expected):
    settings.CAPITAL_PROCUREMENT_THRESHOLD = "5000000"

    assert is_capital(Decimal(cost)) is expected


def test_the_threshold_can_be_given_as_a_number(settings):
    settings.CAPITAL_PROCUREMENT_THRESHOLD = 1000

    assert is_capital(Decimal("1000.00")) is True
    assert is_capital(Decimal("999.99")) is False
