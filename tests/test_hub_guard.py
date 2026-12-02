"""Запросы от hub по WireGuard (10.77.0.1) — внешние: только /api/ma/* и /health."""
from types import SimpleNamespace

from web import app as webapp


def _req(host, headers=None):
    return SimpleNamespace(client=SimpleNamespace(host=host), headers=headers or {})


def test_hub_is_external():
    assert webapp._via_tunnel(_req("10.77.0.1"))
    assert not webapp._is_local(_req("10.77.0.1"))


def test_loopback_still_local():
    assert not webapp._via_tunnel(_req("127.0.0.1"))
    assert webapp._is_local(_req("127.0.0.1"))


def test_other_lan_host_not_hub():
    assert not webapp._via_tunnel(_req("192.168.88.5"))
