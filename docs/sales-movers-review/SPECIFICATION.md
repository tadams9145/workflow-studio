# Sales movers review: specification


This is the written specification of the certified type `sales-movers-review`. It covers the request, the two reads, the ranking rule, the benchmark check, the packet and saved result, the example cases, and the expected answers on synthetic data. Every figure is synthetic.

FP&A has not yet confirmed the question or its parameters. Building does not wait on that confirmation, but activating the type in production does. The defaults below are the recorded fallbacks: ten movers, the product key as the tie-break, the mapping in force on the report date, and missing and masked values kept apart from unchanged ones. Each default is a parameter of the rule, so a different answer from FP&A changes the parameter and not the shape of the type.

## 1. The question

For a report date: which ten products in the "all other" group moved most by volume against the compared day? How much did the rest of the group move? Does the source's total for the group agree with the published benchmark? An FP&A reviewer approves the result before it is issued, or returns it.

- **Type ID** `sales-movers-review`, version 1. It reserves no workflow ID, so an analyst builds separately named workflows of it.
- **No model.** The type has no AI draft block and calls no model.
- **Start** is on request. A scheduled start is a later addition.
- **Scope.** None in Release 1, unless FP&A names one. A requester sees their own requests. A reviewer or an auditor sees every request of the type (`06-SPECS.md` section 14, once lane 9H is built).

## 2. The request

One field, `report_date`, a date. In this build it is a choice among the eight synthetic report dates in section 6. With a live source it becomes any business date that the source serves.

## 3. The two reads

Both reads are read-only. They go through the sales-data source adapter (section 7). There is no write operation.

**Movers**, `sales-movers.movers.v1`, input `report_date`. It returns:

| Field | Type | Meaning |
|---|---|---|
| `compared_with` | date | The business day the change is measured against |
| `rows` | list of at most 20 | One row for each mapping record of each product that has a figure for the date. A product with two mapping records gives two rows with the same volumes |
| `rows[].product_key` | text | Stable key of the product. It breaks ties |
| `rows[].product_name` | text | Display name |
| `rows[].group` | `all_other` or `core` | The group of this mapping record |
| `rows[].mapped_from`, `rows[].mapped_until` | date | The record is in force from its first day up to, but not including, its last day. `9999-12-31` means open |
| `rows[].prior_volume`, `rows[].current_volume` | whole units | Volume on the compared day and on the report date |
| `withheld` | list of at most 20 | Products with no figure for the date, one row per mapping record, with the same mapping fields |
| `withheld[].status` | `missing` or `masked` | Missing: the source has no figure. Masked: the figure exists but is not shown |
| `group_total_change` | whole units | The source's own total change for the group. It includes masked figures |

The read may return rows whose mapping is not in force on the report date, or is to another group. The rule decides what counts. Nothing depends on the order of the rows.

**Benchmark**, `sales-movers.benchmark.v1`, input `report_date`. It returns `benchmark_name`, text, and `published_total_change`, whole units or null. Null means no benchmark has been published for the date.

## 4. The rule: `rank-sales-movers`, version 1

One rule version, approved by a second person before use (BU-05), does all the work. It is written in the Studio's rule language and runs in the reviewed evaluator.

1. **Mapping in force.** A row or withheld row counts only if its `group` is `all_other` and `mapped_from <= report_date < mapped_until`.
2. **Change.** For each counted row, `volume_change = current_volume - prior_volume` and `abs_change` is its absolute value.
3. **Unchanged is not withheld.** A counted row whose change is zero is unchanged. It is counted in `unchanged_count` and is not ranked. A withheld product is never treated as a change of zero, never ranked, and never counted as unchanged.
4. **Rank.** The counted rows with a non-zero change are ranked by `abs_change`, largest first. Equal `abs_change` is broken by `product_key`, in ascending order of its characters, whatever the sign of the change. Ranks run from 1 with no gaps.
5. **Take ten.** `top_movers` holds the rows ranked 1 to 10, or all of them if there are fewer. Each entry has `rank`, `product_key`, `product_name`, `prior_volume`, `current_volume`, `volume_change` and `abs_change`. Each entry carries its rank, so the order of the list itself is not significant. The list is in the order the source gave its rows, because the rule language has no sort.
6. **Remainder.** `totals` is one object. `top_ten_change` is the signed sum of the top movers. `remainder_count` and `remainder_change` cover the ranked rows beyond the tenth. `unattributed_change = group_total_change - top_ten_change - remainder_change` is the part of the source's total that no counted row shows. `unchanged_count` is from step 3.
7. **Withheld.** `withheld_values` lists the counted withheld rows as the source gave them, each with its status. `withheld_check` is `none`, `missing`, `masked` or `missing_and_masked`.
8. **Benchmark check.** `benchmark_check` is `not_published` when the benchmark is null, `matches` when it equals `group_total_change`, and `differs` otherwise.
9. **Reconciliation.** `reconciliation` is `balanced` when `unattributed_change` is zero. Otherwise it is `withheld_values` when any counted value is withheld, and `unexplained` when none is.
10. **Route.** `ready_to_issue` when the benchmark matches, the reconciliation is balanced and nothing is withheld. Otherwise `check_findings`. The route is a recommendation. The reviewer decides. It is one expression, not a decision table. The table analyzer cannot reason about lists, and the Studio installs only a version whose analysis is proven.

The checks in steps 7 to 9 are the findings. They are saved with the result.

**Limits.** Up to 20 rows and 20 withheld rows for each read. At that size, with every change equal, the rule takes 6,830 of the evaluator's 10,000 operations. A test holds it below 9,000. The largest corpus date takes 3,914. A read that returns more is refused by the operation's schema before the rule runs, so the run fails visibly and never gives a partial ranking. The rule's explanation keeps its first 200 clauses and is marked as truncated after that, as every rule's is.

## 5. Review and saved result

The review packet shows, and the saved result holds, exactly these eleven fields: `report_date` from the request; `compared_with` and `group_total_change` from the movers read; `benchmark_total_change` from the benchmark read; and the rule's seven outputs, `top_movers`, `totals`, `withheld_values`, `benchmark_check`, `reconciliation`, `withheld_check` and `route`. That is the ranked list, the remainder and the findings. A block takes at most twelve fields, which is why the remainder figures travel as one object. The reviewer is an FP&A reviewer, who holds the review right and is not the requester. The reviewer approves to issue the result, or returns it. A returned request saves nothing.

## 6. Synthetic data and the answer key

The stand-in source holds eight report dates (`packages/workflow-studio-server/src/workflow_studio_server/sales_movers/corpus.py`). Each tests one part of the rule. Prior volume is `1000 + 10 × n` for product `AO-1nn`.

| Report date | Scenario | Top ten in rank order | Top ten | Rest (count, change) | Unattributed | Unchanged | Missing / masked | Benchmark | Reconciliation | Route |
|---|---|---|---:|---|---:|---:|---|---|---|---|
| 2026-03-02 | Baseline. AO-115 has the largest change, but its mapping starts on 4 March | 104, 102, 108, 113, 114, 106, 107, 103, 109, 110 | 740 | 4, 10 | 0 | 0 | — | matches | balanced | ready_to_issue |
| 2026-03-03 | Ties: −600 and +600 for first place, −200 and +200 across tenth place | 102, 106, 105, 109, 104, 107, 110, 108, 112, 103 | 550 | 4, −10 | 0 | 0 | — | matches | balanced | ready_to_issue |
| 2026-03-04 | Mapping. AO-104 moves to `core` on this date, AO-115 joins, AO-116 joins next day | 108, 112, 103, 115, 105, 111, 114, 107, 102, 109 | 705 | 4, 95 | 0 | 0 | — | matches | balanced | ready_to_issue |
| 2026-03-05 | Withheld. AO-107 missing, AO-109 masked (+40 in the total), AO-111 unchanged, AO-104 masked but in `core` | 108, 103, 110, 113, 101, 114, 105, 112, 102, 115 | 555 | 2, 25 | 40 | 1 | 107 / 109 | matches | withheld_values | check_findings |
| 2026-03-06 | The benchmark is 1,440 and the source's total 1,190 | 105, 109, 106, 113, 111, 102, 107, 115, 108, 112 | 1,200 | 5, −10 | 0 | 0 | — | differs | balanced | check_findings |
| 2026-03-09 | No benchmark published | 107, 112, 106, 103, 110, 116, 113, 109, 102, 114 | 115 | 5, 105 | 0 | 0 | — | not_published | balanced | check_findings |
| 2026-03-10 | Seven movers and eight unchanged | 107, 103, 108, 101, 110, 105, 111 | 50 | 0, 0 | 0 | 8 | — | matches | balanced | ready_to_issue |
| 2026-03-11 | The source's total, 680, is 75 more than its rows | 107, 113, 101, 108, 105, 114, 110, 103, 111, 115 | 590 | 5, 15 | 75 | 0 | — | matches | unexplained | check_findings |

Product keys are shown without their `AO-` prefix. The answer key exists three times, and the three are compared in the tests. It is written out by hand here and in `studio_tests/test_sales_movers_answer_key.py`. An oracle in plain Python, `packages/workflow-studio-server/src/workflow_studio_server/sales_movers/answer_key.py`, computes it from the corpus. The rule computes it from what the stand-in source returns. The pack offers the oracle as its answer key (`expected_outputs`). The type rehearsal holds the signed rule receipt, the packet the reviewer reads and the saved result to it.

## 7. The sales-data source adapter

The two reads are operations on the `synthetic-fixture` connection, which is the source connection the Studio has today. The stand-in, `packages/workflow-studio-server/src/workflow_studio_server/sales_movers/source.py`, answers each read from the corpus. Those answers are the operations' approved synthetic cases, so the stand-in sits behind the operations exactly as a live adapter will. Every answer is checked against the read contract in section 3 before it is offered. A date the stand-in does not hold is refused as unavailable, and no result is published.

Use synthetic data only. A live adapter requires approved read-only views and a reviewed broker contract for both reads.

## 8. The example cases

The pack ships example cases for four of the eight dates in section 6: a tie, a mapping change, withheld values and a benchmark that differs. Each states the four checks it expects: `route`, `benchmark_check`, `reconciliation` and `withheld_check`. An analyst runs every example case in one request, which the screen gives up on after 15 seconds. A case of this type costs about 1.1 seconds of processor time, against 0.7 for supplier onboarding. With four cases, the run costs about what supplier onboarding's six do. The other four dates stay on the request form. The API journey test runs all eight dates as real requests through an activated version, and holds each to the answer key.

| Case | Date | Reviewer | Outcome |
|---|---|---|---|
| `ties-by-product-key` | 2026-03-03 | approves | approved |
| `mapping-on-report-date` | 2026-03-04 | approves | approved |
| `withheld-values-accepted` | 2026-03-05 | approves | approved |
| `benchmark-differs` | 2026-03-06 | returns | returned |

The rule version also carries its own cases, on smaller inputs: a tie on sign, a mapping boundary, a missing benchmark, and an unchanged product beside a masked one. An empty read and more than ten movers are tested in Python instead, because the rule's cases travel inside every copy of the type and make each check of it slower.

## 9. What is simulated, and what is open

- **Simulated:** the sales data platform and the benchmark publication. Both are the stand-in on synthetic data. The type's description and the request form say so. `docs/DEMO.md` lists both, and the ranking rule's unconfirmed defaults.
- **For FP&A to confirm**: the question itself, and the parameters ten, product-key tie-break, mapping date and the reading of missing and masked values. Whether an unchanged product may fill a place in the top ten, which this specification says it may not. Who certifies the type (PR-07).
- **Ranking rules.** Unchanged products are not ranked. The source's total includes masked figures, and the difference shows as unattributed change. The benchmark is compared with the source's total, not with the sum of the rows. The list is in source order with explicit ranks.
- **The type rehearsal** compares a rule's outputs by structure. An output that the explanation traces must equal what the receipt holds. An output with no trace is accepted only when the explanation says it was truncated. The receipt must then hold exactly the rule's declared outputs, with no error, under the digest the Studio keeps for them. The explanation keeps its ceiling of 200 clauses.
- **Later:** a scheduled start; a scope, if FP&A names one; the live adapter behind the broker; a source outage as a held run.
