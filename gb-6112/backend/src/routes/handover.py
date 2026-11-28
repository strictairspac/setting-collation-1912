from fastapi import APIRouter, Depends, Query

from src.config.resources import engine
from src.controllers.access import identity, operator
from src.controllers.workbench import new_transfer
from src.schemas.handovers import HandoverSheet, ReceiptEntry, TicketHit, TransferInput
from src.services import handover

router = APIRouter(prefix="/handover", tags=["Handover"])


@router.get("/lookup", response_model=list[TicketHit], dependencies=[Depends(identity)])
def lookup_tickets(q: str = Query(default="", max_length=60), run_id: int | None = None):
    with engine.connect() as db:
        return handover.lookup(db, q, run_id)


@router.get("/runs/{run_id}", response_model=HandoverSheet, dependencies=[Depends(identity)])
def handover_sheet(run_id: int):
    with engine.connect() as db:
        return handover.run_tickets(db, run_id)


@router.post("/runs/{run_id}/transfers", response_model=ReceiptEntry, status_code=201)
def transfer(run_id: int, form: TransferInput, user=Depends(operator)):
    return new_transfer(run_id, form, user)


@router.get("/runs/{run_id}/receipts", response_model=list[ReceiptEntry], dependencies=[Depends(identity)])
def list_receipts(run_id: int):
    with engine.connect() as db:
        return handover.receipts_for(db, run_id)


@router.get("/runs/{run_id}/receipts/{key}", response_model=ReceiptEntry, dependencies=[Depends(identity)])
def read_receipt(run_id: int, key: str):
    with engine.connect() as db:
        return handover.receipt_for(db, run_id, key)
