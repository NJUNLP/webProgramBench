"""Native orchestration boundary cases; never call an experiment or model API."""

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from prefect import flow, task
from workflows.pipelines import generate
from workflows.testsuite import generation, maintenance, refinement, verification
from AutoTestSuite.shared.lib_score import stop_reason


async def exercise_refine(output):
    print(
        "[测试] Refine 边界：初版及早期 100%、70% 最少三轮、低分最多四轮、已完成闭环再次提交跳过。",
        flush=True,
    )
    expected = [
        ([1.0], 0, "perfect"),
        ([0.4, 1.0], 1, "perfect"),
        ([0.7, 0.8, 0.8, 0.8], 3, "target_reached"),
        ([0.1, 0.2, 0.3, 0.69, 0.7], 4, "target_reached"),
        ([0.1, 0.2, 0.3, 0.4, 0.6], 4, "max_rounds"),
    ]
    summaries = []
    for index, (scores, rounds, reason) in enumerate(expected):
        directory = output / "loop-cases" / str(index)
        remote = "/workspace/AutoTestSuite"
        directory.mkdir(parents=True, exist_ok=True)
        snapshots, calls = {}, []

        def archive_state(*args):
            return directory, remote, snapshots

        @task(persist_result=False)
        def record(name, **parameters):
            calls.append({"name": name, **parameters})
            print("[阶段]", name, parameters, flush=True)
            return {"stage": name}

        @flow(name=generation.run.name, persist_result=False)
        async def cold(directory, **options):
            return record("cold-generation")

        @flow(name=maintenance.snapshot.name, persist_result=False)
        async def snapshot(
            directory_arg,
            name="original",
            iteration=0,
            run=None,
            stage=None,
            service="ground/ground",
            pipeline="AutoTestSuite",
        ):
            record("snapshot", name_value=name, iteration=iteration)
            snapshots[name] = {
                "snapshot": remote + "/DataGathering/output/archived/" + name,
                "name": name,
                "iteration": iteration,
                "stage": stage,
                "run": run,
                "created_at": str(len(calls)),
            }
            return snapshots[name]

        async def evaluated(iteration):
            record("verify", iteration=iteration)
            value = scores[iteration]
            score = {
                "score": value,
                "perfect": round(100 * value),
                "planned": 100,
                "complete": True,
            }
            name = "original-result" if iteration == 0 else f"refine{iteration}-result"
            run = remote + "/DataGathering/output/test_runs/results-" + str(iteration)
            score["run"] = run
            path = (
                directory
                / "DataGathering/output/archived"
                / name
                / "test_runs"
                / ("results-" + str(iteration))
            )
            path.mkdir(parents=True, exist_ok=True)
            (path / "statistics.json").write_text(json.dumps(score))
            result = await snapshot(str(directory), name, iteration, run, "result")
            return {
                "iteration": iteration,
                "run": run,
                "snapshot": result["snapshot"],
                "statistics": score,
            }

        @flow(name=verification.run.name, persist_result=False)
        async def verify(directory, iteration=0, **options):
            return await evaluated(iteration)

        @flow(name=refinement.round.name, persist_result=False)
        async def refine_round(
            directory,
            iteration=1,
            baseline=None,
            run=None,
            refinement=None,
            resources=None,
        ):
            record(
                "refine",
                iteration=iteration,
                model=refinement.model,
                workers=refinement.workers,
            )
            return {"iteration": iteration, "snapshot": f"refine{iteration}-data"}

        @flow(name=generate.publish.run.name,persist_result=False)
        async def publish(directory,golden_run,service,pipeline):
            assert golden_run.endswith('results-'+str(min(len(scores)-1,4)))
            return {'package':str(Path(directory)/'published/fixed'),'golden_run':golden_run}

        with (
            patch.object(generate.publish, "run", publish),
            patch.object(refinement, "archives", archive_state),
            patch.object(generation, "run", cold),
            patch.object(maintenance, "snapshot", snapshot),
            patch.object(verification, "run", verify),
            patch.object(refinement, "round", refine_round),
        ):
            options = generate.Refinement(
                refinement={"model": "test/refiner", "workers": 6}
            )
            state = await generate.run(
                str(directory), refine=options, return_state=True
            )
            assert state.is_completed(), state
            result = await state.result()
            assert result["completed_refine_rounds"] == rounds, result
            assert result["stop_reason"] == reason, result
            assert result["target_met"] == (scores[-1] >= 0.7)
            assert [
                call["iteration"] for call in calls if call["name"] == "refine"
            ] == list(range(1, rounds + 1))
            assert all(
                call["model"] == "test/refiner" and call["workers"] == 6
                for call in calls
                if call["name"] == "refine"
            )
            assert [(call["name"], call["iteration"]) for call in calls if call["name"] in {"refine", "verify"}] == [
                (phase, iteration) for iteration in range(rounds + 1)
                for phase in (["verify"] if iteration == 0 else ["refine", "verify"])
            ]
            # All verifications are direct children of the loop. Each refined
            # verification depends on its repair; the next repair on that result.
            from prefect.client.orchestration import get_client
            from wcs_exp.workflow import _tree
            def read_tree():
                with get_client(sync_client=True) as client:
                    root = client.read_flow_run(state.state_details.flow_run_id)
                    flows, tasks = _tree(client, root)
                    names = {identity: client.read_flow(identity).name for identity in {item.flow_id for item in flows.values()}}
                    return flows, tasks, names
            flows, task_runs, names = await asyncio.to_thread(read_tree)
            loop = next(item for item in flows.values() if names[item.flow_id] == refinement.run.name)
            wrappers = {item.id: item for item in task_runs}
            phases = sorted((item for item in flows.values() if item.id != loop.id and item.parent_task_run_id in wrappers
                             and wrappers[item.parent_task_run_id].flow_run_id == loop.id), key=lambda item:item.start_time)
            assert [names[item.flow_id] for item in phases] == [
                verification.run.name if phase == 'verify' else refinement.round.name
                for iteration in range(rounds + 1) for phase in (['verify'] if iteration == 0 else ['refine','verify'])
            ]
            for previous_phase,current_phase in zip(phases,phases[1:]):
                dependencies=wrappers[current_phase.parent_task_run_id].task_inputs['wait_for']
                assert {previous_phase.id,previous_phase.parent_task_run_id} & {item.id for item in dependencies}, dependencies
            before = len(calls)
            again = await generate.run(str(directory), refine=options)
            assert again["completed_refine_rounds"] == rounds
            assert len(calls) == before, "A completed loop reran business work"
        summaries.append(
            {
                "scores": scores,
                "rounds": rounds,
                "reason": reason,
                "resume_skipped": True,
            }
        )
    assert stop_reason(0.69999, 3) is None
    assert stop_reason(0.70, 3) == "target_reached"
    assert stop_reason(None, 4) is None
    print(
        "[通过] 五种停止路径及完成后的幂等恢复均通过；业务替身未调用 Docker 或 LLM。",
        flush=True,
    )
    return summaries


async def exercise_verification(output, iteration=0):
    print(
        "[测试] 原站验证：先保存取消遗留证据，Agent 失败重置后重试，完成后仅计当前业务轮。",
        flush=True,
    )
    directory = output / f"verification-case-{iteration}"
    remote = "/workspace/AutoTestSuite"
    runs = directory / "DataGathering/output/test_runs"
    interrupted = runs / "results-interrupted"
    interrupted.mkdir(parents=True, exist_ok=True)
    (interrupted / "summary.json").write_text('{"finished":false}')
    calls = []

    @task(persist_result=False)
    def record(name, **values):
        calls.append({"name": name, **values})
        print("[阶段]", name, values, flush=True)
        return values

    @flow(name=maintenance.snapshot.name, persist_result=False)
    async def snapshot(
        directory, name="original", iteration=0, run=None, stage=None, **options
    ):
        record("snapshot", snapshot_name=name, stage=stage, iteration=iteration)
        return {"snapshot": name}

    @flow(name=maintenance.clean_evidence.name, persist_result=False)
    async def clean(directory, service=None, pipeline=None):
        return record("clean")

    @flow(name=maintenance.reset_mail.name, persist_result=False)
    def mail(directory, **options):
        return record("mail")

    @flow(name=maintenance.reset_website.name, persist_result=False)
    def website(directory, **options):
        return record("website")

    @flow(name=verification.execute.name, persist_result=False)
    async def execute(directory, options=None):
        attempt = sum(item["name"] == "execute" for item in calls)
        record("execute", attempt=attempt)
        return {
            "run": remote + "/DataGathering/output/test_runs/results-" + str(attempt),
            "agent_errors": ["controlled API failure"] if attempt == 0 else [],
        }

    @flow(name=verification.statistics.name, persist_result=False)
    async def statistics(directory, run=None, service=None, pipeline=None):
        record("statistics", run=run)
        return {"score": 0.72, "perfect": 72, "planned": 100, "complete": True}

    with (
        patch.object(verification, "_location", lambda *args: (directory, remote)),
        patch.object(maintenance, "snapshot", snapshot),
        patch.object(maintenance, "clean_evidence", clean),
        patch.object(maintenance, "reset_mail", mail),
        patch.object(maintenance, "reset_website", website),
        patch.object(verification, "execute", execute),
        patch.object(verification, "statistics", statistics),
    ):
        result = await verification.run(str(directory), iteration=iteration)
    assert result["iteration"] == iteration
    assert result["snapshot"] == ("original-result" if iteration == 0 else f"refine{iteration}-result")
    assert [item["name"] for item in calls] == [
        "snapshot",
        "clean",
        "mail",
        "website",
        "execute",
        "snapshot",
        "clean",
        "mail",
        "website",
        "execute",
        "statistics",
        "snapshot",
    ]
    snapshots = [item for item in calls if item["name"] == "snapshot"]
    assert [item["stage"] for item in snapshots] == ["attempt", "attempt", "result"]
    assert all(item["iteration"] == iteration for item in snapshots)
    assert snapshots[0]["snapshot_name"] == "attempt-results-interrupted"
    print(
        "[通过] 取消遗留和 API 失败的证据均先保存；重试不消耗业务轮，完成才发布 result。",
        flush=True,
    )
    return {"iteration": result["iteration"], "calls": calls}


async def exercise_round(output):
    """Only repair/data phases run here; verification belongs to the outer loop."""
    from contextlib import ExitStack
    from functools import wraps
    calls = []

    @task(persist_result=False)
    def record(name, values):
        calls.append(name)
        print('[阶段]', name, flush=True)
        return values

    def replacement(original):
        @wraps(original.fn)
        async def body(*args, **kwargs):
            return record(original.name, {'application': 'application.json', 'iteration': 1})
        return flow(name=original.name, persist_result=False)(body)

    modules = [(refinement, 'suites'), (maintenance, 'snapshot_refined'),
               (refinement, 'apply'), (refinement, 'data'), (maintenance, 'snapshot_data')]
    expected = [getattr(module, name).name for module, name in modules]
    snapshots = {}
    with ExitStack() as stack:
        stack.enter_context(patch.object(refinement, 'archives', lambda *args: (output, '/workspace/AutoTestSuite', snapshots)))
        for module, name in modules:
            stack.enter_context(patch.object(module, name, replacement(getattr(module, name))))
        await refinement.round(str(output), 1, '/backup/original-result', '/run/results-original')
        assert calls == expected, calls
        snapshots.update({'refine1': {'snapshot': '/backup/refine1'},
                          'refine1-data': {'snapshot': '/backup/refine1-data'}})
        calls.clear()
        resumed = await refinement.round(str(output), 1, '/backup/original-result', '/run/results-original')
        assert not calls and resumed == snapshots['refine1-data']
        del snapshots['refine1-data']
        await refinement.round(str(output), 1, '/backup/original-result', '/run/results-original')
        assert calls == expected[2:]
    print('[通过] 单轮只执行五个修复/备份阶段；已完成和中途备份均支持续跑，验证只由外层调用。', flush=True)
    return {'children': expected, 'matches_definition': True, 'repair_resume_skipped': True}
