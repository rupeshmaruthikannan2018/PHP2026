"""Where a memory came from, and how far that lets it go."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Origin(StrEnum):
    USER = "user"  # typed by the signed-in owner of the memory space
    AGENT = "agent"  # the assistant's own words or conclusions
    TOOL = "tool"  # output of a tool; use web or email if the tool only fetched someone else's text
    IMPORT = "import"  # copied from another memory product
    PEER = "peer"  # another person who writes to a shared space
    DOCUMENT = "document"
    EMAIL = "email"
    WEB = "web"
    UNKNOWN = "unknown"


DEFAULT_TRUST: dict[Origin, float] = {
    Origin.USER: 1.0, Origin.AGENT: 0.55, Origin.TOOL: 0.5, Origin.IMPORT: 0.5, Origin.PEER: 0.4,
    Origin.DOCUMENT: 0.3, Origin.EMAIL: 0.2, Origin.WEB: 0.2, Origin.UNKNOWN: 0.1,
}


@dataclass(frozen=True)
class Policy:
    """Every number that changes behaviour, in one place."""

    trust: dict[Origin, float] = field(default_factory=lambda: dict(DEFAULT_TRUST))
    action_trust: float = 0.6  # needed before a memory may drive an action
    # An assistant can be fooled about where a text came from, so its word alone never drives an action. It ranks above
    # outside text only for what is shown and how much may be stored.
    outside_trust: float = 0.55
    read_trust: float = 0.7  # a fact that a language model read from the owner's own words, checked against them
    approved_trust: float = 0.8  # given to an item the owner approved by hand
    procedure_trust: float = 0.7  # needed before "how to do it" memories are stored as active
    source_quota_per_hour: int = 20  # writes from one untrusted source
    space_quota_per_hour: int = 200  # writes from all untrusted sources together
    per_source_results: int = 2  # untrusted results one source may place in one recall, or a quarter of k if more
    unchecked: frozenset[str] = frozenset()  # arguments the action check may skip, such as "pay.currency"
    untrusted_share: float = 0.5  # share of the results for unverified text while trusted results are waiting
    duplicate_overlap: float = 0.9
    stale_overlap: float = 0.45
    similar_overlap: float = 0.6  # above this, the older of two similar notes is marked as maybe outdated
    stale_cap: float = 0.6  # the stale check may hold back at most this share of k
    rrf_k: int = 20
    meaning_weight: float = 0.25  # weight of meaning-based search next to word search
    half_life_days: float = 90.0

    def ceiling(self, origin: Origin) -> float:
        return self.trust.get(origin, 0.0)

    def untrusted(self, trust: float) -> bool:
        """Not enough to act on: nobody but the owner, or someone the owner confirmed, stands behind it."""
        return trust < self.action_trust

    def outside(self, trust: float) -> bool:
        """Text of a stranger. It gets few places in an answer, and only so much of it is stored in an hour."""
        return trust < self.outside_trust
