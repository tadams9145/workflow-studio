# Synthetic pricing data

The 43 synthetic pricing cases, generated from a fixed seed, with their answer key and the source
records that serve them (AR-17). The mock source (lane 9A) and the evaluation sets (lane 9G) read
them, so they are a package rather than a folder of tests. No production image installs it.

- `workflow_studio_synthetic.cases`: the corpus, its contracts and the scripted extraction answers.
- `workflow_studio_synthetic.read_broker` and `read_broker_types`: the mapping from cases to source
  records, with the fixture source that serves them.
- `workflow_studio_synthetic.answer_key()`: the cases' answer key, as stored.

Every value is synthetic. The seed string is not changed: the case IDs, and the answer key that
refers to them, are derived from it.
