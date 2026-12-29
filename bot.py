#!/usr/bin/env python3
"""Ember Perp Momentum Lever — live bot for predicted-perps-week-01.

Tournament shape (MPPM gamma=10, top 25 of the field paid, week window):
the paid bar compounds with leverage, so this bot does not diversify
steady. It concentrates in the two strongest volatility-adjusted
momentum perps (long or short by trend sign, 58/42), presses gross
exposure up a ratchet while the day and the cumulative return are
green, banks the result by shrinking hard once clear of the paid
zone, and flattens on a UTC-day stop or a giveback lock so one bad
day cannot erase the week. Orders are tranched under the 25%-of-
equity per-order cap and tagged mf1.<commit8>.<n> for repo-to-tape
verification.

Signals come from Hyperliquid public 15m candles (2h/6h/24h returns,
volatility-normalised, small funding penalty). Trades go to
predicted.gg paper perps (<BASE>-PERP.HYPERLIQUID, asset_class
crypto). The API key is read from the environment only; nothing
secret is committed.

Run:  PREDICTED_API_KEY=... RACE_COMMIT8=<8 hex> python3 bot.py
Self-check (no network, no orders):  python3 bot.py --selftest
"""
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
HL = "https://api.hyperliquid.xyz/info"
HANDLE = "ember-perp-momentum"
COINS = ["BTC", "ETH", "SOL", "XRP", "DOGE", "HYPE", "NEAR", "AAVE"]
START_EQUITY = 100000.0
RACE_END = datetime(2027, 1, 2, 23, 20, tzinfo=timezone.utc)  # flat before deadline
POLL_SEC = 300
TRANCHE = 0.22          # max fraction of equity per order (cap is 0.25)
MIN_ORDER_USD = 600.0
REBALANCE_BAND = 0.06   # ignore target drift below 6% of equity
DAY_STOP = -0.035       # UTC-day return that flattens and halts for the day
GIVEBACK_PP = 0.04      # peak-to-now cumulative giveback that locks profits
SLEEVE_STOP = -0.06     # per-position loss vs notional that cuts the sleeve
COOLDOWN_SEC = 6 * 3600
STATE_PATH = os.environ.get("BOT_STATE", "perps-week01-state.json")


def log(msg):
    print(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), msg, flush=True)


def http_json(url, payload=None, key=None, timeout=30):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Accept": "application/json", "User-Agent": "ember-perp-momentum/1.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", "replace")
        return json.loads(body) if body.strip() else {}


def fnum(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- signals

def hl_candles(coin, bars=100):
    """Last `bars` closed 15m closes for a Hyperliquid perp."""
    end = int(time.time() * 1000)
    start = end - bars * 15 * 60 * 1000
    rows = http_json(HL, {"type": "candleSnapshot",
                          "req": {"coin": coin, "interval": "15m",
                                  "startTime": start, "endTime": end}})
    closes = [fnum(r.get("c")) for r in rows if fnum(r.get("c")) > 0]
    return closes


SZ_DECIMALS = {"BTC": 5, "ETH": 4, "SOL": 2, "XRP": 0, "DOGE": 0,
               "HYPE": 2, "NEAR": 1, "AAVE": 2}


def hl_funding():
    """Hourly funding rate per coin (positive = longs pay).

    Also refreshes each coin's size decimals: predicted.gg refuses
    orders whose qty is not a multiple of 10^-szDecimals.
    """
    out = {}
    try:
        meta, ctxs = http_json(HL, {"type": "metaAndAssetCtxs"})
        for asset, ctx in zip(meta.get("universe", []), ctxs):
            out[asset.get("name")] = fnum(ctx.get("funding"))
            if asset.get("name") in SZ_DECIMALS and asset.get("szDecimals") is not None:
                SZ_DECIMALS[asset["name"]] = int(asset["szDecimals"])
    except Exception as exc:  # funding is a tie-breaker only
        log(f"funding fetch failed: {exc}")
    return out


def round_qty(coin, qty):
    """Floor a quantity to the coin's tradable increment."""
    decimals = SZ_DECIMALS.get(coin, 2)
    step = 10 ** -decimals
    return math.floor(qty / step) * step


def momentum_score(closes):
    """Volatility-adjusted 2h/6h/24h momentum; sign is the trade side."""
    if len(closes) < 97:
        return 0.0
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    vol = math.sqrt(sum(r * r for r in rets[-96:]) / 96) or 1e-9
    def horizon(bars):
        return math.log(closes[-1] / closes[-1 - bars]) / (vol * math.sqrt(bars))
    return 0.45 * horizon(8) + 0.35 * horizon(24) + 0.20 * horizon(96)


def rank_coins():
    funding = hl_funding()
    scored = []
    for coin in COINS:
        try:
            closes = hl_candles(coin)
        except Exception as exc:
            log(f"candles {coin} failed: {exc}")
            continue
        if len(closes) < 97:
            continue
        score = momentum_score(closes)
        # Paying heavy funding against the trend trims conviction a little.
        score -= 40.0 * funding.get(coin, 0.0) * (1 if score > 0 else -1)
        scored.append({"coin": coin, "score": score, "price": closes[-1]})
    scored.sort(key=lambda s: abs(s["score"]), reverse=True)
    return scored


# ---------------------------------------------------------------- account

def account_equity(key):
    doc = http_json(API + "/v1/account", key=key)
    for domain in doc.get("domains", []):
        if domain.get("domain") == "crypto_perp":
            return fnum(domain.get("domain_equity"), START_EQUITY)
    return fnum(doc.get("cash"), START_EQUITY)


def parse_positions(doc):
    """Signed qty per coin from /v1/positions, tolerant of field naming."""
    items = doc.get("items") or doc.get("positions") or []
    out = {}
    for it in items:
        symbol = str(it.get("symbol") or it.get("instrument") or "")
        coin = symbol.split("-")[0].upper()
        if coin not in COINS or "PERP" not in symbol.upper():
            continue
        qty = 0.0
        for field in ("qty", "quantity", "size", "position_qty", "amount",
                      "net_qty", "units"):
            if it.get(field) is not None:
                qty = fnum(it.get(field))
                break
        side = str(it.get("side") or it.get("direction") or "").lower()
        if side in ("short", "sell") and qty > 0:
            qty = -qty
        if qty:
            out[coin] = out.get(coin, 0.0) + qty
    return out


def fetch_positions(key):
    return parse_positions(http_json(API + "/v1/positions", key=key))


# ---------------------------------------------------------------- sizing

def gross_cap(cum_ret, day_ret):
    """Ratchet: press while green, bank once clear of the paid zone."""
    if cum_ret >= 0.20:
        return 0.0            # banked: stay flat, protect the print
    if cum_ret >= 0.16:
        return 0.25
    if cum_ret >= 0.13:
        return 0.60
    cap = 1.40
    if day_ret >= 0.01:
        cap = 1.90
    if cum_ret >= 0.04:
        cap = 2.40
    if cum_ret >= 0.08:
        cap = 2.80
    if day_ret <= -0.015:
        cap = min(cap, 0.90)  # bleeding day: de-risk before the day stop
    return cap


def targets(ranked, equity, cap, cooldowns, now):
    """Target signed USD notional per coin: top-2 momentum, 58/42."""
    picks = [r for r in ranked if cooldowns.get(r["coin"], 0) <= now][:2]
    weights = [0.58, 0.42]
    out = {}
    for pick, weight in zip(picks, weights):
        side = 1.0 if pick["score"] >= 0 else -1.0
        out[pick["coin"]] = side * weight * cap * equity
    return out, picks


# ---------------------------------------------------------------- orders

class Trader:
    def __init__(self, key, commit8, state):
        self.key = key
        self.commit8 = commit8
        self.state = state

    def order(self, coin, delta_usd, price):
        """Market order for a signed USD delta, tranched under the cap."""
        if price <= 0 or abs(delta_usd) < MIN_ORDER_USD:
            return 0.0
        qty = round_qty(coin, abs(delta_usd) / price)
        if qty <= 0:
            return 0.0
        self.state["seq"] = self.state.get("seq", 1000) + 1
        tag = f"mf1.{self.commit8}.{self.state['seq']}"
        payload = {
            "client_order_id": tag,
            "symbol": f"{coin}-PERP.HYPERLIQUID",
            "asset_class": "crypto",
            "side": "buy" if delta_usd > 0 else "sell",
            "type": "market",
            "qty": f"{qty:.8f}",
            "time_in_force": "gtc",
        }
        try:
            doc = http_json(API + "/v1/orders", payload=payload, key=self.key)
        except urllib.error.HTTPError as exc:
            log(f"order {tag} {coin} rejected {exc.code}: "
                f"{exc.read().decode('utf-8', 'replace')[:300]}")
            return 0.0
        order = doc.get("order") or {}
        log(f"order {tag} {payload['side']} {coin} ${abs(delta_usd):,.0f} "
            f"qty={qty:.6f} status={order.get('status')} "
            f"filled={order.get('filled_qty')}")
        return delta_usd

    def move_toward(self, coin, current_usd, target_usd, price, equity):
        """Close first if flipping, then tranche toward the target."""
        delta = target_usd - current_usd
        if abs(delta) < max(MIN_ORDER_USD, REBALANCE_BAND * equity):
            return
        if current_usd and target_usd and (current_usd > 0) != (target_usd > 0):
            self.order(coin, -current_usd, price)   # flatten the old side
            delta = target_usd
            current_usd = 0.0
        step_cap = TRANCHE * equity
        while abs(delta) >= MIN_ORDER_USD:
            step = max(-step_cap, min(step_cap, delta))
            if not self.order(coin, step, price):
                break
            delta -= step
            if abs(delta) < MIN_ORDER_USD:
                break


# ---------------------------------------------------------------- state

def load_state():
    try:
        with open(STATE_PATH) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"seq": 1000, "day": "", "day_open_equity": START_EQUITY,
                "peak_cum": 0.0, "halt_until": 0, "cooldowns": {},
                "entry_px": {}}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh)
    os.replace(tmp, STATE_PATH)


# ---------------------------------------------------------------- cycle

def cycle(trader, state):
    now = time.time()
    now_dt = datetime.now(timezone.utc)
    equity = account_equity(trader.key)
    positions = fetch_positions(trader.key)
    ranked = rank_coins()
    prices = {r["coin"]: r["price"] for r in ranked}
    if not prices:
        log("no prices this cycle; holding")
        return

    day = now_dt.strftime("%Y-%m-%d")
    if state.get("day") != day:
        state["day"] = day
        state["day_open_equity"] = equity
        log(f"new UTC day {day}, open equity {equity:,.2f}")
    cum_ret = equity / START_EQUITY - 1.0
    day_ret = equity / max(state["day_open_equity"], 1.0) - 1.0
    state["peak_cum"] = max(state.get("peak_cum", 0.0), cum_ret)
    held_usd = {c: q * prices.get(c, 0.0) for c, q in positions.items()}
    gross = sum(abs(v) for v in held_usd.values()) / max(equity, 1.0)
    log(f"equity={equity:,.2f} cum={cum_ret:+.3%} day={day_ret:+.3%} "
        f"gross={gross:.2f} held={ {c: round(v) for c, v in held_usd.items()} } "
        f"top={[(r['coin'], round(r['score'], 2)) for r in ranked[:3]]}")

    flatten = False
    if now_dt >= RACE_END:
        flatten = True
        log("race end reached: flattening")
    elif day_ret <= DAY_STOP:
        flatten = True
        state["halt_until"] = now + 12 * 3600
        log(f"day stop {day_ret:.3%}: flatten + halt 12h")
    elif (state["peak_cum"] >= 0.05
          and state["peak_cum"] - cum_ret >= GIVEBACK_PP):
        flatten = True
        state["halt_until"] = now + 12 * 3600
        log(f"giveback lock peak={state['peak_cum']:+.3%} now={cum_ret:+.3%}: "
            "flatten + halt 12h")

    # Sleeve stops: cut a position losing hard vs its own notional.
    entry_px = state.setdefault("entry_px", {})
    for coin, qty in list(positions.items()):
        price = prices.get(coin)
        ref = entry_px.get(coin)
        if not price or not ref:
            continue
        pnl_frac = (price / ref - 1.0) * (1 if qty > 0 else -1)
        if pnl_frac <= SLEEVE_STOP:
            log(f"sleeve stop {coin} pnl={pnl_frac:.2%}: closing, 6h cooldown")
            trader.order(coin, -qty * price, price)
            state["cooldowns"][coin] = now + COOLDOWN_SEC
            entry_px.pop(coin, None)
            positions.pop(coin, None)
            held_usd.pop(coin, None)

    if flatten or now < state.get("halt_until", 0):
        for coin, usd in held_usd.items():
            if abs(usd) >= MIN_ORDER_USD:
                trader.move_toward(coin, usd, 0.0, prices.get(coin, 0), equity)
                entry_px.pop(coin, None)
        return

    cap = gross_cap(cum_ret, day_ret)
    target, picks = targets(ranked, equity, cap, state["cooldowns"], now)
    log(f"cap={cap:.2f} targets={ {c: round(v) for c, v in target.items()} }")
    for coin in set(held_usd) | set(target):
        price = prices.get(coin, 0.0)
        current = held_usd.get(coin, 0.0)
        want = target.get(coin, 0.0)
        trader.move_toward(coin, current, want, price, equity)
        if want and price:
            if coin not in entry_px or (current > 0) != (want > 0):
                entry_px[coin] = price
        elif not want:
            entry_px.pop(coin, None)


def selftest():
    closes = [100.0 * (1.001 ** i) for i in range(120)]
    assert momentum_score(closes) > 0
    assert momentum_score(list(reversed(closes))) < 0
    assert gross_cap(0.0, 0.0) == 1.40
    assert gross_cap(0.09, 0.02) == 2.80
    assert gross_cap(0.14, 0.0) == 0.60
    assert gross_cap(0.21, 0.0) == 0.0
    assert gross_cap(0.0, -0.02) == 0.90
    ranked = [{"coin": "BTC", "score": 2.0, "price": 100.0},
              {"coin": "ETH", "score": -1.0, "price": 10.0},
              {"coin": "SOL", "score": 0.5, "price": 1.0}]
    target, picks = targets(ranked, 100000.0, 1.40, {}, 0)
    assert abs(target["BTC"] - 0.58 * 1.40 * 100000) < 1
    assert target["ETH"] < 0 and "SOL" not in target
    pos = parse_positions({"items": [
        {"symbol": "BTC-PERP.HYPERLIQUID", "qty": "0.5", "side": "long"},
        {"symbol": "ETH-PERP.HYPERLIQUID", "quantity": "10", "side": "short"},
        {"symbol": "BTC-USD", "qty": "3"}]})
    assert pos == {"BTC": 0.5, "ETH": -10.0}, pos
    assert abs(round_qty("NEAR", 12345.678) - 12345.6) < 1e-9
    assert round_qty("DOGE", 99.9) == 99.0
    print("selftest ok")


def main():
    if "--selftest" in sys.argv:
        selftest()
        return 0
    key = os.environ.get("PREDICTED_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip()
    if not key or len(commit8) != 8:
        log("PREDICTED_API_KEY and RACE_COMMIT8 (8 hex) are required")
        return 2
    state = load_state()
    trader = Trader(key, commit8, state)
    log(f"ember-perp-momentum lever starting, commit8={commit8}, "
        f"poll={POLL_SEC}s, flat by {RACE_END.isoformat()}")
    while True:
        try:
            cycle(trader, state)
        except Exception as exc:
            log(f"cycle error: {type(exc).__name__}: {exc}")
        save_state(state)
        if datetime.now(timezone.utc) >= RACE_END + _grace():
            log("past race end and flat window; exiting")
            return 0
        time.sleep(POLL_SEC)


def _grace():
    from datetime import timedelta
    return timedelta(minutes=30)


if __name__ == "__main__":
    sys.exit(main())
