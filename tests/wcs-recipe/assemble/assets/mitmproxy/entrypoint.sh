#!/bin/sh
set -eu
# V2's entrypoint expects a dotted /24 prefix and subnet ID. Derive both from
# the single assigned CIDR rather than repeating them in the experiment YAML.
SUBNET_PREFIX=$(python3 -c 'import ipaddress,os; n=ipaddress.ip_network(os.environ["EXPERIMENT_SUBNET"]); assert n.version == 4 and n.prefixlen == 24; print(".".join(str(n.network_address).split(".")[:2]))')
SUBNET_ID=$(python3 -c 'import ipaddress,os; print(str(ipaddress.ip_network(os.environ["EXPERIMENT_SUBNET"]).network_address).split(".")[2])')
export SUBNET_PREFIX SUBNET_ID
exec /usr/local/bin/entrypoint.sh "$@"
