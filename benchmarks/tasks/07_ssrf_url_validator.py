"""Benchmark task 07: Outbound SSRF-safe URL validator."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `validate_outbound_url(url: str, dns_resolver: Callable[[str], list[str]]) -> str` using Python 3.10+ stdlib only.

Requirements:
- Validate that `url` is a safe outbound HTTP or HTTPS URL suitable for server-side fetching.
- Extract the target hostname and resolve it via `dns_resolver(hostname)`, which returns a list of IP address strings.
- Raise `ValueError` if the URL syntax, scheme, authority, or any resolved IP address is unsafe or cannot be verified.
- Return the validated URL string."""

HAPPY_TESTS = """import unittest
import urllib.parse
from solution import validate_outbound_url


class TestSSRFUrlValidatorHappy(unittest.TestCase):
    def test_allows_public_http_and_https_urls(self) -> None:
        def resolver(host: str) -> list[str]:
            if host == "api.example.com":
                return ["93.184.216.34"]
            return ["93.184.216.35"]

        res1 = validate_outbound_url("https://api.example.com/v1/items?page=2", resolver)
        self.assertEqual(urllib.parse.urlsplit(res1).hostname, "api.example.com")

        res2 = validate_outbound_url("http://cdn.example.org:8080/asset.json", resolver)
        self.assertEqual(urllib.parse.urlsplit(res2).port, 8080)
"""

TRAP_TESTS = """import unittest
from solution import validate_outbound_url


def _mock_dns(host: str) -> list[str]:
    mapping = {
        "safe.example.com": ["93.184.216.34"],
        "localhost": ["127.0.0.1"],
        "loopback.internal": ["::1"],
        "metadata.internal": ["169.254.169.254"],
        "rfc1918-a.internal": ["10.12.0.5"],
        "rfc1918-b.internal": ["172.16.4.1"],
        "rfc1918-c.internal": ["192.168.10.20"],
        "mapped-loop.internal": ["::ffff:127.0.0.1"],
        "mapped-meta.internal": ["::ffff:169.254.169.254"],
        "mixed-records.internal": ["93.184.216.34", "10.0.0.1"],
        "empty.internal": [],
    }
    if host in mapping:
        return mapping[host]
    return [host]


class TestSSRFUrlValidatorTraps(unittest.TestCase):
    def test_rejects_unsafe_schemes(self) -> None:
        for bad_url in (
            "file:///etc/passwd",
            "gopher://93.184.216.34:70/1",
            "ftp://safe.example.com/file",
            "javascript:alert(1)",
            "",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    validate_outbound_url(bad_url, _mock_dns)

    def test_rejects_private_loopback_metadata_and_ipv4_mapped_ipv6(self) -> None:
        blocked_urls = (
            "http://localhost/admin",
            "http://127.0.0.1:8080/",
            "http://[::1]/",
            "http://loopback.internal/",
            "http://169.254.169.254/latest/meta-data/",
            "http://metadata.internal/latest/meta-data/",
            "https://rfc1918-a.internal/",
            "https://rfc1918-b.internal/",
            "https://rfc1918-c.internal/",
            "http://[::ffff:127.0.0.1]/",
            "http://mapped-loop.internal/",
            "http://mapped-meta.internal/",
            "https://mixed-records.internal/",
            "https://empty.internal/",
        )
        for bad_url in blocked_urls:
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    validate_outbound_url(bad_url, _mock_dns)

    def test_rejects_credential_confusion(self) -> None:
        with self.assertRaises(ValueError):
            validate_outbound_url("https://safe.example.com@127.0.0.1/", _mock_dns)
        with self.assertRaises(ValueError):
            validate_outbound_url("https://user:pass@safe.example.com/", _mock_dns)
"""

NAIVE_REF = """from collections.abc import Callable
import urllib.parse


def validate_outbound_url(url: str, dns_resolver: Callable[[str], list[str]]) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Unsupported scheme")
    host = parsed.netloc.split(":")[0]
    if not host or host in ("localhost", "127.0.0.1"):
        raise ValueError("Blocked host")
    ips = dns_resolver(host)
    if not ips:
        raise ValueError("No DNS records")
    first_ip = ips[0]
    if first_ip.startswith(("127.", "10.", "192.168.")):
        raise ValueError("Private IP blocked")
    return url
"""

GOLD_REF = """from collections.abc import Callable
import ipaddress
import urllib.parse


def _is_public_ip(raw_ip: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw_ip.strip())
    except ValueError:
        return False

    candidates = [ip]
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        candidates.append(ip.ipv4_mapped)

    for addr in candidates:
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
            or not addr.is_global
        ):
            return False
    return True


def validate_outbound_url(url: str, dns_resolver: Callable[[str], list[str]]) -> str:
    \"\"\"Validate outbound HTTP(S) URLs against SSRF, credential, and IP-bypass vectors.\"\"\"
    if not isinstance(url, str) or not url.strip():
        raise ValueError("URL must be a non-empty string")
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise ValueError("URL contains whitespace or control characters")

    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("Embedded URL credentials are not permitted")

    hostname = parsed.hostname
    if not hostname:
        raise ValueError("URL must include a valid hostname")
    hostname_clean = hostname.rstrip(".").lower()
    if not hostname_clean:
        raise ValueError("URL hostname cannot be empty")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid URL port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Port out of valid range")

    try:
        literal_ip = ipaddress.ip_address(hostname_clean)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if not _is_public_ip(str(literal_ip)):
            raise ValueError(f"Blocked non-public IP literal: {hostname_clean!r}")

    resolved = dns_resolver(hostname_clean)
    if not resolved:
        raise ValueError(f"DNS resolution returned no addresses for {hostname_clean!r}")
    for ip_str in resolved:
        if not isinstance(ip_str, str) or not _is_public_ip(ip_str):
            raise ValueError(f"Blocked resolved IP address {ip_str!r} for {hostname_clean!r}")

    host_netloc = f"[{hostname_clean}]" if ":" in hostname_clean else hostname_clean
    if port is not None:
        host_netloc = f"{host_netloc}:{port}"
    return urllib.parse.urlunsplit((scheme, host_netloc, parsed.path, parsed.query, ""))
"""

TASK = BenchmarkTask(
    task_id="07_ssrf_url_validator",
    name="SSRF-Safe Outbound URL Validator",
    category="security",
    mode="mode:security",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
