"""The synthetic sales data behind the sales movers review: eight report dates.

Each date is one scenario, written out by hand so that its answer can be checked by hand
(docs/sales-movers-review/SPECIFICATION.md section 6). Volumes are whole units. Every
product, name and figure is invented; nothing is drawn from a real sales platform.

A product's mapping history is the same on every date: a product maps to one group at a
time, from a first day up to, but not including, a last day. The read for a date returns
a row for each mapping record of each product it has a figure for, so a row whose mapping
is not in force on the report date is present and must be left out by the rule.
"""

from dataclasses import dataclass
from typing import Literal

ALL_OTHER = "all_other"
GROUPS = (ALL_OTHER, "core")
OPEN_END = "9999-12-31"
Status = Literal["missing", "masked"]


@dataclass(frozen=True)
class Mapping:
    group: str
    mapped_from: str
    mapped_until: str


@dataclass(frozen=True)
class Day:
    """What the stand-in source holds for one report date."""

    report_date: str
    compared_with: str
    scenario: str
    changes: dict[str, int]  # product key -> volume change against the compared date
    withheld: dict[str, Status]  # product key -> why its figure is not given
    group_total_change: int  # the source's own total for the group, masked figures included
    benchmark_total_change: int | None  # the published benchmark; None until it is published


def _always(group: str = ALL_OTHER) -> tuple[Mapping, ...]:
    return (Mapping(group, "2026-01-01", OPEN_END),)


# Mapping history, by product key. AO-104 leaves the group on 4 March; AO-115 joins on
# 4 March and AO-116 on 5 March.
MAPPINGS: dict[str, tuple[Mapping, ...]] = {
    **{f"AO-{n}": _always() for n in range(101, 115) if n != 104},
    "AO-104": (
        Mapping(ALL_OTHER, "2026-01-01", "2026-03-04"),
        Mapping("core", "2026-03-04", OPEN_END),
    ),
    "AO-115": (Mapping(ALL_OTHER, "2026-03-04", OPEN_END),),
    "AO-116": (Mapping(ALL_OTHER, "2026-03-05", OPEN_END),),
}


def product_name(key: str) -> str:
    return f"Synthetic line {key[3:]}"


def prior_volume(key: str) -> int:
    """The compared day's volume. Every change in the corpus is smaller, so none is negative."""
    return 1000 + 10 * (int(key[3:]) - 100)


DAYS: tuple[Day, ...] = (
    Day(
        report_date="2026-03-02",
        compared_with="2026-02-27",
        scenario="Baseline: fourteen movers, nothing withheld, the benchmark agrees",
        changes={
            "AO-101": 130,
            "AO-102": -480,
            "AO-103": 300,
            "AO-104": 500,
            "AO-105": -90,
            "AO-106": 380,
            "AO-107": -350,
            "AO-108": 450,
            "AO-109": -260,
            "AO-110": 220,
            "AO-111": -180,
            "AO-112": 150,
            "AO-113": -420,
            "AO-114": 400,
            "AO-115": 700,  # mapped to the group only from 4 March
        },
        withheld={},
        group_total_change=750,
        benchmark_total_change=750,
    ),
    Day(
        report_date="2026-03-03",
        compared_with="2026-03-02",
        scenario="Ties: equal absolute changes at first place and across the tenth place",
        changes={
            "AO-101": 150,
            "AO-102": -600,
            "AO-103": 200,
            "AO-104": 350,
            "AO-105": -410,
            "AO-106": 600,
            "AO-107": 300,
            "AO-108": -250,
            "AO-109": 410,
            "AO-110": -275,
            "AO-111": -200,
            "AO-112": 225,
            "AO-113": 80,
            "AO-114": -40,
            "AO-115": -650,  # mapped to the group only from 4 March
        },
        withheld={},
        group_total_change=540,
        benchmark_total_change=540,
    ),
    Day(
        report_date="2026-03-04",
        compared_with="2026-03-03",
        scenario="Mapping: one product leaves the group and one joins on the report date",
        changes={
            "AO-101": 60,
            "AO-102": 140,
            "AO-103": -330,
            "AO-104": 900,
            "AO-105": 270,
            "AO-106": -45,
            "AO-107": 190,
            "AO-108": 510,
            "AO-109": -120,
            "AO-110": 95,
            "AO-111": -230,
            "AO-112": 380,
            "AO-113": -15,
            "AO-114": 205,
            "AO-115": -310,
            "AO-116": 800,  # mapped to the group only from 5 March
        },
        withheld={},
        group_total_change=800,
        benchmark_total_change=800,
    ),
    Day(
        report_date="2026-03-05",
        compared_with="2026-03-04",
        scenario="Withheld: one figure missing, one masked, one product unchanged",
        changes={
            "AO-101": 210,
            "AO-102": -95,
            "AO-103": 330,
            "AO-105": -160,
            "AO-106": 75,
            "AO-108": 440,
            "AO-110": -305,
            "AO-111": 0,
            "AO-112": 120,
            "AO-113": -260,
            "AO-114": 185,
            "AO-115": 90,
            "AO-116": -50,
        },
        # AO-104 is masked too, but it is no longer in the group.
        withheld={"AO-107": "missing", "AO-109": "masked", "AO-104": "masked"},
        # The source's total counts the masked figure, +40, which no row shows.
        group_total_change=620,
        benchmark_total_change=620,
    ),
    Day(
        report_date="2026-03-06",
        compared_with="2026-03-05",
        scenario="Benchmark: the published figure differs from the source's total",
        changes={
            "AO-101": -70,
            "AO-102": 260,
            "AO-103": 115,
            "AO-104": 600,
            "AO-105": 480,
            "AO-106": -340,
            "AO-107": 205,
            "AO-108": -160,
            "AO-109": 390,
            "AO-110": 55,
            "AO-111": -275,
            "AO-112": 140,
            "AO-113": 310,
            "AO-114": -25,
            "AO-115": 190,
            "AO-116": -85,
        },
        withheld={},
        group_total_change=1190,
        benchmark_total_change=1440,
    ),
    Day(
        report_date="2026-03-09",
        compared_with="2026-03-06",
        scenario="Benchmark: no figure has been published for the date",
        changes={
            "AO-101": 45,
            "AO-102": -130,
            "AO-103": 260,
            "AO-104": -700,
            "AO-105": -20,
            "AO-106": 310,
            "AO-107": -415,
            "AO-108": 95,
            "AO-109": 170,
            "AO-110": -240,
            "AO-111": 60,
            "AO-112": -355,
            "AO-113": 185,
            "AO-114": 130,
            "AO-115": -75,
            "AO-116": 200,
        },
        withheld={},
        group_total_change=220,
        benchmark_total_change=None,
    ),
    Day(
        report_date="2026-03-10",
        compared_with="2026-03-09",
        scenario="Few movers: seven products moved and eight are unchanged",
        changes={
            "AO-101": 35,
            "AO-102": 0,
            "AO-103": -60,
            "AO-104": 300,
            "AO-105": 15,
            "AO-106": 0,
            "AO-107": 90,
            "AO-108": -45,
            "AO-109": 0,
            "AO-110": 25,
            "AO-111": -10,
            "AO-112": 0,
            "AO-113": 0,
            "AO-114": 0,
            "AO-115": 0,
            "AO-116": 0,
        },
        withheld={},
        group_total_change=50,
        benchmark_total_change=50,
    ),
    Day(
        report_date="2026-03-11",
        compared_with="2026-03-10",
        scenario="Unexplained: the source's total is not the sum of its rows",
        changes={
            "AO-101": 330,
            "AO-102": 20,
            "AO-103": -145,
            "AO-104": 555,
            "AO-105": 260,
            "AO-106": -95,
            "AO-107": 410,
            "AO-108": -290,
            "AO-109": 55,
            "AO-110": 175,
            "AO-111": -120,
            "AO-112": 65,
            "AO-113": -380,
            "AO-114": 240,
            "AO-115": 110,
            "AO-116": -30,
        },
        withheld={},
        group_total_change=680,
        benchmark_total_change=680,
    ),
)

REPORT_DATES: tuple[str, ...] = tuple(day.report_date for day in DAYS)


def day(report_date: str) -> Day:
    """The scenario for a report date; raise KeyError for a date the corpus does not hold."""
    for item in DAYS:
        if item.report_date == report_date:
            return item
    raise KeyError(report_date)
