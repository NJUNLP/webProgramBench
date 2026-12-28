"""Pure compatibility checks shared by the allocator and ledger writer."""

import ipaddress

from .conflicts import _host_overlaps, _path_overlaps


def overlap(left: dict, right: dict) -> bool:
    if left["kind"] != right["kind"] or left["scope"] != right["scope"]:
        return False
    kind = left["kind"]
    a, b = left["attributes"], right["attributes"]
    if kind == "subnet":
        return ipaddress.ip_network(left["key"]).overlaps(
            ipaddress.ip_network(right["key"])
        )
    if kind == "host_port":
        return (
            a["published"] == b["published"]
            and a["protocol"] == b["protocol"]
            and _host_overlaps(a.get("host_ip", "*"), b.get("host_ip", "*"))
        )
    if kind == "bind_path":
        return _path_overlaps(left["key"], right["key"])
    return left["key"] == right["key"]


def incompatible(left, left_uses, right, right_uses) -> bool:
    if not overlap(left, right):
        return False
    kind = left["kind"]
    if kind in ("image_tag", "tmpfs", "config", "secret"):
        return False
    if kind in ("network", "volume"):
        creators_a = {_owner(u) for u in left_uses if u["usage"] == "create"}
        creators_b = {_owner(u) for u in right_uses if u["usage"] == "create"}
        if len(creators_a | creators_b) > 1:
            return True
        if kind == "network":
            return False
    if kind in ("volume", "bind_path"):
        a = [u for u in left_uses if u.get("access")]
        b = [u for u in right_uses if u.get("access")]
        return any(
            _owner(x) != _owner(y) and "write" in (x["access"], y["access"])
            for x in a
            for y in b
        )
    if kind == "subnet":
        return left["attributes"].get("network") != right["attributes"].get("network")
    if kind == "ip_address":
        return any(
            (_owner(x), x["service"]) != (_owner(y), y["service"])
            for x in left_uses
            for y in right_uses
            if x["usage"] == y["usage"] == "allocate"
        )
    if kind in ("project", "container", "host_port"):
        usage = {"project": "declare", "container": "run", "host_port": "publish"}[kind]
        return any(
            (_owner(x), x["service"]) != (_owner(y), y["service"])
            for x in left_uses
            for y in right_uses
            if x["usage"] == y["usage"] == usage
        )
    return False


def _owner(use):
    return use.get("workspace"), use["project"]
