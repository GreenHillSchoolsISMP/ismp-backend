"""Turn a GPS reading into the name of the place, using OpenStreetMap.

Everything here is free and needs no key or account:

* Overpass finds the named building, school or shop the reporter is inside, or
  the nearest one within the accuracy of the GPS fix.
* Nominatim gives the road, area and town around it.

Together they make a readable place such as "Science Block, Greenhill
Academy, Kisaasi Road". The lookups are made from the server, so the
reporter's phone never talks to a third party, and answers are remembered for
a day so the free services are not asked the same thing twice.

A lookup can never fail a report: any problem gives ``None`` and the form
falls back to showing the coordinates.
"""

import logging
import math
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

# Overpass is a free community service and often slow or at capacity, so
# several servers are asked at once and the first good answer wins.
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
# The most the lookup waits for a named place before using what it has.
PLACE_BUDGET_SECONDS = 5
NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
TIMEOUT_SECONDS = 6
CACHE_SECONDS = 24 * 60 * 60

# How far from the reading to look for a named place. A tight GPS fix narrows
# the search; a poor one widens it, within sensible limits. The floor is wide
# enough to reach a school or block the reporter is standing inside.
MIN_RADIUS_M = 40
MAX_RADIUS_M = 150

# Named things that make a good "where I am", with how much each is preferred
# when two are equally close (lower is better).
PLACE_PREFERENCE = {
    "school": 0,
    "college": 0,
    "university": 0,
    "kindergarten": 0,
    "hospital": 1,
    "clinic": 1,
    "place_of_worship": 2,
    "marketplace": 2,
    "restaurant": 3,
    "cafe": 3,
    "bank": 3,
    "fuel": 3,
}

SPOT_KEYS = ("amenity", "building", "school", "shop", "tourism", "office")
ROAD_KEYS = ("road", "pedestrian", "footway", "path")
AREA_KEYS = ("neighbourhood", "suburb", "quarter", "village", "hamlet")
TOWN_KEYS = ("city", "town", "municipality", "city_district", "county")


def user_agent():
    """Both services ask apps to say who is calling."""
    return getattr(settings, "ISMP_GEOCODE_USER_AGENT", "GreenHill-ISMP/1.0")


def _radius(accuracy):
    try:
        radius = float(accuracy)
    except (TypeError, ValueError):
        return MIN_RADIUS_M * 2
    return max(MIN_RADIUS_M, min(MAX_RADIUS_M, radius))


def _distance_m(lat1, lon1, lat2, lon2):
    """Straight-line distance between two points, in metres."""
    radius = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    d_phi = p2 - p1
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(d_lambda / 2) ** 2
    )
    return 2 * radius * math.asin(math.sqrt(a))


def _overpass_query(latitude, longitude, radius):
    around = f"(around:{int(radius)},{latitude},{longitude})"
    return f"""
[out:json][timeout:{TIMEOUT_SECONDS}];
(
  nwr{around}["name"]["amenity"];
  nwr{around}["name"]["building"];
  nwr{around}["name"]["landuse"="education"];
  nwr{around}["name"]["shop"];
  nwr{around}["name"]["office"];
  nwr{around}["name"]["tourism"];
);
out tags center bb 60;
"""


def _bbox_area(element):
    """Rough size of what an element covers, to tell a block from a campus."""
    bounds = element.get("bounds")
    if not bounds:
        return float("inf")
    height = _distance_m(
        bounds["minlat"], bounds["minlon"], bounds["maxlat"], bounds["minlon"]
    )
    width = _distance_m(
        bounds["minlat"], bounds["minlon"], bounds["minlat"], bounds["maxlon"]
    )
    return height * width


def _name(element):
    return ((element.get("tags") or {}).get("name") or "").strip()


def _contains(element, latitude, longitude):
    """True when the point is inside the area the element covers."""
    bounds = element.get("bounds")
    if not bounds:
        return False
    return (
        bounds["minlat"] <= latitude <= bounds["maxlat"]
        and bounds["minlon"] <= longitude <= bounds["maxlon"]
    )


def _centre(element):
    centre = element.get("center")
    if centre and "lat" in centre and "lon" in centre:
        return centre["lat"], centre["lon"]
    if "lat" in element and "lon" in element:
        return element["lat"], element["lon"]
    return None


def _pick_place(elements, latitude, longitude):
    """The most useful name for where the reporter is, or [].

    Things the reporter is inside come first: the smallest one (a block) leads,
    and the next larger named one (the school) follows it. If they are inside
    nothing named, the nearest named place within reach is used instead.
    """
    inside = [e for e in elements if _name(e) and _contains(e, latitude, longitude)]
    inside.sort(key=_bbox_area)
    names = []
    for element in inside:
        name = _name(element)
        if name.lower() not in (n.lower() for n in names):
            names.append(name)
    if names:
        return names[:2]

    nearby = []
    for element in elements:
        name = _name(element)
        centre = _centre(element)
        if not name or centre is None:
            continue
        tags = element.get("tags") or {}
        rank = PLACE_PREFERENCE.get(tags.get("amenity"), 5)
        distance = _distance_m(latitude, longitude, centre[0], centre[1])
        nearby.append((distance, rank, name))
    if not nearby:
        return []
    nearby.sort()
    return [nearby[0][2]]


def _ask_overpass(url, query):
    """One server's elements, or None if it failed or is at capacity."""
    try:
        response = requests.post(
            url,
            data={"data": query},
            headers={"User-Agent": user_agent()},
            timeout=PLACE_BUDGET_SECONDS,
        )
        if response.status_code != 200:
            return None
        return response.json().get("elements") or []
    except (requests.RequestException, ValueError):
        return None


def _named_places(latitude, longitude, accuracy):
    """The named place(s) around the reading, closest meaning first.

    Every server is asked at once; the first that answers properly is used and
    the rest are not waited for.
    """
    query = _overpass_query(latitude, longitude, _radius(accuracy))
    pool = ThreadPoolExecutor(max_workers=len(OVERPASS_URLS))
    try:
        waiting = {pool.submit(_ask_overpass, url, query) for url in OVERPASS_URLS}
        while waiting:
            done, waiting = wait(
                waiting, timeout=PLACE_BUDGET_SECONDS, return_when=FIRST_COMPLETED
            )
            if not done:
                break
            for future in done:
                elements = future.result()
                if elements is not None:
                    return _pick_place(elements, latitude, longitude)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return []


def _first(address, keys):
    for key in keys:
        value = (address.get(key) or "").strip()
        if value:
            return value
    return None


def _street_parts(latitude, longitude):
    """The spot's own name, road, area and town, from Nominatim.

    Nominatim answers quickly and, when the point is on a mapped building or
    place, names it, so this still gives a place if Overpass is too busy.
    """
    try:
        response = requests.get(
            NOMINATIM_URL,
            params={
                "format": "jsonv2",
                "lat": latitude,
                "lon": longitude,
                "zoom": 18,
                "addressdetails": 1,
                "accept-language": "en",
            },
            headers={"User-Agent": user_agent()},
            timeout=TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            return None, None, None, None
        data = response.json()
        address = data.get("address") or {}
        spot = (data.get("name") or "").strip() or _first(address, SPOT_KEYS)
        return (
            spot,
            _first(address, ROAD_KEYS),
            _first(address, AREA_KEYS),
            _first(address, TOWN_KEYS),
        )
    except (requests.RequestException, ValueError, AttributeError):
        return None, None, None, None


def _compose(places, road, area, town):
    """Up to three names, most specific first, with no repeats."""
    parts = []
    for part in [*places, road, area or town]:
        if part and part.lower() not in (p.lower() for p in parts):
            parts.append(part)
    if town and len(parts) < 3 and town.lower() not in (p.lower() for p in parts):
        parts.append(town)
    return ", ".join(parts[:3]) if parts else None


def reverse_geocode(latitude, longitude, accuracy=None):
    """A readable name for the place at these coordinates, or None.

    None means "could not tell"; the caller then shows the coordinates.
    """
    # About 11 m of rounding: people in the same room share an answer.
    key = f"geocode:{round(latitude, 4)}:{round(longitude, 4)}:{int(_radius(accuracy))}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None

    # The two lookups do not depend on each other, so they run side by side.
    with ThreadPoolExecutor(max_workers=2) as pool:
        named = pool.submit(_named_places, latitude, longitude, accuracy)
        street = pool.submit(_street_parts, latitude, longitude)
        places = named.result()
        spot, road, area, town = street.result()
    # Overpass names what the reporter is inside or next to; if it had nothing,
    # the name Nominatim found for the spot itself is used instead.
    place = _compose(places or ([spot] if spot else []), road, area, town)

    if place is None:
        logger.info("OpenStreetMap could not name a place for a report.")
    # An empty answer is remembered too, briefly, so a dead spot is not asked
    # about again straight away.
    cache.set(key, place or "", CACHE_SECONDS if place else 300)
    return place
