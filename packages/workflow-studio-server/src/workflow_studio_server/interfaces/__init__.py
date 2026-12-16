"""Shared interfaces that the Release 1 lanes build against.

Each module declares types, protocols and small pure decisions only. Nothing here opens a
database, calls a source or a model, or registers a route. A lane that implements one of these
interfaces wires it in through the lead. Until then, the stand-ins (``UnavailableBroker``,
``RefusingAdmitter``) refuse every request and never report success.

- ``storage``: the storage interface of ``06-SPECS.md`` section 2.1 item 8 (lanes 7B1, 7B2, 7J).
- ``broker``: the broker call, its answer, intents and receipts, section 4 (lane 7D).
- ``access``: rights declared on routes, callers, scope grants and blocks, section 3 (lane 7C).
- ``content_access``: who may read request content, section 14 (lane 9H).
- ``admission``: admission by source request ID, section 8 (lane 9B).
- ``versions``: version states and their transitions, section 9 (lane 9D).
- ``limits``: the limits of sections 10 and 4.5 with their settings (lanes 7G, 7D).

Names follow the code as it is today (``06-SPECS.md`` section 12 renames them in lane 7A).
"""
