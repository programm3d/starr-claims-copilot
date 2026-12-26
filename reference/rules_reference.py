"""Reference adjudication logic, checked against gold_set_20.json.

This is the executable form of the rules in ARCHITECTURE.md. The production rules
engine must give the same numbers. Standard library only.

    python reference/rules_reference.py            # gold check, exit 1 on any miss
    python reference/rules_reference.py --all      # also print the 40 unlabelled claims
    python reference/rules_reference.py --policies fixtures/core_policies.json
"""
import argparse, json, sys
from datetime import date, timedelta
from decimal import Decimal as D, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "1797832538736-starr_claims_v1"

PROPORTIONATE = {"Nursing charges", "Doctor visit charges", "Surgeon fees", "Anaesthetist fees", "OT charges"}
NON_PAYABLE = {"Admission kit", "Toiletries", "Attendant charges", "Documentation charges", "Gloves",
               "Diet charges for attendant", "Telephone charges", "Cosmetic charges"}
SPECIFIC_WAIT = {"Cataract", "Inguinal hernia", "Knee replacement", "Hysterectomy", "Kidney stones"}
ACCIDENT = {"Fracture of radius"}
NEW_RULES_FROM = date(2027, 1, 1)  # the change request, by admission date
APPROVE_RATIO = D("0.95")  # INFERRED: gold only pins it between 0.909 and 0.985

PLANS = {
    "Starr Smart Health": dict(room=lambda si: si * D("0.01"), icu=lambda si: si * D("0.02"), cataract=D(40000)),
    "Starr Family Floater": dict(room=lambda si: D(6000), icu=lambda si: D(12000), cataract=D(35000)),
    "Starr Senior Care": dict(room=lambda si: D(5000), icu=lambda si: D(10000), cataract=D(30000)),
}
CORE_PLANS = {"SMART": "Starr Smart Health", "FAMILY": "Starr Family Floater", "SENIOR": "Starr Senior Care"}


def rupees(x):
    return x.quantize(D(1), ROUND_HALF_UP)


def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    for day in range(d.day, 27, -1):
        try:
            return date(y, m, day)
        except ValueError:
            pass
    return date(y, m, min(d.day, 28))


def fraud_flags(cid, claims):
    c, flags = claims[cid], []
    b, s, i = c["bill"], c["discharge"], c["id_card"]
    earlier = [k for k in claims if k < cid]  # stands in for "received earlier"
    if any(claims[k]["bill"]["bill_no"] == b["bill_no"] for k in earlier):
        flags.append("duplicate_bill")
    if b["discharged"] < b["admitted"] or s["discharged"] < s["admitted"]:
        flags.append("impossible_dates")
    if sum(l["amount"] for l in b["lines"]) != b["printed_total"]:
        flags.append("total_mismatch")
    year_age = int(b["admitted"][:4]) - int(i["dob"][:4])
    if len({b["patient"], s["patient"], i["member"]}) > 1 or abs(b["age"] - s["age"]) > 1 or abs(b["age"] - year_age) > 1:
        flags.append("name_age_mismatch")
    return flags


def adjudicate(cid, claims, member):
    """member: plan, age, sum_insured, first_policy_start (None = unknown), network (None = unknown).

    A discharge summary that says "day care" has "day_care": true.
    """
    c = claims[cid]
    b, dx, plan = c["bill"], c["discharge"]["diagnosis"], PLANS[member["plan"]]
    si, billed, clauses = D(member["sum_insured"]), D(sum(l["amount"] for l in b["lines"])), []
    admitted = date.fromisoformat(b["admitted"])
    discharged = date.fromisoformat(b["discharged"])
    if discharged < admitted:
        discharged = admitted + timedelta(days=b["room_days"])
    flags = fraud_flags(cid, claims)
    new_rules, doubt = admitted >= NEW_RULES_FROM, False
    daycare = new_rules and (c["discharge"].get("day_care", False) or admitted == discharged)
    if daycare and (discharged - admitted).days > 1:
        doubt = True  # day care takes less than 24 hours
    if admitted == discharged and not daycare:
        doubt = True
        clauses.append("1.1")

    rejected = None
    if member.get("first_policy_start"):
        start = date.fromisoformat(member["first_policy_start"])
        if dx in SPECIFIC_WAIT and admitted < add_months(start, 24):
            rejected = "3.2"
        elif dx not in ACCIDENT and (admitted - start).days < 30:
            rejected = "3.1"

    limit = plan["icu" if b["room_type"] == "ICU" else "room"](si)
    ratio = D(1) if daycare or not b["room_rate"] else min(D(1), limit / D(b["room_rate"]))
    payable = D(0)
    for l in b["lines"]:
        amt = D(l["amount"])
        if l["item"] in NON_PAYABLE:
            clauses.append("5.1")
        elif l["item"] == "Room rent" or l["item"] in PROPORTIONATE:
            payable += rupees(amt * ratio)  # gold rounds per line (CLM010, CLM015)
        else:
            payable += amt
    if ratio < 1:
        clauses += ["4.1", "4.2"]
    if dx == "Cataract" and payable > plan["cataract"]:
        payable = plan["cataract"]
        clauses.append("4.3")
    copay = D("0.20") if member["plan"] == "Starr Senior Care" else \
        D("0.10") if member["plan"] == "Starr Smart Health" and member["age"] >= 61 else D(0)
    if copay:
        clauses.append("6.1")
    if new_rules and not rejected:
        network = member.get("network")
        doubt = doubt or network is None
        if network is False:
            copay += D("0.15")
            clauses.append("1.2")
        copay = min(copay, D("0.30"))
    payable *= 1 - copay
    payable = min(payable, si)
    if rejected:
        payable, clauses = D(0), [rejected]
    payable = int(rupees(payable))
    decision = "query" if flags or doubt else "reject" if payable == 0 else \
        "approve" if D(payable) / billed >= APPROVE_RATIO else "partial"
    return dict(decision=decision, payable_amount=payable, policy_clauses=sorted(set(clauses)), fraud_flags=flags,
                claim_type="daycare" if daycare else "inpatient", patient_name=b["patient"], admission_date=b["admitted"], discharge_date=discharged.isoformat(),
                diagnosis=dx, total_billed=int(billed), _ratio=round(float(payable / billed), 3))


def new_case(case):
    """A case of evals/change_request.json, in the form of the transcribed claims."""
    room = case["room"] or dict(type="normal", rate=0, days=0)
    member = dict(plan=case["plan"], age=case["age"], sum_insured=case["sum_insured"],
                  first_policy_start=case["first_start"], network=case["network"])
    dates = dict(admitted=case["admitted"], discharged=case["discharged"], patient="X", age=case["age"])
    lines = [dict(item=i, amount=a) for i, a in case["lines"]]
    born = int(case["admitted"][:4]) - case["age"]
    claim = dict(
        bill=dict(dates, bill_no="X/1", lines=lines, printed_total=sum(l["amount"] for l in lines),
                  room_type="ICU" if room["type"] == "icu" else "Single", room_rate=room["rate"], room_days=room["days"]),
        discharge=dict(dates, diagnosis=case["diagnosis"], day_care=case["summary_says_day_care"]),
        id_card=dict(member="X", dob=f"{born}-01-01"))
    return adjudicate("X", {"X": claim}, member)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--policies", type=Path, help="core policy cache from scripts/fetch_policies.py")
    a = ap.parse_args()
    claims = json.loads((ROOT / "fixtures/transcribed_claims.json").read_text())
    gold = {g["claim_id"]: g for g in json.loads((PACK / "gold_set_20.json").read_text())}
    core = json.loads(a.policies.read_text()) if a.policies else {}
    misses = 0
    for cid, c in claims.items():
        if a.policies:
            p = core[c["policy_number"]]
            m = dict(plan=CORE_PLANS[p["Plan"]], age=int(p["Age"]), sum_insured=int(p["SumInsured"]), first_policy_start=p["FirstPolicyStartDate"])
        else:
            m = dict(plan=c["id_card"]["plan"], age=c["bill"]["age"], sum_insured=c["id_card"]["sum_insured"], first_policy_start=None)
        r = adjudicate(cid, claims, m)
        if cid in gold:
            bad = {k: (r[k], v) for k, v in gold[cid].items() if k in r and r[k] != v}
            misses += bool(bad)
            print(cid, "OK  " if not bad else f"MISS {bad}", r["decision"], r["payable_amount"], r["_ratio"])
        elif a.all:
            print(cid, "    ", r["decision"], r["payable_amount"], r["_ratio"], r["policy_clauses"], r["fraud_flags"], r["diagnosis"])
    print(f"gold: {len(gold) - misses}/{len(gold)} exact on every field")
    cases = json.loads((ROOT / "evals/change_request.json").read_text(encoding="utf-8"))
    wrong = 0
    for case in cases:
        r, want = new_case(case), case["expect"]
        got = (r["claim_type"], r["decision"], r["payable_amount"], r["policy_clauses"])
        if got != tuple(want[k] for k in ("claim_type", "decision", "payable", "clauses")):
            wrong += 1
            print("MISS", case["name"], got, want)
    print(f"change request: {len(cases) - wrong}/{len(cases)} exact")
    sys.exit(bool(misses or wrong))


if __name__ == "__main__":
    main()
