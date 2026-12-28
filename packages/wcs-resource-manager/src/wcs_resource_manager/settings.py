"""Allocator settings, validated only by commands that consume them."""

import hashlib
import ipaddress
import json
from dataclasses import dataclass
from pathlib import Path

from wcs_cli import Settings, SettingsError


@dataclass(frozen=True)
class ResourceSettings:
    state_dir: Path
    pools: tuple[ipaddress.IPv4Network, ...]
    port_ranges: tuple[tuple[int, int], ...]
    default_prefix: int

    @property
    def policy(self):
        return {
            "pools": [str(p) for p in self.pools],
            "ports": self.port_ranges,
            "default_prefix": self.default_prefix,
        }

    @property
    def fingerprint(self):
        return hashlib.sha256(
            json.dumps(self.policy, sort_keys=True).encode()
        ).hexdigest()

    def contains_subnet(self, subnet):
        return any(subnet.subnet_of(pool) for pool in self.pools)

    def contains_port(self, port):
        return any(start <= port <= end for start, end in self.port_ranges)


def resource_settings(settings: Settings) -> ResourceSettings:
    state_dir = settings.path("WCS_RESOURCE_STATE_DIR")
    try:
        pools = tuple(
            sorted(
                (
                    ipaddress.IPv4Network(p.strip(), strict=True)
                    for p in settings.require("WCS_RESOURCE_IPV4_POOLS").split(",")
                ),
                key=lambda p: (int(p.network_address), p.prefixlen),
            )
        )
        if any(a.overlaps(b) for i, a in enumerate(pools) for b in pools[i + 1 :]):
            raise ValueError()
    except ValueError as exc:
        raise SettingsError(
            "WCS_RESOURCE_IPV4_POOLS: expected nonoverlapping canonical IPv4 CIDRs"
        ) from exc
    try:
        ranges = []
        for item in settings.require("WCS_RESOURCE_HOST_PORT_RANGES").split(","):
            fields = item.strip().split("-")
            if len(fields) not in (1, 2):
                raise ValueError()
            start, end = int(fields[0]), int(fields[-1])
            if not 1 <= start <= end <= 65535:
                raise ValueError()
            ranges.append((start, end))
        merged = []
        for start, end in sorted(ranges):
            if merged and start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
    except ValueError as exc:
        raise SettingsError(
            "WCS_RESOURCE_HOST_PORT_RANGES: expected ports or closed ranges within 1..65535"
        ) from exc
    try:
        prefix = int(settings.require("WCS_RESOURCE_DEFAULT_SUBNET_PREFIX"))
        if not 1 <= prefix <= 30 or not any(pool.prefixlen <= prefix for pool in pools):
            raise ValueError()
    except ValueError as exc:
        raise SettingsError(
            "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX: expected /1../30 compatible with a configured pool"
        ) from exc
    return ResourceSettings(state_dir, pools, tuple(merged), prefix)
