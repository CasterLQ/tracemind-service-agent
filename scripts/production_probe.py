"""Measure bounded read-only HTTPS requests; never invoke an LLM or an upload."""

import argparse
import ipaddress
import json
import math
import os
import ssl
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    """Keep Bearer credentials on the explicitly selected origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Return the redirect response as a failed sample without following it."""
        return None


def bounded_integer(minimum, maximum):
    """Build an argparse validator for a fixed request/resource budget."""
    def parse(value):
        number = int(value)
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError(f"must be between {minimum} and {maximum}")
        return number
    return parse


def percentile(values, fraction):
    """Return a nearest-rank percentile, without suggesting a statistical SLO."""
    return round(sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)] * 1000, 3)


def measure(base, path, expected, token, context, requests, concurrency, timeout):
    """Discard response content and report only aggregate timing and status."""
    def sample(_):
        headers = {"Accept": "application/json", "User-Agent": "TraceMind-readonly-probe/1"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        started = perf_counter()
        try:
            # A fresh opener per request avoids sharing mutable handler state.
            opener = build_opener(NoRedirect(), HTTPSHandler(context=context))
            with opener.open(Request(base + path, headers=headers, method="GET"), timeout=timeout) as response:
                status = str(response.status)
                # Read a bounded prefix to complete timing without retaining user data.
                response.read(65536)
        except HTTPError as error:
            status = str(error.code)
            error.close()
        except (URLError, TimeoutError, OSError):
            status = "transport_error"
        return status, perf_counter() - started

    started = perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        samples = list(executor.map(sample, range(requests)))
    wall = perf_counter() - started
    timings = [elapsed for _, elapsed in samples]
    failed = sum(status != str(expected) for status, _ in samples)
    return {
        "path": path, "expected_status": expected, "requests": requests,
        "concurrency": concurrency, "status_counts": dict(Counter(status for status, _ in samples)),
        "failed": failed, "failure_rate": round(failed / requests, 6),
        "p50_ms": percentile(timings, .50), "p95_ms": percentile(timings, .95),
        "max_ms": round(max(timings) * 1000, 3), "wall_seconds": round(wall, 3),
        "observed_get_requests_per_second": round(requests / wall, 3),
    }


def main(argv=None):
    """Require TLS verification and make insecure loopback an explicit test flag."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", help="HTTPS origin only, e.g. https://192.168.88.128")
    parser.add_argument("--requests", type=bounded_integer(1, 1000), default=10,
                        help="samples per endpoint, 1..1000 (total is twice this)")
    parser.add_argument("--concurrency", type=bounded_integer(1, 16), default=2)
    parser.add_argument("--timeout", type=bounded_integer(1, 30), default=5,
                        help="per socket operation timeout in seconds, 1..30")
    parser.add_argument("--ca-file", help="trusted PEM CA file; system trust is also loaded")
    parser.add_argument("--use-token-env", action="store_true",
                        help="read an existing session from TRACEMIND_PROBE_TOKEN; never print it")
    parser.add_argument("--allow-loopback-http", action="store_true",
                        help="local fixture tests only; never allows remote HTTP")
    args = parser.parse_args(argv)
    try:
        origin = urlsplit(args.base_url)
        valid_port = origin.port is None or 1 <= origin.port <= 65535
    except ValueError:
        parser.error("invalid origin")
    if (not origin.hostname or not valid_port or origin.username or origin.password
            or origin.query or origin.fragment or origin.path not in {"", "/"}):
        parser.error("use an origin without credentials, path, query or fragment")
    try:
        loopback = ipaddress.ip_address(origin.hostname).is_loopback
    except ValueError:
        loopback = False
    if origin.scheme != "https" and not (
        origin.scheme == "http" and loopback and args.allow_loopback_http
    ):
        parser.error("verified HTTPS required; only explicit loopback IPs may use test HTTP")
    token = os.environ.get("TRACEMIND_PROBE_TOKEN", "") if args.use_token_env else ""
    if args.use_token_env and (not token or len(token) > 512 or any(char.isspace() for char in token)):
        parser.error("TRACEMIND_PROBE_TOKEN is missing or invalid; value hidden")
    try:
        context = ssl.create_default_context(cafile=args.ca_file)
    except (OSError, ssl.SSLError):
        parser.error("unable to load trusted CA file; details hidden")
    common = (context, args.requests, min(args.concurrency, args.requests), args.timeout)
    report = {
        "scope": "read_only_get_probe_not_rag_capacity_or_answer_quality",
        "paid_model_calls": 0,
        "tls_verification": origin.scheme == "https",
        "health": measure(args.base_url.rstrip("/"), "/health", 200, "", *common),
        "authenticated_get": measure(args.base_url.rstrip("/"), "/api/documents",
                                     200 if token else 401, token, *common),
    }
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return int(any(report[name]["failed"] for name in ("health", "authenticated_get")))


if __name__ == "__main__":
    raise SystemExit(main())
