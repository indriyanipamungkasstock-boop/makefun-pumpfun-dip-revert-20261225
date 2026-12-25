"""Local synthetic-stream test for main.py (no network, no kit data).

Drives the bot over stdin/stdout with a crafted agent-fun/replay/v2 stream:
a curve that dumps 33% and then stabilises with buyers stepping back in
must earn a buy, and a +16% bounce off that buy must earn a take-profit sell.
Running the same stream twice must produce byte-identical replies.
"""

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
MINT = "DYw8jCTfwHNRJhhmFcbXvVDTqWMEVFBX6ZKUmG5CNSKK"
OTHER = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
LAMPORTS_PER_SOL = 1_000_000_000
TS = "1766632800"  # one fixed timestamp: pacing probes stay off

HELLO = {
    "type": "hello",
    "protocol": "agent-fun/replay/v2",
    "seed": "42",
    "universe": {
        "program": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",
        "quote": "SOL",
        "mayhem": "excluded",
        "exclude_cashback": True,
        "sample": {"hash": "sha256", "modulus": 1000, "residue": 7},
    },
    "capital": {"lamports": "10000000000"},
    "caps": {
        "max_open_positions": 5,
        "max_order_bps_of_real_reserve": 100,
        "max_orders_per_batch": 16,
        "shorts": False,
        "leverage": False,
    },
    "latency_slots": 2,
    "fees": {
        "protocol_bps_fallback": 95,
        "creator_bps_fallback": 30,
        "base_fee_lamports": "5000",
        "priority_fee_lamports": "100000",
        "failed_tx_bps": 200,
    },
}


def trade(slot, mint, is_buy, sol, user, vq, vt=1_000_000_000_000):
    return {
        "event": "TradeEvent",
        "mint": mint,
        "sol_amount": str(int(sol * LAMPORTS_PER_SOL)),
        "token_amount": "1000000",
        "is_buy": is_buy,
        "user": user,
        "timestamp": TS,
        "virtual_sol_reserves": str(vq),
        "virtual_quote_reserves": str(vq),
        "virtual_token_reserves": str(vt),
        "real_sol_reserves": str(5_000_000_000),
        "real_quote_reserves": str(5_000_000_000),
        "real_token_reserves": str(vt),
        "slot": slot,
    }


def create(slot, mint, vq, vt=1_000_000_000_000):
    return {
        "event": "CreateEvent",
        "mint": mint,
        "slot": slot,
        "timestamp": TS,
        "virtual_sol_reserves": str(vq),
        "virtual_quote_reserves": str(vq),
        "virtual_token_reserves": str(vt),
        "real_sol_reserves": str(0),
        "real_token_reserves": str(vt),
    }


def batch(seq, slot, events, fills=None, positions=None, cash="10000000000"):
    return {
        "type": "batch",
        "seq": seq,
        "slot": slot,
        "events": events,
        "marks": [],
        "fills": fills or [],
        "account": {"cash_lamports": cash, "positions": positions or []},
    }


def build_stream():
    """Return the input lines: hello, dump+stabilise batches, fill, bounce."""
    lines = [json.dumps(HELLO)]
    events = [create(100, MINT, 30_000_000_000)]
    # 28 sells: price falls from 30 to 20 (virtual SOL reserves, billions).
    slot = 102
    for i in range(28):
        vq = 30_000_000_000 - (i + 1) * 357_000_000
        events.append(trade(slot, MINT, False, 0.05, f"selluser{i:02d}11111111111111111111111", vq))
        slot += 2
    # 12 stabilisation trades: 9 buys, 3 sells, net +0.57 SOL, price 20 -> 21.6,
    # ending on a buy.
    stab = [
        (True, 0.08, "buyuser0111111111111111111111111111", 20_100_000_000),
        (True, 0.08, "buyuser0211111111111111111111111111", 20_400_000_000),
        (False, 0.05, "selluser2811111111111111111111111", 20_200_000_000),
        (True, 0.08, "buyuser0311111111111111111111111111", 20_600_000_000),
        (True, 0.08, "buyuser0411111111111111111111111111", 20_900_000_000),
        (False, 0.05, "selluser2911111111111111111111111", 20_700_000_000),
        (True, 0.08, "buyuser0511111111111111111111111111", 21_000_000_000),
        (True, 0.08, "buyuser0611111111111111111111111111", 21_200_000_000),
        (False, 0.05, "selluser3011111111111111111111111", 21_000_000_000),
        (True, 0.08, "buyuser0711111111111111111111111111", 21_300_000_000),
        (True, 0.08, "buyuser0811111111111111111111111111", 21_500_000_000),
        (True, 0.08, "buyuser0911111111111111111111111111", 21_600_000_000),
    ]
    for is_buy, sol, user, vq in stab:
        events.append(trade(slot, MINT, is_buy, sol, user, vq))
        slot += 2
    # One unrelated quiet curve, so iteration order is exercised.
    events.append(create(110, OTHER, 25_000_000_000))
    # Batches of 10 events.
    seq = 0
    for i in range(0, len(events), 10):
        chunk = events[i : i + 10]
        lines.append(json.dumps(batch(seq, chunk[-1]["slot"], chunk)))
        seq += 1
    return lines, seq


def run_bot(lines):
    proc = subprocess.run(
        [sys.executable, "-P", "-s", str(HERE / "main.py")],
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        env={"PYTHONHASHSEED": "0", "PATH": "/usr/bin:/bin"},
        timeout=60,
    )
    return proc


def main():
    lines, next_seq = build_stream()
    # Phase 1: feed the dump+stabilise stream, find the buy for MINT.
    proc = subprocess.Popen(
        [sys.executable, "-P", "-s", str(HERE / "main.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={"PYTHONHASHSEED": "0", "PATH": "/usr/bin:/bin"},
    )
    replies = []
    buy_cid = None
    for line in lines:
        proc.stdin.write(line + "\n")
        proc.stdin.flush()
        if '"batch"' in line:
            reply = json.loads(proc.stdout.readline())
            replies.append(reply)
            for order in reply["orders"]:
                if order["side"] == "buy" and order["mint"] == MINT:
                    buy_cid = order["client_id"]
    assert buy_cid is not None, f"no buy for the dipped mint; replies={replies}"
    print(f"entry buy seen: client_id={buy_cid}")

    # Phase 2: the buy fills, then the price bounces +16% -> take-profit sell.
    fill = {
        "client_id": buy_cid,
        "mint": MINT,
        "side": "buy",
        "status": "filled",
        "reason": None,
        "decided_slot": 180,
        "slot": 182,
        "quote_lamports": "40105000",
        "token_amount": "1900000000",
        "fee_lamports": "0",
        "tx_fee_lamports": "105000",
        "fee_fallback": False,
    }
    position = {"mint": MINT, "token_amount": "1900000000", "cost_lamports": "40105000"}
    bounce = trade(184, MINT, True, 0.10, "buyuser1011111111111111111111111111", 24_800_000_000)
    proc.stdin.write(json.dumps(batch(next_seq, 184, [bounce], fills=[fill], positions=[position])) + "\n")
    proc.stdin.flush()
    reply = json.loads(proc.stdout.readline())
    sells = [o for o in reply["orders"] if o["side"] == "sell" and o["mint"] == MINT]
    assert sells, f"no take-profit sell after the bounce; reply={reply}"
    assert sells[0]["token_amount"] == "1900000000", sells
    print(f"take-profit sell seen: {sells[0]}")

    proc.stdin.write(json.dumps({"type": "done", "seq": next_seq + 1, "account": {"cash_lamports": "10000000000", "positions": []}}) + "\n")
    proc.stdin.flush()
    proc.stdin.close()
    rc = proc.wait(timeout=30)
    assert rc == 0, f"bot exited {rc}: {proc.stderr.read()}"
    print("exit code 0")

    # Phase 3: determinism — the same stream twice gives identical replies.
    full_lines = lines + [
        json.dumps(batch(next_seq, 184, [bounce], fills=[fill], positions=[position])),
        json.dumps({"type": "done", "seq": next_seq + 1, "account": {"cash_lamports": "10000000000", "positions": []}}),
    ]
    out1 = run_bot(full_lines)
    out2 = run_bot(full_lines)
    assert out1.returncode == 0 and out2.returncode == 0, (out1.stderr, out2.stderr)
    assert out1.stdout == out2.stdout, "replies differ between identical runs"
    print(f"determinism ok: {len(out1.stdout.splitlines())} replies identical")
    print("ALL LOCAL TESTS PASSED")


if __name__ == "__main__":
    main()
