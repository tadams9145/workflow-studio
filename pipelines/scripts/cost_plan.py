"""Offline USD rehearsal estimate. Never calls Azure or changes a subscription."""

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from decimal import ROUND_UP, Decimal
from pathlib import Path

from . import platform_plan as plan

D = Decimal
CENT = D("0.01")


def money(amount):
    return format(amount.quantize(CENT, rounding=ROUND_UP), "f")


def price(value, *, cents=False, positive=False):
    pattern = r"[0-9]{1,9}(?:\.[0-9]{1,2})?" if cents else r"[0-9]{1,9}(?:\.[0-9]{1,12})?"
    plan.require(isinstance(value, str) and re.fullmatch(pattern, value), "plain USD amount")
    result = D(value)
    plan.require(not positive or result > 0, "positive price")
    return result


def template(target, data, hours):
    """One deployment, two job executions, full service load and no free tier."""
    plan.require(type(hours) is int and 1 <= hours <= 168, "one to 168 hours")
    foundation = plan.build(target, "foundation", data)["parameters"]
    development = json.loads((plan.PLATFORM / "parameters/development.json").read_text())
    apps = development["applications"]
    plan.require(foundation["postgresSkuName"]["value"] == "Standard_B1ms", "database SKU")
    plan.require(apps["brokerMaxReplicas"] == 1 and apps["modelAdapter"] == "scripted", "profile")
    # The mock is 0.25 vCPU and 0.5 GiB. Two 0.5 vCPU, 1 GiB jobs get 600 s each.
    cpu = D(apps["studioCpu"]) + D(apps["brokerCpu"]) + D("0.25")
    memory = sum(D(apps[name].removesuffix("Gi")) for name in ("studioMemory", "brokerMemory")) + D(
        "0.5"
    )
    sku = foundation["registrySku"]["value"].lower()
    days = (hours + 23) // 24
    units = {
        "postgres_b1ms_hour": hours,
        "postgres_gb_month": D(foundation["postgresStorageSizeGb"]["value"]) * hours / 730,
        "vcpu_second": cpu * 3600 * hours + 600,
        "gib_second": memory * 3600 * hours + 1200,
        f"registry_{sku}_day": days,
        "private_endpoint_hour": 3 * hours if target == "vm" else 0,
        "monitor_ingested_gb": days,
        "vault_10k_operations": days,
        "alerts_1m_rule_month": D(3) * hours / 730,
        "alerts_5m_rule_month": D(9) * hours / 730,
        "alerts_15m_rule_month": D(4) * hours / 730,
        "alerts_60m_rule_month": D(hours) / 730,
        "other_and_aftercare_flat": 1,
    }
    # Fingerprint all managed templates, including module defaults and alert cadence.
    digest = hashlib.sha256(
        json.dumps([plan.context(target, data), development], sort_keys=True).encode()
    )
    for path in sorted(plan.PLATFORM.rglob("*.bicep")):
        digest.update(path.read_bytes())
    return {
        "target": target,
        "region": data["location"],
        "hours": hours,
        "shape_sha256": digest.hexdigest(),
        "quoted_at": None,
        "valid_until": None,
        "reviewed": False,
        "limit_usd": None,
        "accrued_usd": None,
        "reserve_percent": 25,
        "meters": {
            k: {
                "units": format(D(v).quantize(D("0.000001"), rounding=ROUND_UP).normalize(), "f"),
                "usd": None,
            }
            for k, v in units.items()
        },
    }


def assess(target, data, card, now):
    expected = template(target, data, card["hours"])
    plan.require(card.keys() == expected.keys() and card["reviewed"] is True, "reviewed card")
    for field in ("target", "region", "shape_sha256"):
        plan.require(card[field] == expected[field], "binding")
    quoted, expiry = (datetime.fromisoformat(card[k]) for k in ("quoted_at", "valid_until"))
    plan.require(
        quoted.tzinfo
        and expiry.tzinfo
        and now - timedelta(days=30) <= quoted <= now
        and expiry >= now + timedelta(hours=card["hours"]),
        "quote validity",
    )
    reserve = card["reserve_percent"]
    plan.require(type(reserve) is int and 20 <= reserve <= 100, "reserve")
    cap = price(card["limit_usd"], cents=True, positive=True)
    spent = price(card["accrued_usd"], cents=True)
    plan.require(card["meters"].keys() == expected["meters"].keys(), "coverage")
    items = {}
    for name, baseline in expected["meters"].items():
        meter = card["meters"][name]
        plan.require(
            meter.keys() == baseline.keys() and meter["units"] == baseline["units"], "quantity"
        )
        units = D(meter["units"])
        rate = price(meter["usd"], positive=units > 0)
        items[name] = money(units * rate)
    subtotal = sum(map(D, items.values()))
    forecast = spent + D(money(subtotal * (100 + reserve) / 100))
    return {
        "status": "stop" if forecast >= cap * D("0.80") else "within_limit",
        "items_usd": items,
        "subtotal_usd": money(subtotal),
        "forecast_usd": money(forecast),
        "remaining_usd": money(cap - forecast),
        "limit_usd": money(cap),
        "hours": card["hours"],
        "reserve_percent": reserve,
        "accrued_usd": money(spent),
        "target": target,
        "checked_at": now.isoformat(),
        "valid_until": expiry.isoformat(),
    }


def budget_preview(target, data, card, now):
    """Return a monthly resource-group budget body for private review only."""
    assess(target, data, card, now)
    cap = price(card["limit_usd"], cents=True, positive=True)
    plan.require(cap == int(cap), "whole USD monthly budget")
    recipients = data["application"]["alertEmailAddresses"]
    plan.require(isinstance(recipients, list) and 1 <= len(recipients) <= 10, "recipient list")
    for recipient in recipients:
        plan.require(re.fullmatch(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", recipient), "recipient")
    start = now.astimezone(UTC).date().replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1)
    plan.require(
        (now + timedelta(hours=card["hours"])).astimezone(UTC).date() < end, "month boundary"
    )
    return {
        "properties": {
            "category": "Cost",
            "amount": int(cap),
            "timeGrain": "Monthly",
            "timePeriod": {
                "startDate": start.isoformat() + "T00:00:00Z",
                "endDate": end.isoformat() + "T00:00:00Z",
            },
            "notifications": {
                f"{kind}{threshold}": {
                    "enabled": True,
                    "operator": "GreaterThanOrEqualTo",
                    "threshold": threshold,
                    "thresholdType": kind,
                    "contactEmails": recipients,
                }
                for kind, threshold in (
                    ("Actual", 50),
                    ("Actual", 80),
                    ("Actual", 100),
                    ("Forecasted", 100),
                )
            },
        }
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=plan.TARGETS, required=True)
    parser.add_argument(
        "--input", type=Path, help="Private platform plan input. Defaults to a fictional example."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--hours", type=int, help="Emit an unpriced rate card for this duration.")
    mode.add_argument(
        "--card", type=Path, help="Assess a reviewed card and return 2 at 80 percent."
    )
    parser.add_argument(
        "--budget-preview",
        action="store_true",
        help="Print a private USD budget proposal with recipient addresses. Makes no cloud calls.",
    )
    args = parser.parse_args(argv)

    def load(path):
        return json.loads(path.read_text(), object_pairs_hook=plan.unique)

    try:
        data = load(args.input) if args.input else plan.example(args.target)
        if args.budget_preview:
            require_input = args.card is not None and args.input is not None
            plan.require(require_input, "explicit input and rate card required")
            result = budget_preview(args.target, data, load(args.card), datetime.now(UTC))
        elif args.card:
            result = assess(args.target, data, load(args.card), datetime.now(UTC))
        else:
            result = template(args.target, data, args.hours)
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        ArithmeticError,
        plan.support.ParameterError,
    ):
        print(
            "No estimate. Check profile, reviewed prices, time window and limit.", file=sys.stderr
        )
        return 1
    print(json.dumps(result, indent=2))
    return 2 if result.get("status") == "stop" else 0


if __name__ == "__main__":
    sys.exit(main())
