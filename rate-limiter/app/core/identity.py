from __future__ import annotations

import base64
import hashlib
import ipaddress

from .models import MaskSpec

API_KEY_MAX_BYTES = 256
IP_MAX_INPUT_CHARS = 128
HASH_PREFIX = "rl:v1:"


class IdentityError(ValueError):
    """Raised when a raw identity value is missing, malformed, or too large."""


def hash_api_key(raw_key: str) -> str:
    """Return the normalized identity for an API key.

    The raw key never leaves this function: it is hashed with SHA-256 and
    domain-separated with a fixed prefix, then base64url encoded.
    """

    if not isinstance(raw_key, str) or not raw_key:
        raise IdentityError("API key must be a non-empty string")
    encoded = raw_key.encode("utf-8")
    if len(encoded) > API_KEY_MAX_BYTES:
        raise IdentityError("API key is too long")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_key):
        raise IdentityError("API key contains control characters")
    digest = hashlib.sha256((HASH_PREFIX + raw_key).encode("utf-8")).digest()
    token = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return "apikey:" + token


def _canonical_ip(
    value: str,
) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int | None]:
    """Parse an address that may carry brackets, a port, or a CIDR suffix."""

    if not isinstance(value, str):
        raise IdentityError("IP address must be a string")
    text = value.strip()
    if not text or len(text) > IP_MAX_INPUT_CHARS:
        raise IdentityError("IP address is empty or too long")

    address_part = text
    given_prefix: int | None = None
    if "/" in text:
        address_part, _, prefix_text = text.partition("/")
        if not prefix_text.isdigit():
            raise IdentityError("invalid IP prefix")
        given_prefix = int(prefix_text)

    # [2001:db8::1]:443 or [2001:db8::1]
    if address_part.startswith("["):
        closing = address_part.find("]")
        if closing == -1:
            raise IdentityError("invalid bracketed IPv6 address")
        host = address_part[1:closing]
        rest = address_part[closing + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            raise IdentityError("invalid port after bracketed IPv6 address")
        address_part = host
    elif address_part.count(":") == 1 and "." in address_part:
        # 203.0.113.7:8080
        host, _, port = address_part.partition(":")
        if not port.isdigit():
            raise IdentityError("invalid IPv4 port")
        address_part = host

    try:
        address = ipaddress.ip_address(address_part)
    except ValueError as exc:
        raise IdentityError(f"invalid IP address: {value!r}") from exc

    max_bits = address.max_prefixlen
    if given_prefix is not None and not (0 <= given_prefix <= max_bits):
        raise IdentityError("IP prefix out of range")
    return address, given_prefix


def normalize_ip(value: str, mask: MaskSpec | None = None) -> str:
    """Normalize an IP/CIDR to a canonical identity string with an ``ip:`` prefix.

    A CIDR already present in the value is preserved unless the policy defines
    a mask for that address family, in which case the policy mask wins (this is
    harmless when Envoy already masked the address).
    """

    address, given_prefix = _canonical_ip(value)
    max_bits = address.max_prefixlen
    chosen_prefix = given_prefix
    if mask is not None:
        policy_mask = mask.v4 if address.version == 4 else mask.v6
        if policy_mask is not None:
            chosen_prefix = policy_mask

    if chosen_prefix is None:
        return "ip:" + str(address)

    if chosen_prefix < 0 or chosen_prefix > max_bits:
        raise IdentityError("IP prefix out of range")

    if chosen_prefix == max_bits:
        return "ip:" + str(address)
    network = ipaddress.ip_network((address, chosen_prefix), strict=False)
    return "ip:" + str(network)
