"""The one canonical reference for each attachment operation (06-SPECS 4.1, 4.2 rule 1, 4.7, 15).

Studio's client and the broker's dispatch both take these two references from here, and the
broker resolves a call against them before it touches a source (``canonical``).

``extract-from-attachments`` is a model operation, so its digest covers what a release owner
approves (06-SPECS 15 item 5): the digest of lane 9I's actual prompt text, the output shape
(lane 9I's ``Extraction`` wire form) and the fields it extracts. A different prompt, shape or
field list is a different digest, so a new operation version that a release owner must approve.

The digest that pricing review version 2 releases pin today, ``pack.OPERATION_DIGESTS[EXTRACT]``,
names another prompt identifier and the older ``{lines, files}`` shape. It is not this
operation. Releases that pin it keep running in process exactly as they do, and the broker
never answers it remotely: a release runs remote extraction only once a pack version pins
``EXTRACT_REF``'s digest and is certified again (``release_allows``). Until then its
AI-assisted check shows "not verified", which changes no route.

``fetch-attachment`` is a source read (read 5 of the pricing source contract) for an entitled
reader. Like the other source reads it is approved by the contract, not by a release.
"""

from collections.abc import Mapping
from typing import Literal

from ..contracts import digest
from ..interfaces.broker import OperationRef
from .attachments import EXTRACT, FETCH, PRICING_FIELDS, PROMPT_DIGEST

SOURCE_CONTRACT = "pricing-source@1"
EXTRACTION_SHAPE = "attachment-extraction@1"
DOWNLOAD_SHAPE = "attachment-download@1"

EXTRACT_REF = OperationRef(
    EXTRACT,
    digest(
        {
            "id": EXTRACT,
            "prompt_digest": PROMPT_DIGEST,
            "shape": EXTRACTION_SHAPE,
            "fields": dict(PRICING_FIELDS),
        }
    ),
    "generate",
)
FETCH_REF = OperationRef(
    FETCH,
    digest(
        {"id": FETCH, "contract": SOURCE_CONTRACT, "read": "attachment", "shape": DOWNLOAD_SHAPE}
    ),
    "read",
)
CANONICAL: Mapping[str, OperationRef] = {EXTRACT: EXTRACT_REF, FETCH: FETCH_REF}

# The code an alternate reference is refused with: an operation the broker's table does not hold.
OPERATION_UNKNOWN = "operation_unknown"


class AttachmentOperationRefused(ValueError):
    code = OPERATION_UNKNOWN


def canonical(ref: OperationRef) -> Literal["extract", "fetch"]:
    """Which attachment operation a call names. Any other ID, digest or effect is refused, and
    the broker refuses it before any source is read."""
    if CANONICAL.get(ref.id) != ref:
        raise AttachmentOperationRefused("Not a canonical attachment operation.")
    return "extract" if ref.id == EXTRACT else "fetch"


def release_allows(pinned_operations: Mapping[str, str], ref: OperationRef) -> bool:
    """Whether a release may make this call. Extraction needs the release to pin its digest;
    a download is a contract read that no release pins."""
    canonical(ref)
    return ref == FETCH_REF or pinned_operations.get(EXTRACT) == EXTRACT_REF.digest


def served_as_approved(prompt_digest: str | None) -> bool:
    """An extraction answer names the prompt it was asked with; only the approved one stands."""
    return prompt_digest == PROMPT_DIGEST


SourceMark = Literal["synthetic", "live"]
Profile = Literal["development", "production"]


def source_mark_allowed(profile: Profile, pinned: SourceMark | None, seen: SourceMark) -> bool:
    """Studio's own check of a source answer's data mark, from what studio knows itself.

    - Development never reads a live source (AR-10), so a live mark there is refused.
    - Every answer for a request carries the mark that request was admitted with: a change is
      refused, whatever a later answer says.
    - In the production profile studio has no setting of its own that says synthetic or live
      (06-SPECS 1 gives that to the broker, ``BROKER_SOURCE_<NAME>_DATA``, which refuses a
      mismatched answer at the adapter). Studio does not read ``BROKER_SOURCE_*``.
    """
    if profile == "development" and seen != "synthetic":
        return False
    return pinned is None or pinned == seen
