# Sales movers review

This starter ranks the ten largest movers in the "all other" group on a
synthetic report date, totals the rest against the group, lists missing and
masked figures, and checks the published benchmark. One approved rule does the
ranking and recommends a route. An FP&A reviewer approves the result before it
is issued, or returns it. No model is used.

Run `workflow-studio validate workflow.bundle.json` to check the pinned bundle
offline. With the local Studio runtime installed, run `workflow-studio test` from
this folder to exercise the bundled requests and both reviewer decisions.
Every figure comes from a synthetic stand-in. Nothing connects to a sales data
platform or a model.
