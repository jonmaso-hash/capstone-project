"""Shared test helpers for the Zelda catalog."""
from unittest import mock


def all_zelda_products_available():
    """Class/method decorator: run as if no product were Coming Soon.

    The checkout, price and credit mechanics for Coming Soon products are kept
    for Zelda 2.0, so their existing tests run with the launch gate lifted. The
    gate itself is covered by billing/tests_zelda_launch_availability.py.
    """
    return mock.patch('billing.zelda_catalog.COMING_SOON_PRODUCTS', frozenset())
