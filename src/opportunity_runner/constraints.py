"""Configurable & context-driven hard constraint filtering.

Filters out out-of-area or explicitly excluded opportunities *before* they
consume LLM tokens, enter the leaderboard, or reach the Discord review queue.
Zero personal policy is hardcoded: all defaults are permissive until configured
via environment variables or read from personal-context.
"""

from __future__ import annotations

import contextlib
import math
import re
from dataclasses import dataclass, field
from typing import Any

from opportunity_runner.models import Candidate
from opportunity_runner.personal_context_client import PersonalContextSnapshot

# Approximate lat/lon centroids for common US/TX metros so radius checks work
# offline without an external geocoding API.
_CITY_COORDS: dict[tuple[str, str], tuple[float, float]] = {
    ("san antonio", "tx"): (29.4241, -98.4936),
    ("new braunfels", "tx"): (29.7030, -98.1245),
    ("boerne", "tx"): (29.7947, -98.7320),
    ("schertz", "tx"): (29.5522, -98.2697),
    ("seguin", "tx"): (29.5688, -97.9647),
    ("austin", "tx"): (30.2672, -97.7431),
    ("houston", "tx"): (29.7604, -95.3698),
    ("dallas", "tx"): (32.7767, -96.7970),
    ("fort worth", "tx"): (32.7555, -97.3308),
    ("el paso", "tx"): (31.7619, -106.4850),
    ("new york", "ny"): (40.7128, -74.0060),
    ("san francisco", "ca"): (37.7749, -122.4194),
    ("los angeles", "ca"): (34.0522, -118.2437),
    ("seattle", "wa"): (47.6062, -122.3321),
    ("chicago", "il"): (41.8781, -87.6298),
    ("boston", "ma"): (42.3601, -71.0589),
    ("denver", "co"): (39.7392, -104.9903),
    ("miami", "fl"): (25.7617, -80.1918),
    ("atlanta", "ga"): (33.7490, -84.3880),
}

_COUNTRY_ALIASES: dict[str, str] = {
    "us": "US",
    "usa": "US",
    "united states": "US",
    "united states of america": "US",
    "jp": "JP",
    "japan": "JP",
    "cn": "CN",
    "china": "CN",
    "uk": "GB",
    "gb": "GB",
    "united kingdom": "GB",
    "ca": "CA",
    "canada": "CA",
    "de": "DE",
    "germany": "DE",
    "fr": "FR",
    "france": "FR",
    "in": "IN",
    "india": "IN",
    "au": "AU",
    "australia": "AU",
    "sg": "SG",
    "singapore": "SG",
    "ie": "IE",
    "ireland": "IE",
}

_STATE_ALIASES: dict[str, str] = {
    "texas": "TX",
    "california": "CA",
    "new york": "NY",
    "washington": "WA",
    "illinois": "IL",
    "massachusetts": "MA",
    "colorado": "CO",
    "florida": "FL",
    "georgia": "GA",
}

# Fallback regex cues for non-US countries/cities when structured location is absent.
_TEXT_COUNTRY_CUES: tuple[tuple[str, str], ...] = (
    (r"\b(?:tokyo|osaka|japan)\b", "JP"),
    (r"\b(?:beijing|shanghai|shenzhen|china)\b", "CN"),
    (r"\b(?:london|manchester|united kingdom)\b", "GB"),
    (r"\b(?:berlin|munich|germany)\b", "DE"),
    (r"\b(?:paris|france)\b", "FR"),
    (r"\b(?:bangalore|bengaluru|mumbai|hyderabad|india)\b", "IN"),
    (r"\b(?:sydney|melbourne|australia)\b", "AU"),
    (r"\b(?:toronto|vancouver|montreal|canada)\b", "CA"),
    (r"\b(?:singapore)\b", "SG"),
    (r"\b(?:dublin|ireland)\b", "IE"),
)


def _normalize_country(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    return _COUNTRY_ALIASES.get(cleaned, cleaned.upper())


def _normalize_state(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    return _STATE_ALIASES.get(cleaned, cleaned.upper())


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two (lat, lon) points in statute miles."""
    radius_miles = 3958.7613
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * radius_miles * math.asin(min(1.0, math.sqrt(a)))


@dataclass(frozen=True)
class HardConstraints:
    """Configurable hard constraints for pre-evaluation noise filtering."""

    home_city: str | None = None
    home_state: str | None = None
    home_country: str | None = None
    radius_miles: float | None = None
    allow_remote: bool = True
    remote_only: bool = False
    exclude_keywords: tuple[str, ...] = ()
    exclude_countries: tuple[str, ...] = ()
    require_location_match: bool = False

    @property
    def is_active(self) -> bool:
        return bool(
            self.home_city
            or self.home_state
            or self.home_country
            or self.remote_only
            or self.exclude_keywords
            or self.exclude_countries
        )

    def merged_with_context(
        self,
        snapshot: PersonalContextSnapshot | None,
    ) -> HardConstraints:
        """Merge explicit config constraints with any constraints declared in personal-context."""
        if snapshot is None or not snapshot.available:
            return self

        home_city = self.home_city
        home_state = self.home_state
        home_country = self.home_country
        radius_miles = self.radius_miles
        allow_remote = self.allow_remote
        remote_only = self.remote_only
        exclude_keywords = list(self.exclude_keywords)
        exclude_countries = list(self.exclude_countries)

        for proj in snapshot.projections.values():
            data = proj.data
            if not isinstance(data, dict):
                continue
            constraints_block = data.get("constraints")
            if isinstance(constraints_block, dict):
                home_city = home_city or _opt_str(constraints_block.get("home_city"))
                home_state = home_state or _opt_str(constraints_block.get("home_state"))
                home_country = home_country or _opt_str(constraints_block.get("home_country"))
                if radius_miles is None and constraints_block.get("radius_miles") is not None:
                    with contextlib.suppress(TypeError, ValueError):
                        radius_miles = float(constraints_block["radius_miles"])
                if "remote_only" in constraints_block:
                    remote_only = remote_only or bool(constraints_block["remote_only"])
                if (
                    "allow_remote" in constraints_block
                    and constraints_block["allow_remote"] is False
                ):
                    allow_remote = False
                for kw in _str_list(constraints_block.get("exclude_keywords")):
                    if kw.lower() not in {k.lower() for k in exclude_keywords}:
                        exclude_keywords.append(kw)
                for country in _str_list(constraints_block.get("exclude_countries")):
                    if country.lower() not in {c.lower() for c in exclude_countries}:
                        exclude_countries.append(country)

            # Also pick up explicit exclusions lists at top level if present
            for key in ("exclusions", "hard_exclusions"):
                for kw in _str_list(data.get(key)):
                    if kw.lower() not in {k.lower() for k in exclude_keywords}:
                        exclude_keywords.append(kw)

        return HardConstraints(
            home_city=home_city,
            home_state=home_state,
            home_country=home_country,
            radius_miles=radius_miles,
            allow_remote=allow_remote,
            remote_only=remote_only,
            exclude_keywords=tuple(exclude_keywords),
            exclude_countries=tuple(exclude_countries),
            require_location_match=self.require_location_match,
        )


@dataclass(frozen=True)
class ConstraintCheckResult:
    """Outcome of checking a candidate against HardConstraints."""

    passed: bool
    reasons: list[str] = field(default_factory=list)


def _opt_str(val: Any) -> str | None:
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def _str_list(val: Any) -> list[str]:
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    if isinstance(val, (list, tuple, set)):
        return [str(item).strip() for item in val if str(item).strip()]
    return []


def _extract_location(candidate: Candidate) -> dict[str, Any]:
    raw = candidate.metadata.get("location")
    if isinstance(raw, dict):
        return dict(raw)
    return {}


def check_hard_constraints(
    candidate: Candidate,
    constraints: HardConstraints,
) -> ConstraintCheckResult:
    """Evaluate a candidate against hard constraints (keywords, location/radius, remote)."""
    if not constraints.is_active:
        return ConstraintCheckResult(passed=True)

    reasons: list[str] = []
    text = f"{candidate.title} {candidate.summary}".strip()
    text_lower = text.lower()

    # 1. Explicit keyword exclusions (word/phrase boundary match)
    for kw in constraints.exclude_keywords:
        kw_clean = kw.strip().lower()
        if not kw_clean:
            continue
        pattern = r"\b" + re.escape(kw_clean) + r"\b"
        if re.search(pattern, text_lower):
            reasons.append(f"Excluded by hard keyword constraint: '{kw.strip()}'.")

    # 2. Extract structured location + fallback text cues
    loc = _extract_location(candidate)
    city = _opt_str(loc.get("city"))
    state = _normalize_state(_opt_str(loc.get("state")))
    country = _normalize_country(_opt_str(loc.get("country")))
    work_mode = (_opt_str(loc.get("work_mode")) or "").lower()
    raw_loc = _opt_str(loc.get("raw")) or ""

    if not work_mode:
        if re.search(r"\bremote\b", f"{raw_loc} {candidate.title}".lower()):
            work_mode = "remote"
        elif re.search(r"\bhybrid\b", f"{raw_loc} {candidate.title}".lower()):
            work_mode = "hybrid"
        elif re.search(r"\bon[- ]?site\b", f"{raw_loc} {candidate.title}".lower()):
            work_mode = "onsite"

    if not country:
        for pattern, inferred_country in _TEXT_COUNTRY_CUES:
            if re.search(pattern, f"{raw_loc} {candidate.title}".lower()):
                country = inferred_country
                break

    # 3. Excluded countries
    excluded_countries = {
        c for raw_c in constraints.exclude_countries if (c := _normalize_country(raw_c))
    }
    if country and country in excluded_countries:
        reasons.append(f"Location country '{country}' is explicitly excluded.")

    # 4. Remote-only constraint
    if (
        constraints.remote_only
        and work_mode != "remote"
        and (work_mode in {"onsite", "hybrid"} or city or state)
    ):
        reasons.append(
            f"Requires remote-only, but candidate is '{work_mode or 'non-remote'}' "
            f"({raw_loc or city or state or 'unspecified'})."
        )

    # 5. Geographic fit (country / state / city / radius)
    home_country = _normalize_country(constraints.home_country)
    home_state = _normalize_state(constraints.home_state)
    home_city = constraints.home_city.strip().lower() if constraints.home_city else None

    is_remote_allowed = work_mode == "remote" and constraints.allow_remote

    if country and home_country and country != home_country:
        # Even if remote, non-home-country roles usually have work-auth/timezone barriers
        reasons.append(
            f"Out of country: candidate is in '{country}', home country is '{home_country}'."
        )
    elif not is_remote_allowed:
        if state and home_state and state != home_state:
            reasons.append(
                f"Out of state: candidate is in '{state}', home state is '{home_state}'."
            )
        elif city and home_city:
            cand_city_lower = city.lower()
            if cand_city_lower != home_city:
                # Check radius if we have coordinates for both cities
                home_key = (home_city, (home_state or "").lower())
                cand_key = (cand_city_lower, (state or home_state or "").lower())
                home_coords = _CITY_COORDS.get(home_key)
                cand_coords = _CITY_COORDS.get(cand_key)
                if (
                    constraints.radius_miles is not None
                    and home_coords is not None
                    and cand_coords is not None
                ):
                    dist = haversine_miles(
                        home_coords[0], home_coords[1], cand_coords[0], cand_coords[1]
                    )
                    if dist > constraints.radius_miles:
                        reasons.append(
                            f"Out of radius: '{city}' is ~{dist:.0f} miles from "
                            f"'{constraints.home_city}' (max {constraints.radius_miles:.0f} mi)."
                        )
                elif constraints.radius_miles is not None:
                    reasons.append(
                        f"Out of area: '{city}' does not match home city "
                        f"'{constraints.home_city}'."
                    )
        elif constraints.require_location_match and not (city or state or work_mode == "remote"):
            reasons.append("Location metadata missing and require_location_match is enabled.")

    return ConstraintCheckResult(passed=len(reasons) == 0, reasons=reasons)
