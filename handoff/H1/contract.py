"""Small executable decision table, not a network stack. Only synthetic events."""
from pathlib import Path
import json
import sys


def decide(events):
    # One authenticated relationship and one fixed offer ID, with abstract
    # payload "abc". The other nodes' decisions are out of scope.
    state = "empty"
    window = False
    disclose = True
    active = True
    room = True
    outputs = []
    commits = 0
    for op in events:
        if op == "offer":
            if window:
                result, window = "close", False
            elif not active:
                result = "stop"
            elif state == "stored":
                result = "receipt" if disclose else "decline"
            elif state in ("refused", "revoked") or not room:
                result = "decline"
            elif state == "approved":
                result, window = "accept", True
            else:
                state, result = "pending", "defer"
        elif op == "changed":
            if state == "empty":
                raise ValueError("changed assumes an existing original")
            result, window = "conflict", False
        elif op == "approve":
            if state != "pending" or not active:
                result = "stop"
            else:
                state, result = "approved", "local"
        elif op == "deny":
            if state != "pending":
                raise ValueError("deny assumes pending")
            state, result = "refused", "local"
        elif op == "revoke":
            if state in ("approved", "pending"):
                state = "revoked"
            result = "local"
        elif op == "drop":
            # Unspent durable approval survives an interrupted transport;
            # the single-connection right to send bytes does not.
            result, window = "offline", False
        elif op in ("bytes", "corrupt"):
            if not window or op == "corrupt":
                result = "close"
            elif not active:
                result = "stop"
            elif state != "approved" or not room:
                result = "decline"
            else:
                state, result = "stored", "commit"
                commits += 1
            window = False
        elif op == "ack":
            if state != "stored":
                raise ValueError("ack assumes committed")
            result = "receipt" if active and disclose else "stop"
        elif op == "hide":
            disclose, result = False, "local"
        elif op == "pin-change":
            active, result, window = False, "stop", False
        elif op == "full":
            room, result = False, "local"
        else:
            raise ValueError("unknown event: " + op)
        outputs.append(result)
    return {"trace":outputs,"state":state,"commits":commits}


if __name__ == "__main__":
    cases = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf-8"))
    if len(sys.argv) == 2 and sys.argv[1]=="--inputs":
        print(json.dumps([{"id":c["id"],"events":c["events"]} for c in cases]))
        sys.exit(0)
    if len(sys.argv) > 2:
        raise SystemExit("Usage: python contract.py [--inputs | answers.json]")
    if len(sys.argv) == 2:
        results=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
        if len(results)!=len(cases) or set(results)!={c["id"] for c in cases}:
            raise SystemExit("missing or unknown case id")
    else:
        results={c["id"]:decide(c["events"]) for c in cases}
    failed=0
    for c in cases:
        got=results[c["id"]]
        ok=got==c["expected"] and type(got["commits"]) is int
        print(c["id"], "PASS" if ok else "FAIL")
        if not ok:
            failed+=1
            print("expected",c["expected"],"got",got)
    if failed:
        raise SystemExit(1)
    print(len(cases),"matched:","candidate answers only" if len(sys.argv)==2 else "reference decisions only")
