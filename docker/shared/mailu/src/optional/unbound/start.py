#!/usr/bin/env python3
"""Forward Mailu's private-network DNS to the experiment CoreDNS."""
import os
from socrate import conf, system


def main():
    conf.jinja('/unbound.conf', system.set_env(), '/etc/unbound/unbound.conf')
    os.execv('/usr/sbin/unbound', ['unbound', '-c', '/etc/unbound/unbound.conf'])


if __name__ == '__main__':
    main()
