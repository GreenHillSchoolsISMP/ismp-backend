from ismp.management.commands.seed_service_catalogue import (
    CATALOGUE,
    SERVICE_DETAILS,
)
from ismp.service_title_defaults import SERVICE_TITLE_DEFAULTS


def _service_names():
    return [
        name
        for (_approver, _target, _reqs, services) in CATALOGUE.values()
        for name in services
    ]


def test_service_names_are_unique():
    names = _service_names()
    assert len(names) == len(set(names))


def test_every_service_has_six_unique_titles():
    for name in _service_names():
        titles = SERVICE_TITLE_DEFAULTS.get(name)
        assert titles is not None, f"No titles for service: {name}"
        assert len(titles) == 6, f"{name}: {len(titles)} titles"
        assert len(set(titles)) == 6, f"{name}: duplicate titles"


def test_no_title_defaults_for_unknown_services():
    assert set(SERVICE_TITLE_DEFAULTS) <= set(_service_names())


def test_service_details_refer_to_known_services():
    assert set(SERVICE_DETAILS) <= set(_service_names())