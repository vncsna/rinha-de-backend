from __future__ import annotations

import pytest

from app.core.identity import IdentityError, hash_api_key, normalize_ip
from app.core.models import MaskSpec

pytestmark = pytest.mark.unit


def test_hash_api_key_is_deterministic_and_prefixed():
    first = hash_api_key("sk_live_abc123")
    second = hash_api_key("sk_live_abc123")
    assert first == second
    assert first.startswith("apikey:")
    assert "sk_live_abc123" not in first
    assert len(first) == len("apikey:") + 43  # 32 bytes base64url, unpadded


def test_hash_api_key_changes_with_input():
    assert hash_api_key("key-one") != hash_api_key("key-two")


@pytest.mark.parametrize("bad", ["", "x" * 300, "bad\nkey", "bad\x00key"])
def test_hash_api_key_rejects_invalid_values(bad):
    with pytest.raises(IdentityError):
        hash_api_key(bad)


def test_normalize_ipv4_canonical():
    assert normalize_ip("203.0.113.7") == "ip:203.0.113.7"
    assert normalize_ip(" 203.0.113.7:8080 ") == "ip:203.0.113.7"


def test_normalize_ipv6_canonical_and_bracketed():
    assert normalize_ip("2001:0db8::0001") == "ip:2001:db8::1"
    assert normalize_ip("[2001:db8::1]:443") == "ip:2001:db8::1"


def test_normalize_ip_masking():
    mask = MaskSpec(v4=24, v6=64)
    assert normalize_ip("203.0.113.7", mask) == "ip:203.0.113.0/24"
    assert normalize_ip("203.0.113.0/24", None) == "ip:203.0.113.0/24"
    assert normalize_ip("203.0.113.7", mask) == "ip:203.0.113.0/24"
    assert normalize_ip("2001:db8:abcd:1234::1", mask) == "ip:2001:db8:abcd:1234::/64"
    # A policy mask re-masks an incoming CIDR
    assert normalize_ip("10.1.2.3/16", MaskSpec(v4=24)) == "ip:10.1.2.0/24"


def test_normalize_ip_host_prefix_is_plain_address():
    assert normalize_ip("10.0.0.1/32") == "ip:10.0.0.1"
    assert normalize_ip("2001:db8::1/128") == "ip:2001:db8::1"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "not-an-ip",
        "999.1.1.1",
        "203.0.113.7:notaport",
        "203.0.113.7/33",
        "2001:db8::1/129",
        "[2001:db8::1",
        "x" * 200,
    ],
)
def test_normalize_ip_rejects_invalid(bad):
    with pytest.raises(IdentityError):
        normalize_ip(bad)
