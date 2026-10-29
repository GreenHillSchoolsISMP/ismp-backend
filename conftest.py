import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def clear_cache():
    """Start every test with empty rate-limit counters."""
    cache.clear()
    yield
    cache.clear()