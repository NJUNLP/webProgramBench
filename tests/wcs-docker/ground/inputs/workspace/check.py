"""Exercise real tools and protocols; never calls a paid model."""

import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

RESULTS = Path('/workspace/results')


def save(name, value):
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / name).write_text(json.dumps(value, ensure_ascii=False, indent=2))
    if name == 'serena-tools.json':
        print(f'Serena: discovered {len(value["tools"])} tools; full schemas saved to {RESULTS / name}', flush=True)
    else:
        print(json.dumps(value, ensure_ascii=False), flush=True)


def native(*args, cwd=None):
    result = subprocess.run(args, text=True, capture_output=True, cwd=cwd)
    if result.returncode:
        print(result.stdout, result.stderr, file=sys.stderr, flush=True)
        result.check_returncode()
    return result.stdout.strip()


def environment():
    import bs4, fastapi, lxml, networkx, psycopg2, sqlalchemy, uvicorn, yaml
    assert sys.version_info[:2] == (3, 12)
    assert os.getuid() == Path('/workspace').stat().st_uid
    assert importlib.util.find_spec('serena') is None
    assert not Path('/site/app.py').exists()
    for folder in ('home', 'results'):
        Path('/workspace', folder).mkdir(exist_ok=True)
    versions = {name: native(name, '--version') for name in (
        'python', 'python3', 'uv', 'node', 'npm', 'opencode',
        'google-chrome', 'chrome-devtools-mcp',
    )}
    versions['devtools_cli'] = native('chrome-devtools', 'status')
    versions['identity'] = native('id')
    assert versions['opencode'] == 'opencode v2.1.2'
    save('environment.json', versions)


async def serena():
    async with streamablehttp_client('http://serena:9121/mcp') as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            save('serena-tools.json', tools.model_dump(mode='json'))
            result = await session.call_tool('find_symbol', {
                'name_path_pattern': 'fixture_greeting',
                'relative_path': 'app.py',
                'include_body': True,
            })
            document = result.model_dump(mode='json')
            save('serena-symbol.json', document)
            assert not result.isError and 'fixture_greeting' in json.dumps(document)


def peers():
    from sqlalchemy import create_engine, text
    config = json.loads(Path('/workspace/endpoints.json').read_text())
    responses = {}
    # The same client consumes either configured peer, with the same ground image.
    for url in config['websites'] + [config['mail_api'], config['model_api']]:
        with urllib.request.urlopen(url) as response:
            responses[url] = json.load(response)
    assert [responses[url]['fixture'] for url in config['websites']] == ['first', 'replacement']
    assert responses[config['mail_api']]['protocol_fixture']
    assert responses[config['model_api']]['protocol_fixture']
    engine = create_engine(config['database_url'])
    try:
        with engine.connect() as connection:
            assert connection.execute(text('SELECT 6 * 7')).scalar_one() == 42
    finally:
        engine.dispose()
    save('peers.json', {'responses': responses, 'postgres_result': 42,
         'note': 'Mail/model routes are protocol fixtures; no real Mailu or LLM executed.'})


def opencode():
    print('OpenCode global MCP configuration: verify independent Testsuite workspaces, including outside /workspace.', flush=True)
    expected = {'serena', 'chrome-devtools'}
    config_home = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    global_config = config_home / 'opencode/opencode.json'
    assert (config_home / 'opencode/plugins/wcs-disable-worktree.js').is_file()
    assert not Path('/workspace/opencode.json').exists()
    results = {}
    for directory in (Path('/workspace/tasks/refine'), Path('/tmp/wcs-ground-independent')):
        directory.mkdir(parents=True, exist_ok=True)
        documents = [entry for entry in json.loads(native('opencode', 'debug', 'config', cwd=directory))
                     if entry['type'] == 'document']
        assert [entry['path'] for entry in documents] == [str(global_config)]
        assert expected.issubset(documents[0]['info']['mcp']['servers'])
        assert documents[0]['info']['update'] == 'disable'
        assert documents[0]['info']['websearch'] is False
        assert all({'action': action, 'resource': '*', 'effect': 'deny'} in documents[0]['info']['permissions']
                   for action in ('websearch', 'subagent', 'opencode_session_*'))
        while True:
            result = json.loads(native('opencode', 'api', 'mcp.list', '--param',
                f'location[directory]={directory}', cwd=directory))
            states = {server['name']: server['status']['status'] for server in result['data']}
            assert not any(states.get(name) in ('failed', 'needs_auth') for name in expected), result
            if all(states.get(name) == 'connected' for name in expected):
                break
            time.sleep(0.1)
        print(native('opencode', 'mcp', 'list', cwd=directory), flush=True)
        results[str(directory)] = {'config': str(global_config), 'mcp': states}
    save('opencode-mcp.json', results)


def browser_json(port, route):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f'http://127.0.0.1:{port}/json/{route}') as response:
        return json.load(response)


async def browser_command(port, method):
    from websockets.asyncio.client import connect
    version = browser_json(port, 'version')
    async with connect(version['webSocketDebuggerUrl']) as socket:
        await socket.send(json.dumps({'id': 1, 'method': method}))
        reply = json.loads(await socket.recv())
        assert 'error' not in reply, reply
        return reply.get('result', {})


async def browser():
    print('Browser isolation: manual Chrome :9222; MCP-owned Chrome :9223; independent profiles in container /tmp.', flush=True)
    with tempfile.TemporaryDirectory(dir='/tmp') as profile:
        log = (RESULTS / 'chrome.log').open('w')
        chrome = subprocess.Popen([
            'google-chrome', '--headless=new', '--no-sandbox',
            '--disable-dev-shm-usage', '--disable-background-networking',
            '--no-first-run', '--no-default-browser-check',
            '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=9222',
            f'--user-data-dir={profile}', 'about:blank',
        ], stdout=log, stderr=subprocess.STDOUT, env={**os.environ, 'TMPDIR': '/tmp'})
        manual_ready = False
        try:
            while True:
                if chrome.poll() is not None:
                    raise RuntimeError((RESULTS / 'chrome.log').read_text())
                try:
                    manual_version = browser_json(9222, 'version')
                    manual_ready = True
                    break
                except urllib.error.URLError:
                    await asyncio.sleep(0.1)
            manual_pages = sorted((page['id'], page['url']) for page in browser_json(9222, 'list') if page['type'] == 'page')
            config_home = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
            mcp_config = json.loads((config_home / 'opencode/opencode.json').read_text())['mcp']['servers']['chrome-devtools']
            command = mcp_config['command']
            params = StdioServerParameters(
                command=command[0], args=command[1:] + ['--experimentalStructuredContent'],
                # An inherited workspace TMPDIR must not persist browser profiles.
                env={**os.environ, 'TMPDIR': '/workspace', **mcp_config.get('environment', {}),
                     'CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS': '1'},
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    names = [tool.name for tool in tools.tools]
                    assert not any(name.startswith('performance_') or name == 'emulate' for name in names)
                    opened = await session.call_tool('new_page', {'url': 'http://site:8000/'})
                    save('browser-page.json', opened.model_dump(mode='json'))
                    assert not opened.isError
                    pages = await session.call_tool('list_pages', {})
                    save('browser-pages.json', pages.model_dump(mode='json'))
                    # The pinned tool's structured result is the authoritative page list.
                    page_list = pages.structuredContent['pages']
                    page_id = next(p['id'] for p in page_list if p['url'].startswith('http://site:8000'))
                    shot = await session.call_tool('take_screenshot', {
                        'pageId': page_id, 'filePath': '/workspace/results/browser.png',
                    })
                    assert not shot.isError
                    network = await session.call_tool('list_network_requests', {'pageId': page_id})
                    save('network-mcp.json', network.model_dump(mode='json'))
                    assert '/api/data' in json.dumps(network.model_dump(mode='json'))
                    mcp_version = browser_json(9223, 'version')
                    assert manual_version['webSocketDebuggerUrl'] != mcp_version['webSocketDebuggerUrl']
                    arguments = (await browser_command(9223, 'Browser.getBrowserCommandLine'))['arguments']
                    assert '--disable-dev-shm-usage' in arguments
                    assert '--remote-debugging-port=9223' in arguments
                    assert f'--user-data-dir={profile}' not in arguments
                    mcp_profile = next(arg.split('=', 1)[1] for arg in arguments if arg.startswith('--user-data-dir='))
                    assert Path(mcp_profile).is_relative_to('/tmp')
                    assert not Path('/workspace/tmp').exists()
                    assert not list(Path('/workspace').glob('puppeteer_dev_chrome_profile-*'))
                    assert sorted((page['id'], page['url']) for page in browser_json(9222, 'list') if page['type'] == 'page') == manual_pages
                    save('browser-isolation.json', {
                        'manual_port': 9222, 'mcp_port': 9223,
                        'manual_profile': profile, 'mcp_profile': mcp_profile,
                        'profiles_in_container_tmp': True, 'mcp_arguments': arguments,
                        'manual_pages_unchanged': True, 'mcp_tools': names,
                    })
                    native('chrome-devtools', 'start', '--browserUrl', 'http://127.0.0.1:9223')
                    try:
                        pages_json = json.loads(native('chrome-devtools', 'list_pages', '--output-format=json'))
                        save('pages-cli.json', pages_json)
                        cli_page_id = next(p['id'] for p in pages_json['pages'] if p['url'].startswith('http://site:8000'))
                        native('chrome-devtools', 'navigate_page', str(cli_page_id), '--url', 'http://site:8000/')
                        requests = native('chrome-devtools', 'list_network_requests', str(cli_page_id), '--output-format=json')
                        save('network-cli.json', json.loads(requests))
                        assert '/api/data' in requests
                    finally:
                        native('chrome-devtools', 'stop')
            assert (RESULTS / 'browser.png').read_bytes().startswith(b'\x89PNG')
        finally:
            try:
                if chrome.poll() is None and manual_ready:
                    await browser_command(9222, 'Browser.close')
            finally:
                if chrome.poll() is None and not manual_ready:
                    chrome.terminate()
                chrome.wait()
                log.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('check', choices=['environment', 'serena', 'browser', 'peers', 'opencode'])
    args = parser.parse_args()
    if args.check == 'environment':
        environment()
    elif args.check == 'peers':
        peers()
    elif args.check == 'opencode':
        opencode()
    else:
        asyncio.run(serena() if args.check == 'serena' else browser())
