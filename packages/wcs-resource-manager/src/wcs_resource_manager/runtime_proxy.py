"""Project workspace proxy settings into concrete Compose service environments."""

import hashlib
import json
from dataclasses import dataclass


def _entries(value):
    return {entry.strip() for entry in value.split(",") if entry.strip()}


def internal_hosts(models):
    """The normalized Compose endpoints that must stay inside the experiment."""
    hosts = {"localhost", "127.0.0.1", "::1", ".test"}
    for model in models.values():
        for name, service in model["services"].items():
            hosts.add(name)
            for field in ("hostname", "container_name"):
                if service.get(field):
                    hosts.add(service[field])
            for network in (service.get("networks") or {}).values():
                network = network or {}
                hosts.update(network.get("aliases") or [])
                for field in ("ipv4_address", "ipv6_address"):
                    if network.get(field):
                        hosts.add(network[field])
    return hosts


@dataclass(frozen=True)
class RuntimeProxy:
    url: str
    bypass: tuple[str, ...]

    @classmethod
    def from_settings(cls, settings):
        return cls(
            (settings.values.get("WCS_PROXY_URL") or "").strip(),
            tuple(sorted(_entries(settings.values.get("WCS_NO_PROXY") or ""))),
        )

    def input_fingerprint(self, assembled_fingerprint):
        if not self.url:
            return assembled_fingerprint
        content = json.dumps(
            [assembled_fingerprint, self.url, self.bypass], ensure_ascii=False
        ).encode()
        return hashlib.sha256(content).hexdigest()

    def inject(self, models):
        if not self.url:
            return
        # Work with Docker's normalized model after allocation and ref resolution.
        hosts = internal_hosts(models)
        # New strings enter a Compose document, where $$ preserves a literal $.
        default = self.url.replace("$", "$$")
        hosts.update(entry.replace("$", "$$") for entry in self.bypass)
        for model in models.values():
            for service in model["services"].values():
                environment = service.setdefault("environment", {})
                for upper in ("HTTP_PROXY", "HTTPS_PROXY"):
                    lower = upper.lower()
                    value = environment.get(upper, environment.get(lower, default))
                    environment[upper] = environment[lower] = value
                bypass = hosts | _entries(environment.get("NO_PROXY", ""))
                bypass.update(_entries(environment.get("no_proxy", "")))
                environment["NO_PROXY"] = environment["no_proxy"] = ",".join(
                    sorted(bypass)
                )
