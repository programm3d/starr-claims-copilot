"""Writes app/data/pack_bills.json: the bills of the claims pack, as bills already seen.

    python -m tools.build_pack_bills

Only what a duplicate check needs. No decisions, amounts to pay, names or diagnoses.
"""

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.fraud.signals import normalize_bill_no

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "backend" / "app" / "data" / "pack_bills.json"


def build() -> list[dict[str, Any]]:
    claims = json.loads((ROOT / "fixtures" / "transcribed_claims.json").read_text("utf-8"))
    rows = []
    for claim_id, claim in sorted(claims.items()):
        bill = claim["bill"]
        admitted = date.fromisoformat(bill["admitted"])
        discharged = date.fromisoformat(bill["discharged"])
        if discharged < admitted:  # the same repair as in the date check
            discharged = admitted + timedelta(days=bill["room_days"])
        rows.append(
            {
                "claim_id": claim_id,
                "policy_number": claim["policy_number"],
                "bill_no": normalize_bill_no(bill["bill_no"]),
                "admitted": admitted.isoformat(),
                "discharged": discharged.isoformat(),
                "line_total": sum(line["amount"] for line in bill["lines"]),
            }
        )
    return rows


def text() -> str:
    return json.dumps(build(), indent=1) + "\n"


if __name__ == "__main__":
    TARGET.write_text(text(), "utf-8", newline="\n")
