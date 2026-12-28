"""Exercise weighted admission against a real, isolated Prefect server."""

import asyncio
from importlib import import_module
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from prefect.settings import PREFECT_API_URL
from prefect.testing.utilities import prefect_test_harness
from wcs_cli import Settings

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

judge = import_module('workflows.tasks.multi-judge')


def test_capacity_reserves_all_groups_until_target_finishes(tmp_path, monkeypatch):
    async def scenario(settings):
        targets = [(asyncio.Event(), [asyncio.Event() for _ in range(10)]) for _ in range(6)]

        async def evaluate_groups(directory, plan, options):
            entered, groups = targets[options['target']]
            entered.set()
            await asyncio.gather(*(group.wait() for group in groups))

        async def capacity(**kwargs):
            return await asyncio.to_thread(judge.capacity.capacity, tmp_path, settings, **kwargs)

        def start(tasks, index):
            plan = {'groups': targets[index][1], 'run_id': str(uuid4())}
            return tasks.create_task(judge.evaluate_target(tmp_path, plan, {'target': index}))

        monkeypatch.setattr(judge, 'evaluate_groups', evaluate_groups)
        monkeypatch.setattr(judge, 'current_settings', lambda: settings)
        assert await capacity() == {'limit': 60, 'reserved': 0}
        await capacity(limit=49)
        async with asyncio.timeout(90), asyncio.TaskGroup() as tasks:
            running = [start(tasks, index) for index in range(4)]
            await asyncio.gather(*(entered.wait() for entered, _ in targets[:4]))
            assert await capacity() == {'limit': 49, 'reserved': 40}

            running.append(start(tasks, 4))
            fifth, _ = targets[4]
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(fifth.wait(), timeout=0.5)
            for finished in targets[0][1][:-1]:
                finished.set()
            assert await capacity() == {'limit': 49, 'reserved': 40}
            assert not fifth.is_set()

            targets[0][1][-1].set()
            await running[0]
            await fifth.wait()
            assert await capacity() == {'limit': 49, 'reserved': 40}

            assert await capacity(limit=9) == {'limit': 9, 'reserved': 40}
            start(tasks, 5)
            for _, groups in targets[1:5]:
                for finished in groups:
                    finished.set()
            await asyncio.gather(*running[1:])
            assert await capacity() == {'limit': 9, 'reserved': 0}
            sixth, groups = targets[5]
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(sixth.wait(), timeout=0.5)
            await capacity(limit=10)
            await sixth.wait()
            for finished in groups:
                finished.set()
        assert await capacity() == {'limit': 10, 'reserved': 0}

    with prefect_test_harness():
        settings = Settings(tmp_path, {'PREFECT_API_URL': PREFECT_API_URL.value()})
        asyncio.run(scenario(settings))
