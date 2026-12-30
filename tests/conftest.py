import pytest


@pytest.fixture(autouse=True)
def no_mdns(monkeypatch):
    """No test browses the real network for speakers. Tests that need mDNS results patch it again."""
    monkeypatch.setattr("app.sonos.mdns_addresses", lambda: [])
