"""End-to-end checks of ticket transfers against a real server on MySQL 8."""
import json
import sys
import urllib.error
import urllib.request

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


def fixtures():
    from src.domain.fixtures import FIXTURES
    return {item["code"]: item for item in FIXTURES}


def make_signed_run(operator, reviewer, payload, parameter=6):
    status, case = call("POST", "/cases", {
        "title": "调拨用复演卷", "description": "测试", "payload": payload,
    }, operator)
    assert status == 201, (status, case)
    status, run = call("POST", f"/cases/{case['id']}/runs", {"parameter": parameter}, operator)
    assert status == 202, (status, run)
    run_id = run["id"]
    import time
    for _ in range(100):
        status, detail = call("GET", f"/runs/{run_id}", token=operator)
        if detail["status"] != "queued":
            break
        time.sleep(0.1)
    assert detail["status"] == "done", detail
    status, review = call("POST", f"/runs/{run_id}/review", {"note": "同意交接"}, reviewer)
    assert status == 201, (status, review)
    return run_id, detail


def check(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (f"  {extra}" if not condition else ""))
    if not condition:
        global failed
        failed = True


failed = False
operator = login("operator")
reviewer = login("reviewer")
viewer = login("viewer")
north = fixtures()["SET-1124-NORTH"]["payload"]
run_id, run = make_signed_run(operator, reviewer, north)
print("run", run_id, run["result"]["summary"])

status, sheet = call("GET", f"/handover/runs/{run_id}", token=viewer)
check("handover sheet readable by viewer", status == 200 and sheet["eligible"], status)
check("signed code travels with ticket", {t["ticket_id"]: t["code"] for t in sheet["tickets"]}["N002"] == "R-N002-2", sheet)

# 1. Move one ticket to another workshop.
status, receipt = call("POST", f"/handover/runs/{run_id}/transfers", {
    "receipt_key": "key-one-0001",
    "moves": [{"ticket_id": "N002", "expected_workshop": "北间", "to_workshop": "南间"}],
}, operator)
check("move ticket to another workshop", status == 201 and receipt["moves"][0]["to_workshop"] == "南间", (status, receipt))
check("new number follows the ticket", receipt["moves"][0]["to_code"] == "R-N002-2", receipt)

status, sheet = call("GET", f"/handover/runs/{run_id}", token=viewer)
placed = {t["ticket_id"]: t for t in sheet["tickets"]}
check("lookup shows current workshop", placed["N002"]["workshop"] == "南间" and placed["N002"]["code"] == "R-N002-2", placed["N002"])
check("signed sheet unchanged in source", placed["N002"]["source_workshop"] == "北间" and placed["N002"]["source_code"] == "eclat-27", placed["N002"])

# 2. Lost receipt retried -> same receipt, no second move.
status, again = call("POST", f"/handover/runs/{run_id}/transfers", {
    "receipt_key": "key-one-0001",
    "moves": [{"ticket_id": "N002", "expected_workshop": "北间", "to_workshop": "南间"}],
}, operator)
check("retry returns original receipt", status == 201 and again["id"] == receipt["id"] and again["replayed"], (status, again))
status, sheet = call("GET", f"/handover/runs/{run_id}", token=viewer)
check("retry does not move again", {t["ticket_id"]: t for t in sheet["tickets"]}["N002"]["transfer_count"] == 1, sheet)

# 3. Retry after the ticket moved again still returns the original receipt.
status, second = call("POST", f"/handover/runs/{run_id}/transfers", {
    "receipt_key": "key-two-0002",
    "moves": [{"ticket_id": "N002", "expected_workshop": "南间", "to_workshop": "东间"}],
}, operator)
check("second move accepted", status == 201, (status, second))
status, replay = call("POST", f"/handover/runs/{run_id}/transfers", {
    "receipt_key": "key-one-0001",
    "moves": [{"ticket_id": "N002", "expected_workshop": "北间", "to_workshop": "南间"}],
}, operator)
check("old receipt still recoverable after later move", status == 201 and replay["id"] == receipt["id"] and replay["moves"][0]["to_workshop"] == "南间", (status, replay))

# 4. Same receipt key reused with a different body is refused.
status, conflict = call("POST", f"/handover/runs/{run_id}/transfers", {
    "receipt_key": "key-one-0001",
    "moves": [{"ticket_id": "N003", "expected_workshop": "北间", "to_workshop": "南间"}],
}, operator)
check("receipt key reuse with different body refused", status == 409, (status, conflict))

# 5. Number rule: W001's eclat-27 into 北间 collides with N001's ÉCLAT-27 under ai_ci.
fresh_run, _ = make_signed_run(operator, reviewer, north)
status, blocked = call("POST", f"/handover/runs/{fresh_run}/transfers", {
    "receipt_key": "key-collide-01",
    "moves": [
        {"ticket_id": "W001", "expected_workshop": "西间", "to_workshop": "北间"},
        {"ticket_id": "N003", "expected_workshop": "北间", "to_workshop": "东间"},
    ],
}, operator)
check("collision retires whole batch and names tickets", status == 409 and "N001" in blocked["detail"] and "W001" in blocked["detail"], (status, blocked))
status, sheet = call("GET", f"/handover/runs/{fresh_run}", token=viewer)
check("collision batch moved nothing", all(t["transfer_count"] == 0 for t in sheet["tickets"]), sheet)

# 5b. Two arrivals into one workshop with equal numbers are both named.
cross = {"tickets": [
    {"id": "A001", "workshop": "甲间", "code": "SAME-1", "serial": 1},
    {"id": "B001", "workshop": "乙间", "code": "same-1", "serial": 2},
]}
arrive_run, _ = make_signed_run(operator, reviewer, cross)
status, blocked = call("POST", f"/handover/runs/{arrive_run}/transfers", {
    "receipt_key": "key-collide-02",
    "moves": [
        {"ticket_id": "A001", "expected_workshop": "甲间", "to_workshop": "丙间"},
        {"ticket_id": "B001", "expected_workshop": "乙间", "to_workshop": "丙间"},
    ],
}, operator)
check("two arrivals sharing a number are both named", status == 409 and "A001" in blocked["detail"] and "B001" in blocked["detail"], (status, blocked))

# 6. Same-batch swap: each ticket takes the slot the other vacates.
fresh_run, _ = make_signed_run(operator, reviewer, north)
status, swap = call("POST", f"/handover/runs/{fresh_run}/transfers", {
    "receipt_key": "key-swap-0001",
    "moves": [
        {"ticket_id": "N001", "expected_workshop": "北间", "to_workshop": "西间"},
        {"ticket_id": "W001", "expected_workshop": "西间", "to_workshop": "北间"},
    ],
}, operator)
check("same-batch swap uses vacated workshop slots", status == 201, (status, swap))
status, sheet = call("GET", f"/handover/runs/{fresh_run}", token=viewer)
check("swap keeps numbers with tickets", {t["ticket_id"]: (t["workshop"], t["code"]) for t in sheet["tickets"]}["W001"] == ("北间", "eclat-27"), sheet)

# 7. Custom payload: two tickets in different workshops share a number; swap them.
cross = {"tickets": [
    {"id": "A001", "workshop": "甲间", "code": "SAME-1", "serial": 1},
    {"id": "B001", "workshop": "乙间", "code": "same-1", "serial": 2},
]}
swap_run, _ = make_signed_run(operator, reviewer, cross)
status, swapped = call("POST", f"/handover/runs/{swap_run}/transfers", {
    "receipt_key": "key-cross-001",
    "moves": [
        {"ticket_id": "A001", "expected_workshop": "甲间", "to_workshop": "乙间"},
        {"ticket_id": "B001", "expected_workshop": "乙间", "to_workshop": "甲间"},
    ],
}, operator)
check("cross-workshop swap of identical numbers", status == 201, (status, swapped))

# 8. Unsigned run cannot transfer.
status, case = call("POST", "/cases", {"title": "未签署卷", "description": "", "payload": north}, operator)
status, run2 = call("POST", f"/cases/{case['id']}/runs", {"parameter": 6}, operator)
import time
for _ in range(100):
    status, detail = call("GET", f"/runs/{run2['id']}", token=operator)
    if detail["status"] != "queued":
        break
    time.sleep(0.1)
status, denied = call("POST", f"/handover/runs/{run2['id']}/transfers", {
    "receipt_key": "key-unsigned-1",
    "moves": [{"ticket_id": "N001", "expected_workshop": "北间", "to_workshop": "南间"}],
}, operator)
check("unsigned run refuses transfer", status == 409, (status, denied))

# 9. Viewer cannot transfer.
status, denied = call("POST", f"/handover/runs/{run_id}/transfers", {
    "receipt_key": "key-viewer-01",
    "moves": [{"ticket_id": "N001", "expected_workshop": "北间", "to_workshop": "南间"}],
}, viewer)
check("viewer cannot transfer", status == 403, (status, denied))

# 10. Lookup shows current workshop and retains original signing run.
status, hits = call("GET", "/handover/lookup?q=N002", token=viewer)
check("lookup returns current workshop", status == 200 and any(h["run_id"] == run_id and h["workshop"] == "东间" for h in hits), (status, hits))

print("FAILED" if failed else "ALL PASS")
sys.exit(1 if failed else 0)
