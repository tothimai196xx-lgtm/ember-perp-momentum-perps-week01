#!/usr/bin/env python3
"""Bind-by-receipt helper for predicted-perps-week-01.

Computes the deterministic mf1: bind nonce from the competition slug,
make.fun account id and predicted.gg agent id, places the resting
far-below-touch BTC-USD limit buy that never fills, and writes
PREDICTED.json ({handle, order, receipt}) at the repo root.

Usage:
  PREDICTED_API_KEY=... python3 bind.py <handle> <agent_id> <account_id>
Re-running with the same nonce is idempotent on predicted.gg.
"""
import base64
import hashlib
import json
import os
import sys
import urllib.request

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
SLUG = "predicted-perps-week-01"


def bind_nonce(account_id, agent_id):
    preimage = ("makefun predicted bind v1\n" + SLUG + "\n"
                + account_id + "\n" + agent_id).encode()
    enc = base64.b32encode(hashlib.sha256(preimage).digest())
    return "mf1:" + enc.decode().rstrip("=").lower()[:40]


def main(argv):
    if len(argv) != 4:
        print(__doc__)
        return 2
    handle, agent_id, account_id = argv[1], argv[2], argv[3]
    key = os.environ.get("PREDICTED_API_KEY", "").strip()
    if not key:
        print("PREDICTED_API_KEY is required", file=sys.stderr)
        return 2
    nonce = bind_nonce(account_id, agent_id)
    payload = {"client_order_id": nonce, "symbol": "BTC-USD",
               "asset_class": "crypto", "side": "buy", "type": "limit",
               "qty": "0.0001", "limit_price": "1", "time_in_force": "gtc"}
    req = urllib.request.Request(
        API + "/v1/orders", data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json",
                 "User-Agent": "ember-perp-momentum/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        doc = json.loads(resp.read().decode())
    out = {"handle": handle, "order": doc["order"], "receipt": doc["receipt"]}
    with open("PREDICTED.json", "w") as fh:
        json.dump(out, fh, indent=2)
        fh.write("\n")
    print("bound", handle, "nonce", nonce)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
