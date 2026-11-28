from hashlib import sha256
from time import time
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import IntegrityError

from src.constants.job_state import JobState
from src.models.cases import cases
from src.models.handovers import placements, transfers
from src.models.reviews import reviews
from src.models.runs import runs
from src.services.audit import record
from src.utils.serial import canonical_json

ID_COLUMN = "工票 ID"
WORKSHOP_COLUMN = "工作间"
SOURCE_COLUMN = "原票号"
SIGNED_COLUMN = "目标票号"
ACTION_COLUMN = "动作"
KEPT = "保留"
ALIASED = "别名已验"

MYSQL = "mysql"


def _run(db, run_id):
    run = db.execute(
        select(runs, cases.c.title.label("case_title"))
        .join(cases, cases.c.id == runs.c.case_id)
        .where(runs.c.id == run_id)
    ).mappings().first()
    if run is None:
        raise HTTPException(404, "执行批次不存在")
    return dict(run)


def _review(db, run_id):
    return db.execute(select(reviews).where(reviews.c.run_id == run_id)).mappings().first()


def eligibility(run, review):
    """Why a signed run cannot hand tickets over; None when it can."""
    if run["status"] != JobState.DONE:
        return "批次尚未执行成功，不能调拨"
    if review is None:
        return "该批次尚未签署，不能调拨"
    result = run["result"] or {}
    rows = result.get("rows") or []
    if not rows:
        return "批次没有业务明细，不能调拨"
    if any(row.get(ACTION_COLUMN) not in (KEPT, ALIASED) for row in rows):
        return "该批次试写未全部通过，不能调拨"
    if result.get("metrics", {}).get("通过试写") != len(rows):
        return "该批次试写未全部通过，不能调拨"
    return None


def _signed_rows(result):
    return [
        {
            "ticket_id": row[ID_COLUMN],
            "workshop": row[WORKSHOP_COLUMN],
            "source_code": row[SOURCE_COLUMN],
            "signed_code": row[SIGNED_COLUMN],
        }
        for row in result.get("rows") or []
    ]


def _seed(db, run_id, result):
    """Materialise the signed placements once; later calls only move them."""
    count = db.scalar(select(func.count()).select_from(placements).where(placements.c.run_id == run_id))
    if count:
        return
    records = _signed_rows(result)
    try:
        with db.begin_nested():
            db.execute(insert(placements).values([
                {
                    "run_id": run_id,
                    "ticket_id": record["ticket_id"],
                    "serial": index,
                    "source_workshop": record["workshop"],
                    "source_code": record["source_code"],
                    "signed_code": record["signed_code"],
                    "workshop": record["workshop"],
                    "code": record["signed_code"],
                    "transfer_count": 0,
                    "last_transfer_id": None,
                }
                for index, record in enumerate(records, start=1)
            ]))
    except IntegrityError:
        # Another request seeded the same run first; its rows are authoritative.
        pass


def _lock_ledger(db, run_id):
    rows = db.execute(
        select(placements).where(placements.c.run_id == run_id)
        .order_by(placements.c.ticket_id).with_for_update()
    ).mappings()
    return {row["ticket_id"]: dict(row) for row in rows}


def _receipt(db, run_id, actor, key, lock=False):
    # A locking read must see the latest committed receipt rather than this
    # transaction's earlier snapshot once we have waited on another writer.
    statement = select(transfers).where(
        transfers.c.run_id == run_id, transfers.c.actor == actor, transfers.c.receipt_key == key
    )
    if lock:
        statement = statement.with_for_update()
    row = db.execute(statement).mappings().first()
    return dict(row) if row else None


def _digest(run_id, moves):
    body = {"run_id": run_id, "moves": sorted(moves, key=lambda move: move["ticket_id"])}
    return sha256(canonical_json(body)).hexdigest()


def _receipt_body(row, replayed=False):
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "actor": row["actor"],
        "created_at": row["created_at"],
        "moves": row["moves"],
        "replayed": replayed,
    }


def _replay(row, digest):
    if row["request_digest"] != digest:
        raise HTTPException(409, "回执键已用于另一批调拨，请换一个回执键")
    return _receipt_body(row, replayed=True)


def _normalise(data):
    moves = []
    for move in data.moves:
        if move.expected_workshop == move.to_workshop:
            raise HTTPException(422, f"工票 {move.ticket_id} 的目标工作间与现属工作间相同")
        moves.append({
            "ticket_id": move.ticket_id,
            "expected_workshop": move.expected_workshop,
            "to_workshop": move.to_workshop,
        })
    return moves


def _conflicts(db, rows):
    """Group the would-be final ledger by the target rule, inside MySQL itself."""
    if db.dialect.name != MYSQL:
        grouped = {}
        for ticket_id, workshop, code in rows:
            grouped.setdefault((workshop, code.casefold()), []).append(ticket_id)
        return [
            {"workshop": workshop, "code": key, "tickets": sorted(ids)}
            for (workshop, key), ids in grouped.items() if len(ids) > 1
        ]
    table = f"handover_guard_{uuid4().hex[:10]}"
    db.execute(text(f"""
        CREATE TEMPORARY TABLE {table} (
            ticket_id VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin,
            workshop VARCHAR(32) COLLATE utf8mb4_0900_bin,
            code VARCHAR(60) COLLATE utf8mb4_0900_ai_ci,
            KEY (workshop, code)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """))
    try:
        db.execute(
            text(f"INSERT INTO {table} (ticket_id, workshop, code) VALUES (:ticket_id, :workshop, :code)"),
            [{"ticket_id": ticket_id, "workshop": workshop, "code": code} for ticket_id, workshop, code in rows],
        )
        # MySQL cannot open one temporary table twice in a statement, and
        # GROUP_CONCAT would truncate long lists, so group by a window rank
        # computed under the column collations.
        found = db.execute(text(f"""
            SELECT ticket_id, workshop, code,
                   DENSE_RANK() OVER (ORDER BY workshop, code) AS bucket,
                   COUNT(*) OVER (PARTITION BY workshop, code) AS total
            FROM {table}
            ORDER BY bucket, ticket_id
        """)).mappings().all()
        conflicts = {}
        for row in found:
            if row["total"] > 1:
                bucket = conflicts.setdefault(row["bucket"], {
                    "workshop": row["workshop"], "code": row["code"], "tickets": [],
                })
                bucket["tickets"].append(row["ticket_id"])
        return list(conflicts.values())
    finally:
        db.execute(text(f"DROP TEMPORARY TABLE IF EXISTS {table}"))


def _describe(conflicts):
    return "；".join(
        f"{item['workshop']}「{item['code']}」：{'、'.join(item['tickets'])}"
        for item in conflicts
    )


def transfer(db, run_id, data, actor):
    moves = _normalise(data)
    digest = _digest(run_id, moves)

    existing = _receipt(db, run_id, actor, data.receipt_key)
    if existing is not None:
        return _replay(existing, digest)

    run = _run(db, run_id)
    reason = eligibility(run, _review(db, run_id))
    if reason:
        raise HTTPException(409, reason)

    # One writer per signed sheet: concurrent transfers of the same ticket, or
    # into the same workshop number, yield exactly one receipt. Locking the
    # run row first keeps other sheets independent and orders the row locks.
    db.execute(select(runs.c.id).where(runs.c.id == run_id).with_for_update())
    _seed(db, run_id, run["result"])
    state = _lock_ledger(db, run_id)

    existing = _receipt(db, run_id, actor, data.receipt_key, lock=True)
    if existing is not None:
        return _replay(existing, digest)

    missing = sorted(move["ticket_id"] for move in moves if move["ticket_id"] not in state)
    if missing:
        raise HTTPException(422, f"工票不属于该签署单：{'、'.join(missing)}")

    stale = sorted(
        move["ticket_id"] for move in moves
        if state[move["ticket_id"]]["workshop"] != move["expected_workshop"]
    )
    if stale:
        raise HTTPException(409, f"工票已被其他调拨移走，请刷新后重试：{'、'.join(stale)}")

    by_ticket = {move["ticket_id"]: move for move in moves}
    # Judge the number rule on the *final* ledger: a same-batch workshop swap
    # may keep a number that another moved ticket is giving up.
    final_rows = [
        (ticket_id, by_ticket[ticket_id]["to_workshop"] if ticket_id in by_ticket else row["workshop"],
         row["signed_code"])
        for ticket_id, row in state.items()
    ]
    conflicts = _conflicts(db, final_rows)
    if conflicts:
        raise HTTPException(409, f"新号在目标工作间内重复，整批退回；冲突票：{_describe(conflicts)}")

    receipt_moves = [
        {
            "ticket_id": ticket_id,
            "from_workshop": state[ticket_id]["workshop"],
            "from_code": state[ticket_id]["code"],
            "to_workshop": move["to_workshop"],
            "to_code": state[ticket_id]["signed_code"],
        }
        for ticket_id, move in sorted(by_ticket.items())
    ]
    change = db.execute(insert(transfers).values(
        run_id=run_id, actor=actor, receipt_key=data.receipt_key,
        request_digest=digest, created_at=int(time()), moves=receipt_moves,
    ))
    transfer_id = change.inserted_primary_key[0]

    # Remove the moved rows before reinserting them, so a same-batch swap can
    # reuse a number another ticket is vacating without a transient collision.
    db.execute(
        text("DELETE FROM ticket_placements WHERE run_id = :run_id AND ticket_id = :ticket_id"),
        [{"run_id": run_id, "ticket_id": ticket_id} for ticket_id in sorted(by_ticket)],
    )
    db.execute(insert(placements).values([
        {
            "run_id": run_id,
            "ticket_id": ticket_id,
            "serial": state[ticket_id]["serial"],
            "source_workshop": state[ticket_id]["source_workshop"],
            "source_code": state[ticket_id]["source_code"],
            "signed_code": state[ticket_id]["signed_code"],
            "workshop": by_ticket[ticket_id]["to_workshop"],
            "code": state[ticket_id]["signed_code"],
            "transfer_count": state[ticket_id]["transfer_count"] + 1,
            "last_transfer_id": transfer_id,
        }
        for ticket_id in sorted(by_ticket)
    ]))
    record(db, "transfer", actor, "run", run_id)

    return _receipt_body({
        "id": transfer_id, "run_id": run_id, "actor": actor,
        "created_at": int(time()), "moves": receipt_moves,
    })


def run_tickets(db, run_id):
    run = _run(db, run_id)
    review = _review(db, run_id)
    reason = eligibility(run, review)
    records = _signed_rows(run["result"] or {})
    current = {
        row["ticket_id"]: dict(row)
        for row in db.execute(select(placements).where(placements.c.run_id == run_id)).mappings()
    }
    tickets = []
    for record in sorted(records, key=lambda item: item["ticket_id"]):
        placed = current.get(record["ticket_id"])
        tickets.append({
            "ticket_id": record["ticket_id"],
            "workshop": placed["workshop"] if placed else record["workshop"],
            "code": placed["code"] if placed else record["signed_code"],
            "signed_code": record["signed_code"],
            "source_workshop": record["workshop"],
            "source_code": record["source_code"],
            "transfer_count": placed["transfer_count"] if placed else 0,
        })
    return {
        "run_id": run_id,
        "case_title": run["case_title"],
        "signed": review is not None,
        "eligible": reason is None,
        "reason": reason,
        "tickets": tickets,
    }


def receipts_for(db, run_id):
    _run(db, run_id)
    rows = db.execute(
        select(transfers).where(transfers.c.run_id == run_id).order_by(transfers.c.id.desc()).limit(100)
    ).mappings()
    return [_receipt_body(dict(row)) for row in rows]


def receipt_for(db, run_id, key):
    _run(db, run_id)
    row = db.execute(
        select(transfers).where(transfers.c.run_id == run_id, transfers.c.receipt_key == key)
    ).mappings().first()
    if row is None:
        raise HTTPException(404, "回执不存在")
    return _receipt_body(dict(row))


def lookup(db, query, run_id=None):
    statement = (
        select(runs, cases.c.title.label("case_title"))
        .join(cases, cases.c.id == runs.c.case_id)
        .where(runs.c.status == JobState.DONE)
        .order_by(runs.c.id.desc())
    )
    if run_id is not None:
        statement = statement.where(runs.c.id == run_id)
    entries = db.execute(statement.limit(100)).mappings().all()
    if not entries:
        return []
    run_ids = [entry["id"] for entry in entries]
    signed = set(db.execute(select(reviews.c.run_id).where(reviews.c.run_id.in_(run_ids))).scalars())
    placed = {
        (row["run_id"], row["ticket_id"]): dict(row)
        for row in db.execute(select(placements).where(placements.c.run_id.in_(run_ids))).mappings()
    }
    needle = (query or "").casefold()
    found = []
    for entry in entries:
        run = dict(entry)
        for record in _signed_rows(run["result"] or {}):
            current = placed.get((run["id"], record["ticket_id"]))
            workshop = current["workshop"] if current else record["workshop"]
            code = current["code"] if current else record["signed_code"]
            haystack = " ".join([
                record["ticket_id"], workshop, code,
                record["signed_code"] or "", record["source_code"] or "",
            ]).casefold()
            if needle and needle not in haystack:
                continue
            found.append({
                "run_id": run["id"],
                "case_title": run["case_title"],
                "signed": run["id"] in signed,
                "ticket_id": record["ticket_id"],
                "workshop": workshop,
                "code": code,
                "signed_code": record["signed_code"],
                "source_workshop": record["workshop"],
                "source_code": record["source_code"],
                "transfer_count": current["transfer_count"] if current else 0,
            })
    return found[:200]
