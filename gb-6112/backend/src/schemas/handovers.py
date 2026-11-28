from pydantic import BaseModel, Field, field_validator

TICKET = r"^[A-Z0-9]{1,16}$"
RECEIPT = r"^[A-Za-z0-9._~-]{8,128}$"


class MoveInput(BaseModel):
    ticket_id: str = Field(pattern=TICKET)
    expected_workshop: str = Field(min_length=1, max_length=32)
    to_workshop: str = Field(min_length=1, max_length=32)

    @field_validator("expected_workshop", "to_workshop")
    @classmethod
    def check_workshop(cls, name):
        if not name.strip():
            raise ValueError("目标工作间不能为空")
        if any(ord(char) < 32 for char in name):
            raise ValueError("工作间名称不能包含控制字符")
        return name


class TransferInput(BaseModel):
    receipt_key: str = Field(pattern=RECEIPT)
    moves: list[MoveInput] = Field(min_length=1, max_length=250)

    @field_validator("moves")
    @classmethod
    def check_moves(cls, moves):
        if len({move.ticket_id for move in moves}) != len(moves):
            raise ValueError("同一张工票不能在一批内重复调拨")
        return moves


class ReceiptMove(BaseModel):
    ticket_id: str
    from_workshop: str
    from_code: str
    to_workshop: str
    to_code: str


class ReceiptEntry(BaseModel):
    id: int
    run_id: int
    actor: str
    created_at: int
    moves: list[ReceiptMove]
    replayed: bool = False


class TicketPlacement(BaseModel):
    ticket_id: str
    workshop: str
    code: str
    signed_code: str
    source_workshop: str
    source_code: str
    transfer_count: int


class HandoverSheet(BaseModel):
    run_id: int
    case_title: str
    signed: bool
    eligible: bool
    reason: str | None
    tickets: list[TicketPlacement]


class TicketHit(TicketPlacement):
    run_id: int
    case_title: str
    signed: bool
