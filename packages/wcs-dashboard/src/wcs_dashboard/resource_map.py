"""Transient address-space projections of the ledger and observed resources.

Keep intervals compact: even a /8 pool must not expand into millions of objects.
Docker IPAM owns whole subnets, including networks without running endpoints.
"""

from collections import defaultdict
from datetime import datetime, timezone
import ipaddress
import socket

import psutil

from wcs_resource_manager.inventory import registered_workspaces
from wcs_resource_manager.observed import collect_docker_inventory
from wcs_resource_manager.settings import resource_settings

from . import catalog


def host_listeners():
    """Observe native listeners without bind probes or changes to host sockets."""
    return [{'kind': 'port', 'start': c.laddr.port, 'end': c.laddr.port,
             'protocol': 'tcp' if c.type == socket.SOCK_STREAM else 'udp',
             'host_ip': c.laddr.ip, 'label': c.laddr.ip, 'source': 'host', 'owners': []}
            for c in psutil.net_connections(kind='inet')
            if c.laddr and (c.type == socket.SOCK_DGRAM or c.status == psutil.CONN_LISTEN)]


def ip_span(cidr):
    network = ipaddress.ip_network(cidr, strict=False)
    if network.version == 4:
        return {'kind': 'ip', 'start': int(network.network_address), 'end': int(network.broadcast_address)}


def project(inventory, observed, listeners, policy):
    """Pure join. Owners are existing workspace identities, not extra IDs."""
    owners = defaultdict(set)
    for use in inventory['borrowings']:
        owners[use['resource_id']].add(use['workspace'])
    reservations = []
    for resource in inventory['resources']:
        attrs = resource['attributes']
        entry = None
        if resource['kind'] == 'subnet':
            entry = ip_span(resource['key'])
        elif resource['kind'] == 'ip_address':
            entry = ip_span(attrs['address'])
        elif resource['kind'] == 'host_port' and attrs.get('published') is not None:
            entry = {'kind': 'port', 'start': int(attrs['published']), 'end': int(attrs['published']),
                     'protocol': attrs['protocol'], 'host_ip': attrs.get('host_ip', '*')}
        if entry:
            reservations.append({**entry, 'owners': sorted(owners[resource['id']]),
                                 'label': attrs.get('network') or resource['key'], 'source': 'ledger'})
    occupied = list(listeners)
    if observed:
        for network in observed.networks:
            for subnet in network['subnets']:
                entry = ip_span(subnet['subnet'])
                if entry:
                    occupied.append({**entry, 'label': network['name'], 'source': 'docker',
                                     'owners': [network['workspace']] if network.get('workspace') else []})
        for container in observed.containers:
            if container['active']:
                for port in container['ports']:
                    occupied.append({'kind': 'port', 'start': port['host_port'], 'end': port['host_port'],
                                     'protocol': port['protocol'], 'host_ip': port['host_ip'],
                                     'label': container['name'], 'source': 'docker',
                                     'owners': [container['workspace']] if container.get('workspace') else []})
    pools = [{'key': cidr, **ip_span(cidr)} for cidr in policy.get('pools', [])]
    pools += [{'key': f'{start}–{end}', 'kind': 'port', 'start': start, 'end': end}
              for start, end in policy.get('ports', [])]
    return {'pools': pools, 'reservations': reservations, 'occupied': occupied}


def snapshot(settings):
    errors, sources = [], {}
    def observe(source, call, default):
        try:
            result = call()
            sources[source] = True
            return result
        except Exception as exc:
            sources[source] = False
            errors.append({'source': source, 'message': str(exc)})
            return default
    ledger = observe('ledger', lambda: registered_workspaces(settings),
                     {'configured': False, 'batches': [], 'resources': [], 'borrowings': [], 'policy': None})
    policy = ledger.get('policy')
    if policy is None:
        policy = observe('policy', lambda: resource_settings(settings).policy, {})
    observed = observe('docker', collect_docker_inventory, None)
    if observed and any(w['code'] in {'network_disappeared', 'container_disappeared'} for w in observed.warnings):
        sources['docker'] = False
    listeners = observe('host', host_listeners, [])
    def experiment_summary(directory):
        info = catalog.presentation(settings.cwd, directory)
        return {'directory': directory, **{key: info.get(key)
                for key in ('title', 'title_key', 'purpose', 'note')}}
    experiments = [experiment_summary(item['directory'])
                   for item in ledger['batches'] if item['reservation_state'] != 'released']
    # Include actual-only owners when a rendered instance outlives its reservation.
    known = {item['directory'] for item in experiments}
    if observed:
        for item in (*observed.networks, *observed.containers):
            directory = item.get('workspace')
            if directory and directory not in known:
                known.add(directory)
                experiments.append(experiment_summary(directory))
    return {**project(ledger, observed, listeners, policy), 'experiments': experiments,
            'sources': sources, 'errors': errors,
            'warnings': list(observed.warnings) if observed else [],
            'observed_at': datetime.now(timezone.utc).isoformat()}
