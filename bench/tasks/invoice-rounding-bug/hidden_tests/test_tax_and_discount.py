"""Tax and discount amounts with fractional cents."""

import pytest

from invoice import apply_discount, tax_amount


@pytest.mark.parametrize(
    ("subtotal_cents", "rate_percent", "expected"),
    [
        (1010, 5, 51),          # 50.5 cents
        (1050, 5, 53),          # 52.5 cents
        (10, 5, 1),             # 0.5 cents
        (50, 5, 3),             # 2.5 cents
        (1005, 10, 101),        # 100.5 cents
        (1030, 5, 52),          # 51.5 cents (52 is also the even neighbour)
        (200, "8.25", 17),      # 16.5 cents at a decimal rate
        (2000, 10, 200),        # exact whole cents
    ],
)
def test_tax_amount_rounds_half_cents_up(subtotal_cents, rate_percent, expected):
    assert tax_amount(subtotal_cents, rate_percent) == expected


@pytest.mark.parametrize(
    ("amount_cents", "percent", "expected"),
    [
        (1005, 10, 101),        # 100.5 cents
        (1030, 5, 52),          # 51.5 cents
        (50, 5, 3),             # 2.5 cents
        (1010, 5, 51),          # 50.5 cents
        (10, 5, 1),             # 0.5 cents
        (200, "8.25", 17),      # 16.5 cents at a decimal rate
        (10000, 8, 800),        # exact whole cents
        (0, 10, 0),             # zero amount
    ],
)
def test_apply_discount_rounds_half_cents_up(amount_cents, percent, expected):
    assert apply_discount(amount_cents, percent) == expected


def test_tax_amount_rounds_each_half_cent_up_not_to_even():
    # "an exact half cent rounds **up**": 50.5 becomes 51 (round-half-to-even gives 50), 51.5
    # becomes 52, and 40.4 still rounds to 40.
    assert tax_amount(1010, 5) == 51
    assert tax_amount(1030, 5) == 52
    assert tax_amount(808, 5) == 40


# Each test below pins one rule prompt.md states; the comment quotes it.


@pytest.mark.parametrize("bad_rate", [-1, "-0.5", "not a rate"])
def test_negative_or_invalid_rates_still_raise_value_error(bad_rate):
    # "Keep the existing input validation and error types (negative or invalid rates raise
    # `ValueError`)."
    from invoice import invoice_totals, parse_rate_percent

    for call in (
        lambda: parse_rate_percent(bad_rate),
        lambda: tax_amount(1000, bad_rate),
        lambda: apply_discount(1000, bad_rate),
        lambda: invoice_totals(1000, bad_rate),
        lambda: invoice_totals(1000, 5, bad_rate),
    ):
        with pytest.raises(ValueError):
            call()


def test_an_amount_just_below_half_a_cent_is_rounded_once():
    # "Round only the amounts that are finalised; do not round intermediate exact arithmetic and
    # then round again."  9902 * 0.005% is exactly 0.4951 cents, which rounds to 0.
    assert tax_amount(9902, "0.005") == 0
    assert apply_discount(9902, "0.005") == 0
