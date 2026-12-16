"""Read back synthetic operator decisions in development using the registered application."""

import argparse
import hashlib
import json
import os
import re
from typing import Any

if __package__:
    from .pipeline_support import _fail, _request, _token, front_door
else:
    from pipeline_support import _fail, _request, _token, front_door


def result_digest(body: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


def readback_decisions(origin: str, token: str, evidence: dict[str, Any], *, request=None) -> None:
    """GET only. Verify both independent operator decisions for each synthetic release."""

    def require(ok: bool) -> None:
        if not ok:
            raise ValueError("Incomplete or mismatched decision evidence")

    def read(path: str, expected_status: int = 200) -> dict[str, Any]:
        code, body = (request or _request)(front_door(origin) + path, token)
        require(code == expected_status and len(body.encode()) <= 262144)
        obj = json.loads(body)
        if not isinstance(obj, dict):
            raise ValueError("Missing response")
        return obj

    require(set(evidence) == {"pricing", "invoice"})
    for kind in ("pricing", "invoice"):
        pair = evidence[kind]
        require(set(pair) == {"release_id", "release_digest", "approved", "returned"})
        release = pair["release_id"]
        require(bool(re.fullmatch("rel_[a-f0-9]{24}", release)))
        require(bool(re.fullmatch("[a-f0-9]{64}", pair["release_digest"])))
        require(pair["approved"]["run_id"] != pair["returned"]["run_id"])
        for decision in ("approved", "returned"):
            item = pair[decision]
            approved = decision == "approved"
            run_id = item["run_id"]
            if kind == "pricing":
                reference = item["reference"]
                require(bool(re.fullmatch("adm-[a-f0-9]{32}", reference)))
                require(bool(re.fullmatch("pr2-[a-f0-9]{32}", run_id)))
                prefix = f"/api/pricing-review/v2/requests/{reference}"
                view = read(prefix + "/status")
                require(
                    view["release_id"] == release
                    and view["release_digest"] == pair["release_digest"]
                )
                require(view["state"] == "admitted" and view["run_status"] == decision)
                require(view["run_id"] == run_id and view["reference"] == reference)
                require(
                    view["request_id"] == item["request_id"]
                    and item["request_id"].startswith("SYN-ACR-")
                )
                fields = read(prefix + "/result?release_id=" + release, 200 if approved else 409)
                if approved:
                    require(
                        set(fields)
                        == {
                            "request_id",
                            "packet_digest",
                            "resubmission",
                            "route",
                            "approval_level",
                            "findings",
                        }
                    )
                    require(
                        all(
                            view[k] == fields[k]
                            for k in ("packet_digest", "request_id", "resubmission")
                        )
                    )
                    require(bool(re.fullmatch("[a-f0-9]{64}", view["packet_digest"])))
                else:
                    require(fields["code"] == "pricing_result_unavailable")
            else:
                require(bool(re.fullmatch("run_[a-f0-9]{24}", run_id)))
                view = read("/api/runs/" + run_id)
                require(
                    view["release_id"] == release
                    and view["release_digest"] == pair["release_digest"]
                )
                require(
                    view["id"] == run_id and view["inputs"] == {"invoice_id": item["invoice_id"]}
                )
                require(bool(re.fullmatch("INV-10[0-9]", item["invoice_id"])))
                require(view["status"] == ("completed" if approved else "rejected"))
                if approved:
                    result = view["result"]
                    require(
                        result["review"] == "approved"
                        and result["receipt_id"] in view["receipts"].values()
                    )
                    fields = result["fields"]
                    require(fields["invoice_id"] == item["invoice_id"])
                    require(
                        set(fields)
                        == set(
                            "invoice_id po_id department invoice_unit_cents invoice_units po_unit_cents ordered_units receipt_id receipt_present received_units finding route".split()
                        )
                    )
                else:
                    require(view["result"] is None)
            if approved:
                require(item["result_sha256"] == result_digest(fields))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=["development"], required=True)
    parser.parse_args()
    try:
        origin = front_door(os.environ["REHEARSAL_URL"])
        expected = json.loads(os.environ["REHEARSAL_EXPECTATIONS"])
        readback_decisions(origin, _token(os.environ["REHEARSAL_AUDIENCE"]), expected)
    except (KeyError, ValueError, TypeError, AttributeError, OSError):
        return _fail(["synthetic development readback failed or evidence was incomplete"])
    print("Development readback matched both approval and return for pricing and invoice.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
