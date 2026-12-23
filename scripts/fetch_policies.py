"""Cache every pack member's policy record from the Starr core system.

    python scripts/fetch_policies.py

Reads CORE_BASE_URL, CORE_USERNAME and CORE_PASSWORD from the environment or .env.
Writes fixtures/core_policies.json (parsed) and fixtures/core_samples/*.xml (raw
responses, for building the adapter's test double). Read-only: calls Login and
GetPolicy, never SubmitClaimDecision. Safe to re-run; it resumes from the cache.
Standard library only. Expect about a minute.
"""
import json, os, re, sys, threading, time, urllib.error, urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "1797832538736-starr_claims_v1" / "claims_index.json"
OUT = ROOT / "fixtures" / "core_policies.json"
SAMPLES = ROOT / "fixtures" / "core_samples"
NS = "http://starrhealth.example/core/v1"
WORKERS = 4


def load_env():
    f = ROOT / ".env"
    for line in f.read_text().splitlines() if f.exists() else []:
        m = re.match(r"\s*([A-Z_]+)\s*=\s*(.*?)\s*$", line)
        if m:
            os.environ.setdefault(m[1], m[2].strip("\"'"))
    missing = [k for k in ("CORE_BASE_URL", "CORE_USERNAME", "CORE_PASSWORD") if not os.environ.get(k)]
    if missing:
        sys.exit(f"Missing {', '.join(missing)}. Copy .env.example to .env and fill it in.")


class Fault(Exception):
    pass


def leaves(xml):
    """Leaf elements by local name, so we do not depend on prefixes or nesting."""
    return {e.tag.rsplit("}", 1)[-1]: (e.text or "").strip() for e in ET.fromstring(xml).iter() if len(e) == 0}


def call(op, params):
    body = "".join(f"<v1:{k}>{escape(v)}</v1:{k}>" for k, v in params.items())
    env = ('<?xml version="1.0" encoding="utf-8"?><soapenv:Envelope '
           f'xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:v1="{NS}">'
           f"<soapenv:Body><v1:{op}>{body}</v1:{op}></soapenv:Body></soapenv:Envelope>")
    req = urllib.request.Request(os.environ["CORE_BASE_URL"].rstrip("/") + "/core", env.encode(), {
        "Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{NS}/{op}"', "User-Agent": "claims-copilot/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode()
    except urllib.error.HTTPError as e:  # faults arrive as HTTP 4xx/5xx with a SOAP body
        raw = e.read().decode(errors="replace")
        try:
            code = leaves(raw).get("ErrorCode")
        except ET.ParseError:
            code = None
        raise Fault(code or f"HTTP_{e.code}") from None
    data = leaves(raw)
    if "ErrorCode" in data:
        raise Fault(data["ErrorCode"])
    return data, raw


def with_retry(fn, attempts=8):
    for n in range(attempts):
        try:
            return fn()
        except (Fault, OSError) as e:
            transient = not isinstance(e, Fault) or str(e) == "SYSTEM_BUSY" or str(e).startswith("HTTP_5")
            if not transient or n == attempts - 1:
                raise
            time.sleep(min(0.5 * 2 ** n, 8))


tls, lock = threading.local(), threading.Lock()


def login():
    data, _ = with_retry(lambda: call("Login", {"Username": os.environ["CORE_USERNAME"], "Password": os.environ["CORE_PASSWORD"]}))
    if not data.get("SessionToken"):
        raise Fault("LOGIN_RETURNED_NO_TOKEN")
    tls.token = data["SessionToken"]  # never written to disk


def fetch(number, cache):
    for _ in range(4):
        if not getattr(tls, "token", None):
            login()
        try:
            data, raw = with_retry(lambda: call("GetPolicy", {"SessionToken": tls.token, "PolicyNumber": number}))
            break
        except Fault as e:
            if str(e) != "SESSION_EXPIRED":
                raise
            tls.token = None
    else:
        raise Fault("SESSION_EXPIRED repeatedly")
    with lock:
        cache[number] = data
        OUT.write_text(json.dumps(dict(sorted(cache.items())), indent=1))
        if len(list(SAMPLES.glob("GetPolicy_*.xml"))) < 3:
            (SAMPLES / f"GetPolicy_{number}.xml").write_text(raw)
        print(f"{number}  {data.get('Plan')}  start={data.get('FirstPolicyStartDate')}")


def main():
    load_env()
    SAMPLES.mkdir(parents=True, exist_ok=True)
    cache = json.loads(OUT.read_text()) if OUT.exists() else {}
    todo = sorted({c["policy_number"] for c in json.loads(INDEX.read_text())} - set(cache))
    print(f"{len(cache)} cached, {len(todo)} to fetch")
    if todo:
        try:
            login()  # fail fast on a wrong URL or password, before starting workers
        except (Fault, OSError) as e:
            sys.exit(f"Cannot log in to the core system: {e}")
    failed = []
    with ThreadPoolExecutor(WORKERS) as ex:
        for number, fut in [(n, ex.submit(fetch, n, cache)) for n in todo]:
            try:
                fut.result()
            except Exception as e:
                failed.append(number)
                print(f"{number}  FAILED {e}")
    print(f"done: {len(cache)} policies in {OUT.relative_to(ROOT)}, {len(failed)} failed")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
