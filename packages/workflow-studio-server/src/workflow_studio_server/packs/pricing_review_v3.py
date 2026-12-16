"""Pricing change review, version 3: version 2 with its extraction made by the broker service.

Everything a workflow of this type does is version 2's: the same blocks, the same guideline
table, the same example cases and the same case runner. What differs is what the type approves
for extraction (``pricing_v2.pack.operation_digests``): lane 9I's prompt, fields and shape at
``broker.attachment_operations.EXTRACT_REF``, which the broker service performs, instead of
version 2's in-process extraction. A different approved operation is a different type version,
so a version 3 release needs its own certification record (06-SPECS 15 item 5); a version 2
record never counts for it, and version 2 releases keep running exactly as before.
"""

from dataclasses import replace

from workflow_studio_sdk.certified_types import CertifiedType

from ..pricing_v2 import pack
from . import pricing_review_v2 as v2

DESCRIPTION = (
    "Review a synthetic source price request by its request ID. The broker service reads the "
    "attachments and proposes document values; rules from an approved guideline table "
    "recommend a route, and a person decides."
)

DESCRIPTOR = CertifiedType.model_validate(
    {
        **v2.DESCRIPTOR.document(),
        # Both certified versions share the same admission, scope and result declaration.
        "version": pack.SERVICE_EXTRACTION_VERSION,
        "label": "Pricing change review (version 3)",
        "description": DESCRIPTION,
        "code_prefix": "pricing_v3",
    }
)

PACK = replace(v2.PACK, descriptor=DESCRIPTOR)
