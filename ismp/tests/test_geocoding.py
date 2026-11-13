import pytest
import requests
from django.core.cache import cache
from rest_framework.test import APIClient

from ismp import geocoding

URL = "/api/v1/geocode/reverse/"

# A point in the middle of a small block that sits inside a larger school.
LAT, LNG = 0.3560, 32.6170


class FakeResponse:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code

    def json(self):
        return self._data


def block(name, half=0.0003, **tags):
    """A named building whose outline surrounds the point."""
    return {
        "type": "way",
        "tags": {"name": name, "building": "yes", **tags},
        "bounds": {
            "minlat": LAT - half,
            "maxlat": LAT + half,
            "minlon": LNG - half,
            "maxlon": LNG + half,
        },
    }


def shop(name, lat, lng, **tags):
    return {"type": "node", "lat": lat, "lon": lng, "tags": {"name": name, "shop": "yes", **tags}}


NOMINATIM = {
    "name": "",
    "address": {"road": "Kisaasi Road", "suburb": "Kisaasi", "city": "Kampala"},
}


@pytest.fixture(autouse=True)
def fresh_cache():
    cache.clear()
    yield
    cache.clear()


def _fake(monkeypatch, elements=(), nominatim=NOMINATIM, overpass_ok=True):
    def post(url, **kwargs):
        if not overpass_ok:
            return FakeResponse({}, status_code=502)
        return FakeResponse({"elements": list(elements)})

    monkeypatch.setattr(geocoding.requests, "post", post)
    monkeypatch.setattr(
        geocoding.requests, "get", lambda *a, **k: FakeResponse(nominatim)
    )


def test_the_block_the_reporter_is_in_leads_and_its_school_follows(monkeypatch):
    _fake(
        monkeypatch,
        [
            block("Greenhill Academy", half=0.003, amenity="school"),
            block("Science Block", half=0.0002),
        ],
    )

    assert (
        geocoding.reverse_geocode(LAT, LNG, accuracy=10)
        == "Science Block, Greenhill Academy, Kisaasi Road"
    )


def test_the_nearest_named_place_is_used_when_inside_nothing(monkeypatch):
    _fake(
        monkeypatch,
        [
            shop("Far Shop", LAT + 0.0008, LNG),
            shop("Corner Shop", LAT + 0.0001, LNG),
        ],
    )

    assert geocoding.reverse_geocode(LAT, LNG) == "Corner Shop, Kisaasi Road, Kisaasi"


def test_a_school_beats_a_shop_at_the_same_distance(monkeypatch):
    school = shop("Little School", LAT + 0.0002, LNG)
    school["tags"] = {"name": "Little School", "amenity": "school"}
    _fake(monkeypatch, [shop("Tuck Shop", LAT + 0.0002, LNG), school])

    assert geocoding.reverse_geocode(LAT, LNG).startswith("Little School")


def test_nominatims_own_name_is_used_when_overpass_is_busy(monkeypatch):
    _fake(
        monkeypatch,
        overpass_ok=False,
        nominatim={**NOMINATIM, "name": "Greenhill Buwaate"},
    )

    assert (
        geocoding.reverse_geocode(LAT, LNG) == "Greenhill Buwaate, Kisaasi Road, Kisaasi"
    )


def test_the_road_and_town_still_name_the_place_with_no_building(monkeypatch):
    _fake(monkeypatch, overpass_ok=False)

    assert geocoding.reverse_geocode(LAT, LNG) == "Kisaasi Road, Kisaasi, Kampala"


def test_nothing_found_gives_none(monkeypatch):
    _fake(monkeypatch, overpass_ok=False, nominatim={})

    assert geocoding.reverse_geocode(LAT, LNG) is None


def test_an_unreachable_service_gives_none_and_never_raises(monkeypatch):
    def down(*args, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(geocoding.requests, "post", down)
    monkeypatch.setattr(geocoding.requests, "get", down)

    assert geocoding.reverse_geocode(LAT, LNG) is None


def test_the_same_spot_is_not_looked_up_twice(monkeypatch):
    calls = {"n": 0}

    def post(url, **kwargs):
        calls["n"] += 1
        return FakeResponse({"elements": [block("Science Block")]})

    monkeypatch.setattr(geocoding.requests, "post", post)
    monkeypatch.setattr(
        geocoding.requests, "get", lambda *a, **k: FakeResponse(NOMINATIM)
    )

    first = geocoding.reverse_geocode(LAT, LNG, accuracy=10)
    calls_after_first = calls["n"]
    second = geocoding.reverse_geocode(LAT, LNG, accuracy=10)

    assert first == second
    assert calls["n"] == calls_after_first


def test_the_services_are_told_who_is_asking(monkeypatch, settings):
    settings.ISMP_GEOCODE_USER_AGENT = "TestSchool/9"
    seen = []

    def post(url, **kwargs):
        seen.append(kwargs["headers"]["User-Agent"])
        return FakeResponse({"elements": []})

    def get(url, **kwargs):
        seen.append(kwargs["headers"]["User-Agent"])
        return FakeResponse(NOMINATIM)

    monkeypatch.setattr(geocoding.requests, "post", post)
    monkeypatch.setattr(geocoding.requests, "get", get)

    geocoding.reverse_geocode(LAT, LNG)

    assert seen and set(seen) == {"TestSchool/9"}


def test_the_search_radius_follows_the_gps_accuracy():
    assert geocoding._radius(5) == geocoding.MIN_RADIUS_M
    assert geocoding._radius(80) == 80
    assert geocoding._radius(5000) == geocoding.MAX_RADIUS_M
    assert geocoding._radius("junk") == geocoding.MIN_RADIUS_M * 2


def test_the_endpoint_returns_the_place_to_a_visitor(monkeypatch):
    _fake(monkeypatch, [block("Science Block")])

    response = APIClient().get(URL, {"lat": str(LAT), "lng": str(LNG), "accuracy": "10"})

    assert response.status_code == 200
    assert response.json() == {"place": "Science Block, Kisaasi Road, Kisaasi"}


def test_the_endpoint_says_null_when_nothing_is_found(monkeypatch):
    _fake(monkeypatch, overpass_ok=False, nominatim={})

    response = APIClient().get(URL, {"lat": "0.1", "lng": "32.1"})

    assert response.status_code == 200
    assert response.json() == {"place": None}


def test_the_endpoint_refuses_bad_coordinates():
    client = APIClient()

    assert client.get(URL, {"lat": "x", "lng": "32"}).status_code == 400
    assert client.get(URL, {"lat": "0.3"}).status_code == 400
    assert client.get(URL, {"lat": "95", "lng": "32"}).status_code == 400
    assert client.get(URL, {"lat": "0.3", "lng": "200"}).status_code == 400
