"""Concurrency checks: conflicting transfers must yield exactly one receipt."""
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter

BASE = "http://127.0.0.1:18080"


def call(method, path, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def login(name):
    status, body = call("POST", "/auth/login", {"username": name, "password": "Demo-DbWorkbench-2026"})
    assert status == 200, (status, body)
    return body["token"]


def signed_run(operator, reviewer, payload):
    status, case = call("POST", "/cases", {"title": "并发复演卷", "description": "测试", "payload": payload}, operator)
    assert status == 201, (status, case)
    status, run = call("POST", f"/cases/{case['id']}/runs", {"parameter": 6}, operator)
    assert status == 202, (status, run)
    for _ in range(100):
        status, detail = call("GET", f"/runs/{run['id']}", token=operator)
        if detail["status"] != "queued":
            break
        time.sleep(0.1)
    assert detail["status"] == "done", detail
    status, review = call("POST", f"/runs/{run['id']}/review", {"note": "同意交接"}, reviewer)
    assert status == 201, (status, review)
    return run["id"]


def race(requests, token):
    results = [None] * len(requests)
    barrier = threading.Barrier(len(requests))

    def worker(index, body):
        barrier.wait()
        results[index] = call("POST", "/handover/runs/__RUN__/transfers".replace("__RUN__", str(hello.run_id)), body, token)

    hello = hello_ref[0]
    threads = [threading.Thread(target=worker, args=(i, body)) for i, body in enumerate(requests)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


failed = False


def check(label, condition, extra=""):
    global failed
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if not condition else ""))
    if not condition:
        failed = True


class Ref:
    pass


hello_ref = [Ref()]
operator = login("operator")
reviewer = login("reviewer")
viewer = login("viewer")
north = {"tickets": [
    {"id": "N001", "workshop": "北间", "code": "ÉCLAT-27", "serial": 1},
    {"id": "N002", "workshop": "北间", "code": "eclat-27", "serial": 2},
    {"id": "N003", "workshop": "北间", "code": "OPAL-4", "serial": 3},
    {"id": "W001", "workshop": "西间", "code": "eclat-27", "serial": 4},
]}

# A. Same ticket, different receipt keys, two workshops: exactly one wins.
hello_ref[0].run_id = signed_run(operator, reviewer, north)
results = race([
    {"receipt_key": "race-a-000001", "moves": [{"ticket_id": "N001", "expected_workshop": "北间", "to_workshop": "南间"}]},
    {"receipt_key": "race-a-000002", "moves": [{"ticket_id": "N001", "expected_workshop": "北间", "to_workshop": "东间"}]},
], operator)
codes = Counter(status for status, _ in results)
check("same-ticket race yields one acceptance", codes[201] == 1 and codes[409] == 1, results)

# B. Same ticket, same receipt key: one move, one replayed receipt.
hello_ref[0].run_id = signed_run(operator, reviewer, north)
body = {"receipt_key": "race-b-000001", "moves": [{"ticket_id": "N002", "expected_workshop": "北间", "to_workshop": "南间"}]}
results = race([body, body, body, body], operator)
receipts = [payload for status, payload in results if status in (200, 201)]
check("same-key race returns every retry", len(receipts) == 4, results)
check("same-key race moves once", len({receipt["id"] for receipt in receipts}) == 1 and sum(not r["replayed"] for r in receipts) == 1, receipts)
status, sheet = call("GET", f"/handover/runs/{hello_ref[0].run_id}", token=viewer)
check("same-key race transfer_count one", {t["ticket_id"]: t for t in sheet["tickets"]}["N002"]["transfer_count"] == 1, sheet)

# C. Two tickets racing into the same workshop slot with equal numbers: one batch wins.
hello_ref[0].run_id = signed_run(operator, reviewer, north)
results = race([
    {"receipt_key": "race-c-000001", "moves": [{"ticket_id": "N001", "expected_workshop": "北间", "to_workshop": "南间"}]},
    {"receipt_key": "race-c-000002", "moves": [{"ticket_id": "W001", "expected_workshop": "西间", "to_workshop": "南间"}]},
], operator)
codes = Counter(status for status, _ in results)
check("same-slot race yields one acceptance", codes[201] == 1 and codes[409] == 1, results)
status, sheet = call("GET", f"/handover/runs/{hello_ref[0].run_id}", token=viewer)
landed = [t for t in sheet["tickets"] if t["workshop"] == "南间"]
check("same-slot race keeps one arrival", len(landed) == 1, landed)

# D. Unrelated tickets racing are all accepted.
hello_ref[0].run_id = signed_run(operator, reviewer, north)
results = race([
    {"receipt_key": "race-d-000001", "moves": [{"ticket_id": "N001", "expected_workshop": "北间", "to_workshop": "南间"}]},
    {"receipt_key": "race-d-000002", "moves": [{"ticket_id": "N002", "expected_workshop": "北间", "to_workshop": "东间"}]},
    {"receipt_key": "race-d-000003", "moves": [{"ticket_id": "N003", "expected_workshop": "北间", "to_workshop": "西间"}]},
    {"receipt_key": "race-d-000004", "moves": [{"ticket_id": "W001", "expected_workshop": "西间", "to_workshop": "东间"}]},
], operator)
codes = Counter(status for status, _ in results)
check("unrelated race all accepted", codes[201] == 4, results)
status, sheet = call("GET", f"/handover/runs/{hello_ref[0].run_id}", token=viewer)
check("unrelated race all moved", all(t["transfer_count"] == 1 for t in sheet["tickets"]), sheet)

# E. A stale retry, after another move, is refused but original receipt is recoverable.
hello_ref[0].run_id = signed_run(operator, reviewer, north)
status, first = call("POST", f"/handover/runs/{hello_ref[0].run_id}/transfers", {
    "receipt_key": "race-e-000001", "moves": [{"ticket_id": "N001", "expected_workshop": "北间", "to_workshop": "南间"}],
}, operator)
check("first move accepted", status == 201, first)
status, second = call("POST", f"/handover/runs/{hello_ref[0].run_id}/transfers", {
    "receipt_key": "race-e-000002", "moves": [{"ticket_id": "N001", "expected_workshop": "南间", "to_workshop": "东间"}],
}, operator)
check("second move accepted", status == 201, second)
status, stale = call("POST", f"/handover/runs/{hello_ref[0].run_id}/transfers", {
    "receipt_key": "race-e-000003", "moves": [{"ticket_id": "N001", "expected_workshop": "北间", "to_workshop": "南间"}],
}, operator)
check("stale expectation refused", status == 409, stale)
status, recovered = call("GET", f"/handover/runs/{hello_ref[0].run_id}/receipts/race-e-000001", token=viewer)
check("lost receipt recovered by key", status == 200 and recovered["id"] == first["id"], (status, recovered))

print("FAILED" if failed else "ALL PASS")
sys.exit(1 if failed else 0)
