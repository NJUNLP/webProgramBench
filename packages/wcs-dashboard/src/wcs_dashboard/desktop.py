"""Select the display client from native Compose and delegate launch to WCS exec."""

from pathlib import Path

from wcs_resource_manager.ledger import ResourceError
from wcs_resource_manager.workspace import Workspace

from .commands import prepare


def open_command(directory, display, settings):
    with Workspace(directory, settings, readonly=True) as workspace:
        with workspace.operation(shared=True):
            models = workspace.capture()
            group, service = display.split('/', 1)
            group = next((p['group'] for p in workspace.projects if p['name'] == group), group)
            workspace.locate(group + '/' + service, running=True)
            config = models[group]['services'][service]
            hosts = {service}
            for network in (config.get('networks') or {}).values():
                hosts.update((network or {}).get('aliases') or [])
                if (network or {}).get('ipv4_address'):
                    hosts.add(network['ipv4_address'])
            for project in workspace.projects:
                for name, client in models[project['group']]['services'].items():
                    address = (client.get('environment') or {}).get('DISPLAY', '') or ''
                    if address.rsplit(':', 1)[0] not in hosts:
                        continue
                    selector = project['group'] + '/' + name
                    workspace.locate(selector, running=True)
                    script = Path(__file__).with_name('desktop_browser.py').read_text()
                    return prepare('wcs-exp', ['exec', str(workspace.directory), selector,
                        '--', 'python3', '-c', script], settings.cwd, settings=settings)
    raise ResourceError('desktop_browser_unavailable',
        f'No service with DISPLAY pointing to {display}; attach a browser environment to this display.')
