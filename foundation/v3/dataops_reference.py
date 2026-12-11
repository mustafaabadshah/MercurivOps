"""Trusted standalone DataOps reference transformation.

Pure standard library (csv + decimal). This is LOCAL_TRANSFORMATION_EXECUTION only;
it is not a Mage runtime execution and does not import Mage.
"""

from __future__ import annotations

import csv
import io
import re
from decimal import Decimal, InvalidOperation

REQUIRED_COLUMNS: tuple[str, ...] = ("record_id", "category", "quantity", "unit_price")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

REFERENCE_CSV = (
    "record_id,category,quantity,unit_price\n"
    "r3,alpha,2,10.00\n"
    "r1,beta,1,5.50\n"
    "r2,alpha,4,2.25\n"
)

EXPECTED_ROWS = (
    {"record_id": "r1", "category": "beta", "quantity": 1, "unit_price": "5.50", "total": "5.50"},
    {"record_id": "r2", "category": "alpha", "quantity": 4, "unit_price": "2.25", "total": "9.00"},
    {"record_id": "r3", "category": "alpha", "quantity": 2, "unit_price": "10.00", "total": "20.00"},
)
EXPECTED_TOTAL_SUM = "34.50"


class ReferenceDataError(ValueError):
    """Deterministic data-quality / schema validation failure."""


def _parse_rows(csv_text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(csv_text))
    if reader.fieldnames is None:
        raise ReferenceDataError("missing_header")
    missing = [c for c in REQUIRED_COLUMNS if c not in reader.fieldnames]
    if missing:
        raise ReferenceDataError("missing_columns:" + ",".join(missing))
    return list(reader)


def transform_orders(csv_text: str, *, require_unique: bool = True) -> list[dict[str, object]]:
    """Validate schema/values and compute deterministic totals, sorted by record_id."""
    seen: set[str] = set()
    out: list[dict[str, object]] = []
    for index, row in enumerate(_parse_rows(csv_text)):
        rid = (row.get("record_id") or "").strip()
        if not _ID_RE.match(rid):
            raise ReferenceDataError(f"invalid_identifier:row{index}")
        if require_unique and rid in seen:
            raise ReferenceDataError(f"duplicate_record:{rid}")
        seen.add(rid)
        try:
            quantity = int(row["quantity"])
        except (TypeError, ValueError):
            raise ReferenceDataError(f"invalid_quantity:{rid}") from None
        if quantity <= 0:
            raise ReferenceDataError(f"nonpositive_quantity:{rid}")
        try:
            price = Decimal((row["unit_price"] or "").strip())
        except (InvalidOperation, AttributeError):
            raise ReferenceDataError(f"invalid_price:{rid}") from None
        if price < 0:
            raise ReferenceDataError(f"negative_price:{rid}")
        total = (Decimal(quantity) * price).quantize(Decimal("0.01"))
        out.append({
            "record_id": rid, "category": (row["category"] or "").strip(),
            "quantity": quantity, "unit_price": f"{price:.2f}", "total": f"{total:.2f}",
        })
    out.sort(key=lambda r: str(r["record_id"]))
    return out


def run_pipeline(csv_text: str, *, require_unique: bool = True) -> dict[str, object]:
    """Transformation + data-quality assertions; raises ReferenceDataError on failure."""
    rows = transform_orders(csv_text, require_unique=require_unique)
    for r in rows:
        expected = (Decimal(str(r["quantity"])) * Decimal(str(r["unit_price"]))).quantize(Decimal("0.01"))
        if Decimal(str(r["total"])) != expected:
            raise ReferenceDataError("quality_total_mismatch:" + str(r["record_id"]))
    ids = [str(r["record_id"]) for r in rows]
    if ids != sorted(ids):
        raise ReferenceDataError("quality_ordering")
    total_sum = sum((Decimal(str(r["total"])) for r in rows), Decimal("0.00"))
    return {"rows": rows, "row_count": len(rows), "total_sum": f"{total_sum:.2f}", "quality_pass": True}
