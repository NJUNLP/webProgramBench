"""Reserve a Task's evaluation capacity for a whole target at a time."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import httpx
from prefect.client.schemas.actions import GlobalConcurrencyLimitCreate, GlobalConcurrencyLimitUpdate
from prefect.client.schemas.objects import ConcurrencyLeaseHolder
from prefect.concurrency.asyncio import ConcurrencySlotAcquisitionError, concurrency
from prefect.exceptions import ObjectAlreadyExists, ObjectNotFound
from wcs_exp.prefect_config import read_for_coordinator


DEFAULT_LIMIT = 60


def _name(directory):
    return 'wcs-judge-' + sha256(str(Path(directory).resolve()).encode()).hexdigest()


def capacity(directory, settings, *, limit=None, ensure=False):
    name = _name(directory)

    def read(connection):
        try:
            value = connection.read_global_concurrency_limit_by_name(name)
        except ObjectNotFound:
            if not ensure and limit is None:
                return {'limit': DEFAULT_LIMIT, 'reserved': 0}
            try:
                connection.create_global_concurrency_limit(GlobalConcurrencyLimitCreate(
                    name=name, limit=DEFAULT_LIMIT if limit is None else limit,
                ))
            except ObjectAlreadyExists:
                pass
            value = connection.read_global_concurrency_limit_by_name(name)
        if limit is not None and limit != value.limit:
            connection.update_global_concurrency_limit(name, GlobalConcurrencyLimitUpdate(limit=limit))
            value = connection.read_global_concurrency_limit_by_name(name)
        return {'limit': value.limit, 'reserved': value.active_slots}

    return read_for_coordinator(settings, read)


@asynccontextmanager
async def reserve(directory, settings, groups, run_id):
    current = await asyncio.to_thread(capacity, directory, settings, ensure=True)
    name = _name(directory)
    holder = ConcurrencyLeaseHolder(type='flow_run', id=UUID(run_id))
    async with AsyncExitStack() as stack:
        while True:
            if groups <= current['limit']:
                try:
                    await stack.enter_async_context(concurrency(name, occupy=groups, strict=True, holder=holder))
                except ConcurrencySlotAcquisitionError as error:
                    cause = error.__cause__
                    # A live edit can lower the limit while Prefect is waiting for slots.
                    if (not isinstance(cause, httpx.HTTPStatusError) or cause.response.status_code != 422
                            or cause.response.json().get('detail') != 'Slots requested is greater than the limit'):
                        raise
                else:
                    break
            await asyncio.sleep(5)
            current = await asyncio.to_thread(capacity, directory, settings)
        yield
