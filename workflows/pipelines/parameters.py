"""Forward child flow arguments without another definition of their defaults."""

from copy import deepcopy
from inspect import Parameter, signature
from typing import Any, get_type_hints

from prefect.utilities.asyncutils import run_sync_in_worker_thread
from pydantic import create_model


def parameters_for(child, name, module, *, exclude=()):
    """A native Pydantic object built from a child's annotated Prefect signature.

    directory is supplied by the experiment, while all business fields, display
    annotations and nested stage models stay defined by the child itself.
    """
    hints = get_type_hints(child.fn, include_extras=True)
    fields = {
        key: (hints.get(key, Any),
              ... if value.default is Parameter.empty else deepcopy(value.default))
        for key, value in signature(child.fn).parameters.items() if key != 'directory' and key not in exclude
    }
    return create_model(name, __module__=module, **fields)


async def invoke(child, directory, options, *, wait_for=()):
    """Call native subflows, keeping synchronous setup off the async loop."""
    kwargs = {**options.model_dump(), 'wait_for': wait_for}
    if child.isasync:
        return await child(directory, **kwargs)
    return await run_sync_in_worker_thread(child, directory, **kwargs)


async def call(child, *args, **kwargs):
    """Invoke a native child flow without blocking the asynchronous parent loop."""
    if child.isasync:
        return await child(*args, **kwargs)
    return await run_sync_in_worker_thread(child, *args, **kwargs)
