"""A business's address and phone, looked up by name and city with a
read-only web search, for an event's location. Nobody is contacted."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Protocol


class PlaceLookupError(ValueError):
    """The lookup didn't work; the message is safe to text."""


@dataclass(frozen=True, slots=True)
class Place:
    name: str
    address: str
    phone: str
    website: str

    def said(self) -> dict[str, str]:
        return {k: v for k, v in asdict(self).items() if v}


class FindPlace(Protocol):
    async def __call__(self, name: str, city: str) -> list[Place]: ...


def clean_places(found: object) -> list[Place]:
    """At most 3 places that have a name and an address, trimmed."""

    if not isinstance(found, list):
        return []
    places = [
        Place(*(" ".join(str(p.get(k) or "").split())[:200]
                for k in ("name", "address", "phone", "website")))
        for p in found if isinstance(p, dict)
    ]  # fmt: skip
    return [p for p in places if p.name and p.address][:3]
