"""Best fit for IPv4 CIDRs and individual addresses within one allocation scope.

Free intervals are transient views of the authoritative reservations. Keep pool
boundaries separate, and measure complete contiguous holes before CIDR alignment.
"""

import ipaddress


class IPv4Space:
    def __init__(self, pools, occupied=()):
        blocked = [
            (int(net.network_address), int(net.broadcast_address))
            for net in ipaddress.collapse_addresses(occupied)
        ]
        self._free = []
        for pool in pools:
            cursor, last = int(pool.network_address), int(pool.broadcast_address)
            for start, end in blocked:
                if end < cursor:
                    continue
                if start > last:
                    break
                if cursor < start:
                    self._free.append((cursor, start - 1))
                cursor = max(cursor, end + 1)
                if cursor > last:
                    break
            if cursor <= last:
                self._free.append((cursor, last))

    def take(self, prefix, *, required=None):
        """Take the smallest compatible hole; break equal sizes by low address.

        A required CIDR fixes the placement (e.g. an endpoint's literal IP).
        /32 uses the same algorithm to take exactly one address.
        """
        size = 1 << (32 - prefix)
        candidates = []
        for index, (start, end) in enumerate(self._free):
            address = (
                int(required.network_address)
                if required is not None
                else (start + size - 1) // size * size
            )
            if start <= address and address + size - 1 <= end:
                candidates.append((end - start + 1, address, index))
        if not candidates:
            return None
        _, address, index = min(candidates)
        start, end = self._free[index]
        remainder = []
        if start < address:
            remainder.append((start, address - 1))
        if address + size <= end:
            remainder.append((address + size, end))
        self._free[index : index + 1] = remainder
        return ipaddress.IPv4Network((address, prefix))
