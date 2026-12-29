#!/usr/bin/env python3
"""Quiet Harbor Options - a conservative long-premium options basket.

The race is scored by MPPM(gamma=10) over five NYSE sessions, which
punishes variance far more than it rewards a single big swing.  This bot
therefore never sells an option naked and never lets one contract decide
the week:

* Long only, defined risk.  Every position is a bought call or put, so
  the worst case for a position is the premium paid for it.  Only
  underlyings the venue actually lists options on are traded (checked
  against its instruments endpoint): a first basket of sector ETFs was
  mostly refused as underlying_not_listed, which is why the candidate
  list below is the venue's listed universe, not a generic ETF list.
* Small premium budget.  The whole basket targets roughly $3,000-$4,000
  of premium on a $100,000 paper account (about 3-4% of equity), spread
  over 12 or more underlyings: US sector / regional / bond / commodity
  ETFs plus BTC and ETH crypto options on Deribit.
* Near-the-money, weeks to expiry.  US contracts expire
  2027-01-15 and crypto contracts 2027-01-29, both after the race ends
  on 2027-01-04, so theta over the race window stays modest and no
  contract can expire or be exercised mid-race.
* Direction from trend.  Each underlying gets a daily trend score
  (EMA 10 vs EMA 30 plus 20-day momentum); a positive score buys a call,
  a negative score buys a put.  Positions are opened once, then only
  risk locks trade: flatten everything at -0.80% or +1.20% from the
  starting equity, and flatten on the final afternoon so the result is
  banked in cash before the deadline instead of riding the close.

predicted.gg serves no quotes, so the bot brings its own market data:
daily closes from Yahoo Finance's public chart endpoint for the ETFs
and hourly closes from Kraken's public OHLC endpoint for BTC/ETH.
Orders go to predicted.gg's REST API with asset_class "option", US
contracts in OCC form (for example XLF270115C00050000) and crypto
contracts in Deribit form (for example BTC_USDC-29JAN27-45000-C).
Every race order is tagged client_order_id=mf1.<commit8>.<n>.

Usage:
  PREDICTED_API_KEY=... COMMIT8=<final commit, first 8 hex> \
      python3 bot.py --live --once

Without --live it is a dry run: it prints the basket it would buy and
places nothing.  The API key is read from the environment only and is
never written to disk or logged.  Bot state (order counter, whether the
basket is open, risk-lock flags) lives outside the repository.
"""

import argparse
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, time as dtime, timezone
from pathlib import Path

BASE_URL = os.environ.get("PREDICTED_BASE_URL", "https://predicted.gg").rstrip("/")
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart"
KRAKEN_OHLC = "https://api.kraken.com/0/public/OHLC"

# The venue lists US options on a small universe (verified against its
# instruments endpoint on 2026-12-29): broad ETFs, bond ETFs, leveraged
# Nasdaq ETFs and a set of mega-cap names.  Low-share-price names come
# first, because one standard contract on a $50 underlying is about
# $5,000 of share exposure and cannot dominate a $100,000 account.
US_CANDIDATES = [
    "INTC", "TQQQ", "SQQQ", "HYG", "TLT", "LQD", "ORCL", "WMT", "NVDA",
]
# Higher-share-price listed names are traded further out of the money
# (see LARGE_OTM_FRACTION), so one contract stays a small premium
# ticket with modest delta instead of a five-figure exposure.
LARGE_CANDIDATES = [
    "IWM", "GLD", "AAPL", "AMZN", "GOOGL", "PLTR", "QQQ", "SPY", "META",
]
LARGE_OTM_FRACTION = 0.06
CRYPTO_CANDIDATES = [  # (predicted prefix, Kraken pair, quantity)
    ("BTC_USDC", "XBTUSD", "0.10"),
    ("ETH_USDC", "ETHUSD", "2"),
]

US_EXPIRY = "270115"        # OCC form: 2027-01-15
CRYPTO_EXPIRY = "29JAN27"   # Deribit form: 2027-01-29
ITM_FRACTION = 0.005        # strike near the money, slightly ITM
MAX_POSITIONS = 16
MAX_SPOT_FOR_ONE_CONTRACT = 160.0
TARGET_DELTA_USD = 3000.0   # per position, approximate
MAX_CONTRACTS = 2
PREMIUM_BUDGET_USD = 4200.0

STOP_EQUITY = 99200.0       # -0.80% from the $100,000 start: flatten
TAKE_EQUITY = 101200.0      # +1.20%: bank it and stop
FINAL_FLAT_FROM = datetime(2027, 1, 4, 19, 0, tzinfo=timezone.utc)
ORDER_SPACING_SECONDS = 22  # stay inside the venue's order rate limit


# ---------------------------------------------------------------- signals

def ema(values, span):
    if not values:
        return 0.0
    k = 2.0 / (span + 1)
    out = values[0]
    for value in values[1:]:
        out = value * k + out * (1 - k)
    return out


def trend_score(closes):
    """Signed trend strength in [-1, 1] from daily (or hourly) closes."""
    if len(closes) < 35:
        return 0.0
    price = closes[-1]
    rets = [math.log(b / a) for a, b in zip(closes[-31:-1], closes[-30:])
            if a > 0 and b > 0]
    vol = statistics.pstdev(rets) if len(rets) >= 10 else 0.01
    vol = max(vol, 1e-4)
    trend = math.log(ema(closes, 10) / ema(closes, 30)) / (vol * math.sqrt(10))
    momentum = math.log(price / closes[-21]) / (vol * math.sqrt(20))
    return max(-1.0, min(1.0, math.tanh(0.6 * trend + 0.4 * momentum)))


# ------------------------------------------------------------- contracts

def strike_step(spot):
    """Listed strike increment guessed from the share price."""
    if spot >= 100:
        return 5.0
    if spot >= 25:
        return 1.0
    return 0.5


def us_option_symbol(ticker, spot, is_call, otm_fraction=None):
    """OCC symbol for a strike about ITM_FRACTION in the money, or
    otm_fraction out of the money when that is given (large underlyings)."""
    step = strike_step(spot)
    if otm_fraction is None:
        raw = spot * (1 - ITM_FRACTION) if is_call else spot * (1 + ITM_FRACTION)
        strike = math.floor(raw / step) * step if is_call else math.ceil(raw / step) * step
    else:
        raw = spot * (1 + otm_fraction) if is_call else spot * (1 - otm_fraction)
        strike = math.ceil(raw / step) * step if is_call else math.floor(raw / step) * step
    strike = max(strike, step)
    kind = "C" if is_call else "P"
    return f"{ticker}{US_EXPIRY}{kind}{int(round(strike * 1000)):08d}", strike


def crypto_option_symbol(prefix, spot, is_call):
    """Deribit-style symbol; BTC strikes step by 1000, ETH by 50."""
    step = 1000.0 if spot > 5000 else 50.0
    raw = spot * (1 - ITM_FRACTION) if is_call else spot * (1 + ITM_FRACTION)
    strike = math.floor(raw / step) * step if is_call else math.ceil(raw / step) * step
    kind = "C" if is_call else "P"
    return f"{prefix}-{CRYPTO_EXPIRY}-{int(strike)}-{kind}", strike


def estimated_premium_usd(spot, strike, is_call, multiplier, qty):
    """Rough premium: intrinsic value plus a small time-value allowance.

    Only used to keep the basket inside its premium budget; the venue
    fills at the real ask, which the account read then reflects.
    """
    intrinsic = max(spot - strike, 0.0) if is_call else max(strike - spot, 0.0)
    return (intrinsic + 0.018 * spot) * multiplier * qty


def plan_basket(us_closes, crypto_closes, held_underlyings=()):
    """Build the opening basket from {name: closes} mappings.

    Returns a list of order dicts (without client_order_id) plus a
    human-readable line per position.  Pure function: no network, no
    clock, so the tests can pin its behaviour.
    """
    orders, notes, spent = [], [], 0.0

    for ticker in US_CANDIDATES:
        if len(orders) >= MAX_POSITIONS:
            break
        if ticker in held_underlyings:
            continue
        closes = us_closes.get(ticker) or []
        if len(closes) < 35:
            continue
        spot = closes[-1]
        if spot > MAX_SPOT_FOR_ONE_CONTRACT:
            continue
        score = trend_score(closes)
        is_call = score >= 0
        symbol, strike = us_option_symbol(ticker, spot, is_call)
        qty = int(round(TARGET_DELTA_USD / (spot * 100 * 0.65)))
        qty = max(1, min(MAX_CONTRACTS, qty))
        premium = estimated_premium_usd(spot, strike, is_call, 100, qty)
        if spent + premium > PREMIUM_BUDGET_USD and len(orders) >= 10:
            continue
        spent += premium
        orders.append({"symbol": symbol, "asset_class": "option",
                       "side": "buy", "qty": str(qty), "type": "market",
                       "time_in_force": "day"})
        notes.append(f"{symbol} x{qty} score {score:+.2f} spot {spot:.2f} "
                     f"est. premium ${premium:,.0f}")

    for prefix, _pair, qty_text in CRYPTO_CANDIDATES:
        closes = crypto_closes.get(prefix) or []
        if len(closes) < 35:
            continue
        spot = closes[-1]
        score = trend_score(closes)
        is_call = score >= 0
        symbol, strike = crypto_option_symbol(prefix, spot, is_call)
        qty = float(qty_text)
        premium = estimated_premium_usd(spot, strike, is_call, 1, qty)
        if spent + premium > PREMIUM_BUDGET_USD and len(orders) >= 10:
            continue
        spent += premium
        orders.append({"symbol": symbol, "asset_class": "option",
                       "side": "buy", "qty": qty_text, "type": "market",
                       "time_in_force": "gtc"})
        notes.append(f"{symbol} x{qty_text} score {score:+.2f} "
                     f"spot {spot:,.0f} est. premium ${premium:,.0f}")

    for ticker in LARGE_CANDIDATES:
        if len(orders) >= MAX_POSITIONS:
            break
        if ticker in held_underlyings:
            continue
        closes = us_closes.get(ticker) or []
        if len(closes) < 35:
            continue
        spot = closes[-1]
        score = trend_score(closes)
        is_call = score >= 0
        symbol, strike = us_option_symbol(ticker, spot, is_call,
                                          otm_fraction=LARGE_OTM_FRACTION)
        # Out-of-the-money premium is mostly time value; allow 0.7% of
        # spot in the budget estimate.
        premium = 0.007 * spot * 100
        if spent + premium > PREMIUM_BUDGET_USD and len(orders) >= 10:
            continue
        spent += premium
        orders.append({"symbol": symbol, "asset_class": "option",
                       "side": "buy", "qty": "1", "type": "market",
                       "time_in_force": "day"})
        notes.append(f"{symbol} x1 score {score:+.2f} spot {spot:.2f} "
                     f"est. premium ${premium:,.0f} (large, OTM)")

    notes.append(f"basket: {len(orders)} positions, "
                 f"estimated premium ${spent:,.0f} of ${PREMIUM_BUDGET_USD:,.0f} budget")
    return orders, notes


# ------------------------------------------------------------------- data

def fetch_us_closes(ticker):
    url = f"{YAHOO_CHART}/{ticker}?range=6mo&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        payload = json.load(resp)
    quote = payload["chart"]["result"][0]["indicators"]["quote"][0]
    return [c for c in quote["close"] if c]


def fetch_crypto_closes(kraken_pair):
    url = f"{KRAKEN_OHLC}?pair={kraken_pair}&interval=1440"
    req = urllib.request.Request(url, headers={"User-Agent": "quiet-harbor-options/1.0"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        payload = json.load(resp)
    if payload.get("error"):
        raise RuntimeError(f"Kraken error for {kraken_pair}: {payload['error']}")
    for key, rows in payload["result"].items():
        if key == "last":
            continue
        return [float(row[4]) for row in rows]
    raise RuntimeError(f"Kraken returned no candles for {kraken_pair}")


def us_session_open(now):
    """Regular NYSE session in winter: 14:30-21:00 UTC, Mon-Fri.

    A few minutes of margin at both ends avoids the opening/closing
    quote churn; US options only fill in the regular session anyway.
    """
    if now.weekday() >= 5:
        return False
    return dtime(14, 40) <= now.timetz().replace(tzinfo=None) <= dtime(20, 50)


# -------------------------------------------------------------------- api

class Predicted:
    def __init__(self, api_key):
        self.api_key = api_key

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            BASE_URL + path, data=data, method=method,
            headers={"Authorization": f"Bearer {self.api_key}",
                     "Content-Type": "application/json",
                     "User-Agent": "quiet-harbor-options/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.load(e)
            except Exception:
                return e.code, {"code": "http_error"}

    def account(self):
        status, body = self.call("GET", "/v1/account")
        if status != 200:
            raise RuntimeError(f"account read failed: {status} {body.get('code')}")
        return body

    def positions(self):
        status, body = self.call("GET", "/v1/positions")
        if status != 200:
            raise RuntimeError(f"positions read failed: {status} {body.get('code')}")
        items = body.get("items", body if isinstance(body, list) else [])
        return {p["symbol"]: p for p in items
                if p.get("asset_class") == "option" and float(p.get("qty") or 0) != 0}


# ------------------------------------------------------------------ state

def load_state(path):
    if path.is_file():
        return json.loads(path.read_text())
    return {"counter": 0, "pending": None, "opened": False,
            "halted": False, "peak_equity": None}


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2))


class Bot:
    def __init__(self, api, commit8, state_path, live):
        self.api = api
        self.commit8 = commit8
        self.state_path = state_path
        self.state = load_state(state_path)
        self.live = live

    def save(self):
        save_state(self.state_path, self.state)

    def place(self, body):
        """Place one tagged order; persist it first so a restart replays
        the exact same client_order_id and body (idempotent)."""
        self.state["counter"] += 1
        body = dict(body)
        body["client_order_id"] = f"mf1.{self.commit8}.{self.state['counter']}"
        self.state["pending"] = body
        self.save()
        return self._send_pending()

    def _send_pending(self):
        body = self.state["pending"]
        if not body:
            return True
        if not self.live:
            print(f"[dry-run] would place {body}")
            self.state["pending"] = None
            self.save()
            return True
        status, resp = self.api.call("POST", "/v1/orders", body)
        if status in (200, 202):
            order = resp.get("order", {})
            print(f"order {body['client_order_id']} {body['side']} {body['symbol']} "
                  f"-> {order.get('status')} filled={order.get('filled_qty')}")
            self.state["pending"] = None
            self.save()
            time.sleep(ORDER_SPACING_SECONDS)
            return True
        if status == 422:
            reason = (resp.get("details") or {}).get("reason") or resp.get("code")
            print(f"order {body['client_order_id']} refused: {reason}")
            self.state["pending"] = None
            self.save()
            return False
        print(f"order {body['client_order_id']} uncertain: HTTP {status} "
              f"{resp.get('code')}; will replay the same id next step")
        return False

    def flatten(self, positions, reason):
        print(f"flattening ({reason})")
        for symbol, pos in sorted(positions.items()):
            qty = float(pos["qty"])
            if qty == 0:
                continue
            self.place({
                "symbol": symbol, "asset_class": "option",
                "side": "sell" if qty > 0 else "buy",
                "qty": f"{abs(qty):.6f}".rstrip("0").rstrip("."),
                "type": "market",
                "time_in_force": "gtc" if "_" in symbol else "day",
                "position_effect": "close",
            })

    def open_basket(self, held_underlyings=()):
        us_closes = {}
        for ticker in US_CANDIDATES + LARGE_CANDIDATES:
            try:
                us_closes[ticker] = fetch_us_closes(ticker)
            except Exception as e:
                print(f"skip {ticker}: {e}")
        crypto_closes = {}
        for prefix, pair, _qty in CRYPTO_CANDIDATES:
            try:
                crypto_closes[prefix] = fetch_crypto_closes(pair)
            except Exception as e:
                print(f"skip {prefix}: {e}")
        orders, notes = plan_basket(us_closes, crypto_closes, held_underlyings)
        for line in notes:
            print(line)
        if len(orders) < 10:
            print("fewer than 10 positions planned; not opening yet")
            return False
        for order in orders:
            self.place(order)
        self.state["opened"] = True
        self.save()
        return True

    def step(self, now):
        if self.state["pending"]:
            self._send_pending()
        if not self.live:
            return self.open_basket()
        account = self.api.account()
        equity = float(account["equity"])
        positions = self.api.positions()
        peak = max(self.state["peak_equity"] or equity, equity)
        self.state["peak_equity"] = peak
        self.save()
        print(f"{now.isoformat()} equity ${equity:,.2f} peak ${peak:,.2f} "
              f"positions {len(positions)} opened={self.state['opened']} "
              f"halted={self.state['halted']}")

        if now >= FINAL_FLAT_FROM:
            if positions and us_session_open(now):
                self.flatten(positions, "final afternoon: bank the result")
            elif positions:
                # Crypto options trade 24/7; US legs wait for the session.
                crypto = {s: p for s, p in positions.items() if "_" in s}
                if crypto:
                    self.flatten(crypto, "final afternoon (crypto legs)")
            return False
        if self.state["halted"]:
            if positions and us_session_open(now):
                self.flatten(positions, "risk lock")
            return True
        if equity <= STOP_EQUITY or equity >= TAKE_EQUITY:
            self.state["halted"] = True
            self.save()
            if positions and us_session_open(now):
                self.flatten(positions,
                             f"risk lock at equity ${equity:,.2f}")
            return True
        if not self.state["opened"]:
            if not us_session_open(now):
                print("US session closed; waiting to open the basket")
                return True
            held = {symbol.split("2")[0] for symbol in positions}
            self.open_basket(held_underlyings=held)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true",
                        help="actually place orders (default: dry run)")
    parser.add_argument("--once", action="store_true",
                        help="run a single step and exit")
    parser.add_argument("--state", default=os.environ.get(
        "BOT_STATE_PATH", str(Path.home() / ".quiet-harbor-options-state.json")))
    args = parser.parse_args()

    api_key = os.environ.get("PREDICTED_API_KEY", "")
    commit8 = os.environ.get("COMMIT8", "")
    if args.live and not api_key:
        print("PREDICTED_API_KEY is required for --live", file=sys.stderr)
        return 2
    if args.live and not (len(commit8) == 8
                          and all(c in "0123456789abcdef" for c in commit8)):
        print("COMMIT8 must be the first 8 hex chars of the final commit",
              file=sys.stderr)
        return 2
    if not commit8:
        commit8 = "dryrun00"

    bot = Bot(Predicted(api_key), commit8, Path(args.state), args.live)
    while True:
        now = datetime.now(timezone.utc)
        try:
            keep_going = bot.step(now)
        except Exception as e:
            print(f"step failed: {e}", file=sys.stderr)
            keep_going = now < FINAL_FLAT_FROM
        if args.once or not keep_going:
            return 0
        time.sleep(900)


if __name__ == "__main__":
    raise SystemExit(main())
