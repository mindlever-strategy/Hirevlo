"""List prices in US dollars. frontend/prices.js shows the same numbers; tests/test_usage.py fails if they differ."""

from typing import NamedTuple


class Offer(NamedTuple):
    name: str
    base_cents: int
    included: int
    extra_cents: int
    hard_limit: int | None = None          # None: extra candidates are charged and never stop


TRIAL_RESUMES = 50                      # per company, over all its openings, until one has a paid offer
SCREENINGS_PER_RESUME = 3               # on a trial: the first, and two more after the role's criteria change

OFFERS = {
    "trial": Offer("Trial", 0, 10, 0, 10),
    "single": Offer("Single opening", 5900, 40, 150, 100),
    "small": Offer("Campus drive, 200", 39900, 200, 150),
    "standard": Offer("Campus drive, 500", 79900, 500, 150),
}
