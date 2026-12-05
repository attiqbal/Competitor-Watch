"""Plans, prices and limits: Free, Starter £19, Growth £49, Agency £129.

Limits come from the costed model in the final plan (data and costs, section 9).
Everything that checks "is this user allowed to..." asks this module, so changing
a limit is a one-line edit here.

Stripe price ids are read from the environment, so the same code runs against
Stripe's test mode and live mode:
    STRIPE_PRICE_STARTER_MONTHLY, STRIPE_PRICE_STARTER_YEARLY,
    STRIPE_PRICE_GROWTH_MONTHLY,  STRIPE_PRICE_GROWTH_YEARLY,
    STRIPE_PRICE_AGENCY_MONTHLY,  STRIPE_PRICE_AGENCY_YEARLY
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from app import config


@dataclass(frozen=True)
class Plan:
    key: str
    name: str
    monthly_gbp: int
    yearly_gbp: int | None
    blurb: str
    competitors: int                 # competitors watched at once
    pages_per_competitor: int        # product pages read per competitor per check
    reports_per_month: int           # "enter your website" reports
    keyword_tracking: int            # ranked keywords tracked per competitor (0 = off)
    digest: str                      # "monthly" | "weekly"
    daily_checks: bool               # False = checked once a week before the digest
    sites: int = 1                   # client sites (Agency)
    rank_keywords: int = 0           # your own searches checked on Google each week (results tracking)
    auto_fix: bool = False           # connect a Shopify store and apply fixes in one click
    features: tuple[str, ...] = field(default_factory=tuple)

    @property
    def paid(self) -> bool:
        return self.monthly_gbp > 0

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__} | {"paid": self.paid}


PLANS: dict[str, Plan] = {
    p.key: p
    for p in [
        Plan(
            key="free", name="Free", monthly_gbp=0, yearly_gbp=None,
            blurb="Try it on one competitor.",
            competitors=1, pages_per_competitor=10, reports_per_month=3,
            keyword_tracking=0, digest="monthly", daily_checks=False, rank_keywords=5,
            features=("1 competitor", "Monthly digest", "3 store reports a month", "5 searches rank-tracked monthly", "Free Chrome extension"),
        ),
        Plan(
            key="starter", name="Starter", monthly_gbp=19, yearly_gbp=190,
            blurb="For a single shop owner.",
            competitors=3, pages_per_competitor=60, reports_per_month=20,
            keyword_tracking=50, digest="weekly", daily_checks=True, rank_keywords=25,
            features=("3 competitors", "Checked every day", "Weekly digest", "50 tracked keywords each", "Before-and-after results on 25 of your searches", "20 store reports a month"),
        ),
        Plan(
            key="growth", name="Growth", monthly_gbp=49, yearly_gbp=490,
            blurb="For shops in a busy category.",
            competitors=10, pages_per_competitor=60, reports_per_month=60,
            keyword_tracking=250, digest="weekly", daily_checks=True, rank_keywords=100, auto_fix=True,
            features=("10 competitors", "Checked every day", "Weekly digest", "250 tracked keywords each", "Keyword-gap report", "Before-and-after results on 100 of your searches",
                      "One-click SEO fixes for Shopify", "60 store reports a month"),
        ),
        Plan(
            key="agency", name="Agency", monthly_gbp=129, yearly_gbp=None,
            blurb="For freelancers and agencies.",
            competitors=30, pages_per_competitor=70, reports_per_month=200,
            keyword_tracking=750, digest="weekly", daily_checks=True, rank_keywords=300, sites=5, auto_fix=True,
            features=("30 competitors", "5 client sites", "One-click SEO fixes for Shopify", "Checked every day", "750 tracked keywords each", "Before-and-after results on 300 searches", "200 store reports a month"),
        ),
    ]
}

ORDER = ["free", "starter", "growth", "agency"]
TRIAL_PLAN = "growth"
TRIAL_DAYS = int(config.env("TRIAL_DAYS", "14"))

# Subscription states in which the user keeps their paid plan.
LIVE_STATUSES = {"active", "trialing", "past_due"}


def get(key: str | None) -> Plan:
    return PLANS.get(key or "free", PLANS["free"])


def for_user(user: Mapping[str, Any] | None) -> Plan:
    """The plan a user is on right now. Anonymous visitors get Free."""
    if user is None:
        return PLANS["free"]
    row = dict(user)
    comped = COMPED_EMAILS.get((row.get("email") or "").lower())
    if comped:
        return get(comped)
    plan = row.get("plan") or "free"
    status = row.get("subscription_status")
    if plan != "free" and status is not None and status not in LIVE_STATUSES:
        return PLANS["free"]
    return get(plan)


def _comped() -> dict[str, str]:
    """COMPED_USERS=me@x.com:agency,friend@y.com:growth gives free accounts a paid plan."""
    out = {}
    for item in config.env("COMPED_USERS").split(","):
        if ":" in item:
            email, key = item.split(":", 1)
            if key.strip() in PLANS:
                out[email.strip().lower()] = key.strip()
    return out


COMPED_EMAILS = _comped()


def price_id(plan_key: str, interval: str) -> str:
    return config.env(f"STRIPE_PRICE_{plan_key.upper()}_{'YEARLY' if interval == 'year' else 'MONTHLY'}")


def plan_for_price(price: str) -> str | None:
    for key in ORDER[1:]:
        if price and price in (price_id(key, "month"), price_id(key, "year")):
            return key
    return None
