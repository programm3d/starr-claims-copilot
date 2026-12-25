"""Checks a deployed copy from outside, the way a grader would. Standard library only.

    python scripts/check_site.py https://claims.example.org
    python scripts/check_site.py https://claims.example.org --files https://files.example.org/claims

The first form sends one claim whose file does not exist, which must end as `failed`: that needs
the API, the database, the queue and the worker, and costs nothing. With --files it also sends
gold claims, reading <files>/CLM001/scan_01.pdf and so on, and compares every answer. That uses
the LLM if one is set up. The folder must be on a public address.
"""

import argparse
import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed")


class Site:
    def __init__(self, base: str, insecure: bool) -> None:
        self.base = base.rstrip("/")
        self.tls = ssl.create_default_context()
        if insecure:
            self.tls.check_hostname, self.tls.verify_mode = False, ssl.CERT_NONE

    def call(self, path: str, body: dict[str, Any] | None = None) -> tuple[int, bytes]:
        url = path if path.startswith("http") else self.base + path
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data, {"Content-Type": "application/json"})  # noqa: S310
        try:
            with urllib.request.urlopen(request, timeout=30, context=self.tls) as answer:  # noqa: S310
                return answer.status, answer.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def send(self, claim_id: str, policy_number: str, files: list[str]) -> str:
        body = {
            "claim_id": claim_id,
            "policy_number": policy_number,
            "files": files,
            "network": True,
        }
        code, answer = self.call("/api/eval/claims", body)
        if code != 200:
            raise SystemExit(f"FAIL the test hook answered {code}: {answer[:200]!r}")
        url: str = json.loads(answer)["status_url"]
        if not url.startswith(self.base + "/"):
            raise SystemExit(f"FAIL the status address is on another site: {url}")
        return url

    def wait(self, url: str, seconds: float) -> dict[str, Any]:
        end = time.monotonic() + seconds
        while True:
            answer: dict[str, Any] = json.loads(self.call(url)[1])
            if answer["status"] in ("ready", "failed") or time.monotonic() > end:
                return answer
            time.sleep(1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site")
    parser.add_argument("--files", help="public address of the pack's claims folder")
    parser.add_argument("--claims", type=int, default=5, help="how many gold claims to send")
    parser.add_argument("--insecure", action="store_true", help="accept any certificate")
    args = parser.parse_args()
    site = Site(args.site, args.insecure)
    failed = 0

    def check(name: str, good: bool, detail: object = "") -> None:
        nonlocal failed
        failed += not good
        print("ok  " if good else "FAIL", name, "" if good else detail)

    check("site opens", b"Claims Copilot" in site.call("/")[1])
    code, answer = site.call("/readyz")
    check("database and worker", code == 200, answer)
    code, _ = site.call("/api/claims")
    check("claims need a login", code == 401, code)

    stamp = int(time.time())
    url = site.send(f"CHECK-{stamp}", "CHECK", ["https://example.com/no-such-file.pdf"])
    result = site.wait(url, 90)
    check("a claim goes through the worker", result["status"] == "failed", result)

    if args.files:
        pack = json.loads((ROOT / "fixtures" / "transcribed_claims.json").read_text("utf-8"))
        gold_file = ROOT / "1797832538736-starr_claims_v1" / "gold_set_20.json"
        gold = json.loads(gold_file.read_text("utf-8"))[: args.claims]
        started = time.monotonic()
        urls = {}
        for row in gold:
            claim = pack[row["claim_id"]]
            files = [f"{args.files.rstrip('/')}/{row['claim_id']}/{n}" for n in claim["doc_types"]]
            urls[row["claim_id"]] = site.send(row["claim_id"], claim["policy_number"], files)
        for row in gold:
            answer_ = site.wait(urls[row["claim_id"]], 300)
            ours = answer_["result"] or {}
            flat = ours | ours.get("fields", {})
            wrong = {
                key: (flat.get(key), row[key])
                for key in ("decision", "payable_amount", "policy_clauses", *FIELDS)
                if flat.get(key) != row[key]
            }
            name = f"{row['claim_id']} by {time.monotonic() - started:.0f} s"
            check(name, not wrong, f"ours, gold: {wrong} {answer_.get('error', '')}")
    print("all good" if not failed else f"{failed} failed")
    return int(failed > 0)


if __name__ == "__main__":
    sys.exit(main())
