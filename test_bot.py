#!/usr/bin/env python3
"""Offline checks for Quiet Harbor Options (no network, no orders)."""

import math
from datetime import datetime, timezone

import bind
import bot


def series(start, daily, n=90):
    return [start * (1 + daily) ** i for i in range(n)]


def test_trend_direction():
    assert bot.trend_score(series(50, 0.004)) > 0.3
    assert bot.trend_score(series(50, -0.004)) < -0.3
    assert abs(bot.trend_score([50.0] * 90)) < 0.01


def test_us_symbols():
    symbol, strike = bot.us_option_symbol("XLF", 52.0, True)
    assert symbol == "XLF270115C00051000", symbol
    assert strike == 51.0
    symbol, strike = bot.us_option_symbol("XLF", 52.0, False)
    assert symbol == "XLF270115P00053000", symbol
    assert strike == 53.0
    symbol, _ = bot.us_option_symbol("IEF", 95.0, True)
    assert symbol == "IEF270115C00094000", symbol


def test_crypto_symbols():
    symbol, strike = bot.crypto_option_symbol("BTC_USDC", 48200.0, True)
    assert symbol == "BTC_USDC-29JAN27-47000-C", symbol
    assert strike == 47000.0
    symbol, strike = bot.crypto_option_symbol("ETH_USDC", 1544.0, False)
    assert symbol == "ETH_USDC-29JAN27-1600-P", symbol
    assert strike == 1600.0


def test_basket_is_conservative():
    us = {ticker: series(45 + 3 * i, 0.003 if i % 2 else -0.003)
          for i, ticker in enumerate(bot.US_CANDIDATES)}
    us.update({ticker: series(300 + 40 * i, 0.003 if i % 2 else -0.003)
               for i, ticker in enumerate(bot.LARGE_CANDIDATES)})
    crypto = {"BTC_USDC": series(30000, 0.005),
              "ETH_USDC": series(1000, -0.005)}
    orders, notes = bot.plan_basket(us, crypto)
    assert len(orders) >= 12, notes
    assert all(o["asset_class"] == "option" for o in orders)
    assert all(o["side"] == "buy" for o in orders)  # long only
    assert all(int(o["qty"]) <= bot.MAX_CONTRACTS
               for o in orders if "_" not in o["symbol"])
    # Both directions appear: trend up buys calls, trend down buys puts.
    symbols = [o["symbol"] for o in orders]
    assert any("C0" in s or s.endswith("-C") for s in symbols)
    assert any("P0" in s or s.endswith("-P") for s in symbols)


def test_large_otm_symbol():
    symbol, strike = bot.us_option_symbol("SPY", 735.0, False,
                                          otm_fraction=bot.LARGE_OTM_FRACTION)
    assert symbol == "SPY270115P00690000", symbol
    assert strike == 690.0


def test_expensive_underlyings_skipped():
    us = {ticker: series(300, 0.003) for ticker in bot.US_CANDIDATES}
    orders, _ = bot.plan_basket(us, {})
    assert orders == []


def test_bind_nonce_shape():
    nonce = bind.bind_nonce(bind.SLUG, "account", "agent")
    assert nonce.startswith("mf1:")
    assert len(nonce) == 4 + 40
    assert nonce == nonce.lower()
    assert nonce != bind.bind_nonce(bind.SLUG, "account", "other")


def test_session_hours():
    # Tuesday 2026-12-29 17:00 UTC is inside the regular session.
    assert bot.us_session_open(datetime(2026, 12, 29, 17, 0,
                                        tzinfo=timezone.utc))
    # Saturday and pre-market are not.
    assert not bot.us_session_open(datetime(2027, 1, 2, 17, 0,
                                            tzinfo=timezone.utc))
    assert not bot.us_session_open(datetime(2026, 12, 29, 13, 0,
                                            tzinfo=timezone.utc))


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
    print("all checks passed")
