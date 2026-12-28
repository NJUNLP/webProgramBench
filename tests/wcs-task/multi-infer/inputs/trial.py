@flow(name='held-inference-trial', retries=0, persist_result=False)
async def branch(directory: str, batch: str, trial: str, prior: str | None = None,
                 operation: str = 'infer'):
    context = batches.task_context(directory)
    identity = runtime.get().root_flow_run_id
    ready = batches.folder(context, batch) / 'held' / identity
    ready.parent.mkdir(parents=True, exist_ok=True)
    batches.write(ready.with_suffix('.json'), {'operation': operation, 'prior': prior})
    while not ready.exists():
        await asyncio.sleep(.1)
    if ready.read_text() == 'fail':
        raise RuntimeError('Fixture failure')
