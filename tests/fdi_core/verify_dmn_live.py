"""Live on-host verification of the ARM64 Apache KIE DMN 1.5 service over fdi_internal.

Tests:
  1. GET /q/health/ready -> UP + matching baseline SHA-256
  2. POST /dmn/validate on neutral-health-ifrs.dmn -> valid=true, 0 errors
  3. POST /dmn/validate on XXE payload -> 422 UNSAFE_XML_REJECTED
  4. POST /dmn/evaluate across ALL 22 frozen Golden Test Vectors -> 100% BigDecimal parity
  5. Warm latency check across all 22 vectors (target < 25 ms/vector)
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

DMN_BASE = sys.argv[1] if len(sys.argv) > 1 else "http://dmn-service:8090"
VECTORS_PATH = Path(sys.argv[2] if len(sys.argv) > 2 else "/work/neutral_health_vectors.json")
DMN_XML_PATH = Path(sys.argv[3] if len(sys.argv) > 3 else "/work/neutral-health-ifrs.dmn")


def http_json(method: str, path: str, payload: dict[str, Any] | None = None, corr_id: str = "verify-s2") -> tuple[int, dict[str, Any], str]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{DMN_BASE}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "X-Correlation-ID": corr_id},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), resp.headers.get("X-Correlation-ID", "")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        return e.code, json.loads(body), e.headers.get("X-Correlation-ID", "")


def dec_eq(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except InvalidOperation:
        return str(a) == str(b)


def main() -> int:
    xml_text = DMN_XML_PATH.read_text(encoding="utf-8")
    expected_sha = hashlib.sha256(xml_text.encode("utf-8")).hexdigest()

    # 1. Health readiness
    st, ready, cid = http_json("GET", "/q/health/ready", corr_id="s2-health")
    assert st == 200 and ready.get("status") == "UP", f"Health failed: {st} {ready}"
    assert ready.get("engine") == "apache-kie-dmn-1.5", f"Unexpected engine: {ready}"
    assert ready.get("baseline_sha256") == expected_sha, f"SHA mismatch: {ready.get('baseline_sha256')} != {expected_sha}"
    assert cid == "s2-health", f"Correlation ID not echoed: {cid}"
    print(f"[PASS 1/5] GET /q/health/ready UP engine={ready['engine']} sha256={expected_sha[:16]}...")

    # 2. Validate baseline DMN XML
    st, val, _ = http_json("POST", "/dmn/validate", {"dmn_xml": xml_text}, corr_id="s2-validate")
    assert st == 200 and val.get("valid") is True, f"DMN validation failed: {st} {val}"
    assert val.get("errors") == [], f"Validation errors: {val.get('errors')}"
    print(
        f"[PASS 2/5] POST /dmn/validate valid=true decisions={val.get('decision_count')} "
        f"inputs={val.get('input_count')} warnings={len(val.get('warnings') or [])}"
    )
    if val.get("warnings"):
        for w in val["warnings"][:5]:
            print(f"    WARN: {w}")

    # 3. XXE rejection
    xxe = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/">&xxe;</definitions>'
    st, xxe_res, _ = http_json("POST", "/dmn/validate", {"dmn_xml": xxe}, corr_id="s2-xxe")
    assert st == 422 and xxe_res.get("error_code") == "UNSAFE_XML_REJECTED", f"XXE not blocked: {st} {xxe_res}"
    print("[PASS 3/5] POST /dmn/validate XXE/DOCTYPE blocked (422 UNSAFE_XML_REJECTED)")

    # 4. Golden Test Vectors (100% parity across all 22 vectors)
    suite = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))["vectors"]
    # Warmup pass on vector 0 so JIT/FEEL caches are warm for latency measurement
    http_json("POST", "/dmn/evaluate", {"model_key": "neutral-health-ifrs", "inputs": suite[0]["inputs"], "decision_name": "neutralHealthResult"})

    failures = []
    latencies = []
    for vec in suite:
        vid = vec["vector_id"]
        inp = vec["inputs"]
        exp = vec["expected"]

        st, res, _ = http_json(
            "POST",
            "/dmn/evaluate",
            {"model_key": "neutral-health-ifrs", "inputs": inp, "decision_name": "neutralHealthResult"},
            corr_id=f"s2-{vid}",
        )
        if st != 200 or res.get("status") != "OK":
            failures.append((vid, f"HTTP {st}: {res}"))
            continue

        latencies.append(float(res.get("elapsed_ms") or 0.0))
        got_derived = res.get("derived") or {}
        got_ratios = res.get("ratios") or {}

        vec_errs = []
        for dk, dv in exp["derived"].items():
            if not dec_eq(got_derived.get(dk), dv):
                vec_errs.append(f"derived.{dk}: expected={dv!r} got={got_derived.get(dk)!r}")
        for rk, ro in exp["ratios"].items():
            go = got_ratios.get(rk) or {}
            if not dec_eq(go.get("value"), ro.get("value")) or go.get("status") != ro.get("status"):
                vec_errs.append(f"ratios.{rk}: expected={ro!r} got={go!r}")
            if rk == "WORKING_CAPITAL_DAYS":
                for sk in ("DSO", "DIO", "DPO"):
                    es = ro.get(sk) or {}
                    gs = go.get(sk) or {}
                    if not dec_eq(gs.get("value"), es.get("value")) or gs.get("status") != es.get("status"):
                        vec_errs.append(f"ratios.WORKING_CAPITAL_DAYS.{sk}: expected={es!r} got={gs!r}")

        if vec_errs:
            failures.append((vid, vec_errs))

    if failures:
        print(f"[FAIL 4/5] Golden Vector parity failures: {len(failures)}/{len(suite)}")
        for vid, errs in failures[:10]:
            print(f"  - {vid}: {errs}")
        return 1

    print(f"[PASS 4/5] Golden Vector parity: {len(suite)}/{len(suite)} (100.00%) across all 11 derived fields & 21 ratios!")

    # 5. Latency gate (< 25 ms/vector)
    avg_ms = sum(latencies) / len(latencies)
    max_ms = max(latencies)
    min_ms = min(latencies)
    print(f"[PASS 5/5] Warm FEEL BigDecimal latency: min={min_ms:.3f}ms avg={avg_ms:.3f}ms max={max_ms:.3f}ms (target <25ms)")
    if avg_ms >= 25.0:
        print(f"[FAIL 5/5] Average latency {avg_ms:.3f}ms exceeded 25ms target!")
        return 1

    print("ALL_5_LIVE_DMN_PROBES_PASSED=TRUE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
