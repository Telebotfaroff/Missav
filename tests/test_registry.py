import pytest

from missav.core.errors import SiteNotFoundError
from missav.core.registry import SiteRegistry
from missav.sites.base import SiteAdapter


class DemoAdapter(SiteAdapter):
    site_id = "demo"
    base_url = "https://example.com"

    async def healthcheck(self) -> bool:
        return True


class DummyHttp:
    pass


def test_register_and_get_adapter():
    registry = SiteRegistry()
    adapter = DemoAdapter(DummyHttp())
    registry.register(adapter)

    assert registry.get("DEMO") is adapter
    assert registry.list_sites() == ("demo",)


def test_unknown_adapter_raises():
    registry = SiteRegistry()

    with pytest.raises(SiteNotFoundError):
        registry.get("unknown")


def test_duplicate_adapter_is_rejected():
    registry = SiteRegistry()
    registry.register(DemoAdapter(DummyHttp()))

    with pytest.raises(ValueError, match="already registered"):
        registry.register(DemoAdapter(DummyHttp()))
