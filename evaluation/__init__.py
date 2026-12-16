"""Model evaluation sets and their harness (``06-SPECS.md`` section 15; lane 9G).

Two sets of synthetic cases for each model operation a certified type ships: accuracy and
adversarial. Both run in the gate against the scripted adapter, to prove the harness. The
command in ``__main__`` runs them against any configured adapter, on request only, and writes a
result naming the model asked for, the model that answered, the prompt's digest, the scores and
the date. This folder is not part of the image.
"""
