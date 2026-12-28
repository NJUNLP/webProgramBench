"""Discover and create generate/infer recipes through the real SPA and backend."""

import json
from pathlib import Path
import shutil
import sys

from playwright.sync_api import expect
from wcs_dashboard.commands import human
from wcs_recipe.yaml_io import load_yaml

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[0]))
from support import start, browser, request, finish_server


def main():
    print('[测试] 自动发现 YAML/YML 实验、排除片段及错误格式；浏览器分别创建 Ground 与 Infer，保留业务字段。不启动实验容器或模型。', flush=True)
    work = SCENE / 'output/work'
    target = work / 'experiments/nested'
    target.mkdir(parents=True, exist_ok=True)
    for source in (SCENE / 'inputs').iterdir():
        if source.is_dir():
            shutil.copytree(source, target / source.name, dirs_exist_ok=True)
        else:
            shutil.copyfile(source, target / source.name)
    shutil.copyfile(SCENE / 'inputs/models.yaml', work / 'experiments/models.yaml')
    (work / '.env').write_text('WCS_RESOURCE_STATE_DIR=state\nWCS_RESOURCE_IPV4_POOLS=10.248.240.0/24\n'
        'WCS_RESOURCE_HOST_PORT_RANGES=62500-62515\nWCS_RESOURCE_DEFAULT_SUBNET_PREFIX=29\nTEST_ONLY_KEY=example-test-only-key\n')
    work, url = start(SCENE)
    page, close = browser(SCENE)
    try:
        choices = request(url, 'catalog')['recipes']
        assert {item['recipe'] for item in choices} == {'nested/generate.yaml', 'nested/infer.yml', 'nested/definitions/generate_prior.yaml'}
        assert not (work / 'experiments/catalog.yaml').exists()
        page.goto(url + '/experiments/new')
        expect(page.locator('.website-choices .choice-card')).to_have_count(1)
        page.locator('.website-choices .choice-card').click()
        expect(page.locator('.current-definitions .definition-card')).to_have_count(2)
        expect(page.locator('.definition-history-toggle')).to_have_attribute('aria-expanded', 'false')
        expect(page.locator('#previous-definitions')).to_have_count(0)
        page.locator('.definition-history-toggle').click()
        expect(page.locator('#previous-definitions .definition-card')).to_have_count(1)
        page.locator('#previous-definitions .definition-card').click()
        expect(page.locator('.definition-card.selected')).to_contain_text('prior-run')
        page.get_by_role('button', name='下一步', exact=True).click()
        page.get_by_role('button', name='上一步', exact=True).click()
        expect(page.locator('#previous-definitions .definition-card.selected')).to_contain_text('prior-run')
        page.screenshot(path=str(SCENE / 'output/discovery.png'), full_page=True)
        # A new valid definition appears after refresh, without registry edits.
        (target / 'added.yml').write_text('projects: {main: [service.compose.yaml]}\nmetadata: {title: 临时实验, purpose: judge}\n')
        page.reload()
        expect(page.get_by_role('heading', name='临时实验', exact=True)).to_be_visible()
        (target / 'added.yml').unlink()
        page.reload()
        expect(page.locator('.website-choices .choice-card')).to_have_count(1)
        for purpose in ('generate', 'infer'):
            if purpose == 'infer':
                page.set_viewport_size({'width': 390, 'height': 844})
                page.goto(url + '/experiments/new')
            page.get_by_role('textbox', name='搜索网站', exact=True).fill('示例网站')
            page.locator('.website-choices .choice-card').click()
            cards = page.locator('.current-definitions .definition-card')
            expect(cards.first).to_be_visible()
            # Let ResizeObserver publish the capacity before locating a paged item.
            page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
            choice = page.locator('.current-definitions .definition-card').filter(has=page.get_by_role('heading',
                name='Testsuite 生成' if purpose == 'generate' else '模型推理', exact=True))
            while not choice.count():
                previous = cards.first.get_attribute('title')
                next_page = page.locator('.current-definitions').get_by_role('button', name='下一页', exact=True)
                expect(next_page).to_be_enabled()
                next_page.click()
                expect(cards.first).not_to_have_attribute('title', previous)
            choice.click()
            page.get_by_role('button', name='下一步', exact=True).click()
            expect(page.get_by_label('用途', exact=True)).to_have_text('Testsuite 生成' if purpose == 'generate' else '模型推理')
            page.get_by_label('备注（可选）').fill('discovery')
            page.get_by_role('button', name='下一步', exact=True).click()
            page.get_by_role('button', name='下一步', exact=True).click()
            expect(page.locator('.review-identity')).to_contain_text('Testsuite 生成' if purpose == 'generate' else '模型推理')
            page.get_by_role('checkbox', name='同时启动实验环境').uncheck()
            page.wait_for_function('''() => document.documentElement.scrollHeight <= innerHeight + 1
                && document.documentElement.scrollWidth <= innerWidth + 1''')
            page.screenshot(path=str(SCENE / 'output' / (purpose + '-review.png')), full_page=True)
            page.get_by_role('button', name='创建实验', exact=True).click()
            page.wait_for_url('**/experiments/detail?*')
            operation = next(item for item in reversed(request(url, 'operations'))
                if item['reply'] and item['reply']['result']['command'] == 'experiment.create')
            reply = operation['reply']
            assert reply['exit_code'] == 0, reply
            result = reply['result']['data']
            assert [stage['label'] for stage in result['stages']] == ['creation.check', 'creation.assemble', 'creation.render']
            definition = load_yaml(Path(result['source']))
            assert definition['metadata']['purpose'] == purpose
            assert definition['metadata']['website'] == 'fixture'
            assert Path(result['source']).parent == target / 'definitions'
            assert Path(result['directory']).parent == work / 'workspace/fixture'
            if purpose == 'infer':
                assert definition['metadata']['harness'] == 'mini-swe-agent'
                assert definition['database_password'] == 'public-example-password'
                assert set(definition['projects']) == {'sandbox'}
                assert Path(result['directory']).name.startswith('infer_demo-model_mini-swe-agent_discovery_')
                assert not (Path(result['directory']) / 'ground.compose.yaml').exists()
            for index, stage in enumerate(result['stages']):
                package = 'wcs-resource-manager' if stage['label'] == 'creation.render' else 'wcs-recipe'
                print(human(package, stage['result']), flush=True)
                (SCENE / 'output' / f'{purpose}-stage-{index}.json').write_text(json.dumps(stage['result'], ensure_ascii=False, indent=2))
            (SCENE / 'output' / (purpose + '.json')).write_text(json.dumps(reply, ensure_ascii=False, indent=2))
            from urllib.request import urlopen
            with urlopen(url + operation['events_url']) as stream:
                events = [json.loads(line[5:]) for line in stream if line.startswith(b'data:')]
            assert events[-1]['data']['result'] == reply['result']
            (SCENE / 'output' / (purpose + '.events.jsonl')).write_text(''.join(json.dumps(event) + '\n' for event in events))
        print('[通过] 有效定义自动出现；Generate/Infer 用途与 Compose 组合正确；未执行 up。reset.py 释放本场景借贷。', flush=True)
    finally:
        batches = request(url, 'experiments')['result']['data']['batches']
        directories = [item['directory'] for item in batches]
        assert all(Path(path).is_relative_to(work / 'workspace') for path in directories)
        (work / 'rendered.json').write_text(json.dumps(directories))
        close()
        finish_server(SCENE)


if __name__ == '__main__':
    main()
