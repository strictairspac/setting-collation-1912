from sqlalchemy import JSON, BigInteger, Column, ForeignKey, Integer, String, Table, UniqueConstraint
from sqlalchemy.dialects import mysql

from .base import metadata

WORKSHOP_RULE = "utf8mb4_0900_bin"
NUMBER_RULE = "utf8mb4_0900_ai_ci"


def _workshop(length):
    """Workshop names stay binary; accent and case variants are separate studios."""
    return String(length).with_variant(mysql.VARCHAR(length, collation=WORKSHOP_RULE), "mysql")


def _number(length):
    """Ticket numbers follow the target duplicate rule when a ticket changes hands."""
    return String(length).with_variant(mysql.VARCHAR(length, collation=NUMBER_RULE), "mysql")


placements = Table(
    "ticket_placements", metadata,
    Column("run_id", ForeignKey("runs.id"), primary_key=True),
    Column("ticket_id", _workshop(16), primary_key=True),
    Column("serial", Integer, nullable=False),
    # Source ledger values, kept so the signed run can be traced back.
    Column("source_workshop", _workshop(32), nullable=False),
    Column("source_code", _workshop(60), nullable=False),
    # The number issued by the signed trial run; it travels with the ticket.
    Column("signed_code", _number(60), nullable=False),
    Column("workshop", _workshop(32), nullable=False),
    Column("code", _number(60), nullable=False),
    Column("transfer_count", Integer, nullable=False, default=0),
    Column("last_transfer_id", Integer, nullable=True),
    # One holder of a ticket number inside a studio ledger.
    UniqueConstraint("run_id", "workshop", "code", name="uq_placement_number"),
    mysql_default_charset="utf8mb4",
)

transfers = Table(
    "ticket_transfers", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", ForeignKey("runs.id"), nullable=False, index=True),
    Column("actor", String(48), nullable=False),
    # Client supplied idempotency key; looking it up returns the original receipt.
    Column("receipt_key", _workshop(128), nullable=False),
    Column("request_digest", String(64), nullable=False),
    Column("created_at", BigInteger, nullable=False),
    # Snapshot of the moves at the time of acceptance, never recomputed.
    Column("moves", JSON(none_as_null=True), nullable=False),
    # Scoped to the signed run so a fresh handover sheet can reuse a key.
    UniqueConstraint("run_id", "actor", "receipt_key", name="uq_transfer_receipt"),
    mysql_default_charset="utf8mb4",
)
