"""Readable presentation annotations on native Prefect definitions.

These annotations describe navigation and forms. Python and Prefect continue to
own execution, dependencies, parameter types and defaults.
"""

from dataclasses import dataclass
from pathlib import Path

from pydantic import Field


@dataclass(frozen=True)
class Display:
    top_level: bool = False
    context: str = 'experiment'
    title: str | None = None
    description: str | None = None
    title_key: str | None = None
    description_key: str | None = None
    icon: str | None = None
    children: tuple = ()
    after: tuple = ()
    sequential: bool = False
    parallel: tuple = ()
    retryable: bool = False
    refinable: bool = False
    loop_until_key: str | None = None
    loop_body: object | None = None

    def attributes(self):
        return {name: value for name in (
            'title', 'description', 'title_key', 'description_key', 'icon', 'loop_until_key', 'context',
            'retryable', 'refinable'
        ) if (value := getattr(self, name)) is not None}


def display(*, top_level=False, context='experiment', title=None, description=None,
            title_key=None, description_key=None, icon=None, children=(), after=(),
            sequential=False, parallel=(), retryable=False, refinable=False, loop_until_key=None, loop_body=None):
    """Attach display metadata without wrapping or replacing a Prefect object.

    Only explicitly marked top-level flows become catalog roots. context selects
    the owning UI context (experiment by default, task for cross-experiment work).
    It does not change Prefect execution or import an optional package. Children are
    references to definitions, not names to resolve or an execution plan.
    sequential previews an ordered chain; Python still performs the calls.
    parallel marks direct children whose native FlowRuns expand side by side
    within this parent invocation. Preview still uses one parameter template.
    loop_body points to the conditional child after the loop's stop decision.
    Other direct children precede the decision; the branch returns to their
    entry for the next check. loop_until_key describes the decision without
    defining execution policy.
    """
    metadata = Display(top_level=top_level, context=context, title=title, description=description,
        title_key=title_key, description_key=description_key, icon=icon,
        children=tuple(children), after=tuple(after), sequential=sequential, parallel=tuple(parallel),
        retryable=retryable, refinable=refinable, loop_until_key=loop_until_key, loop_body=loop_body)

    def annotate(definition):
        definition.wcs = metadata
        return definition

    return annotate


def reference(definition):
    return str(Path(definition.fn.__code__.co_filename).resolve()) + ':' + definition.fn.__name__


def parameter(*, label=None, label_key=None, widget=None, advanced=False, suggest=None, node=None, model_index=None, internal=False,
              recipe_purpose=None, experiment_role=None):
    """A native Pydantic Field for use in typing.Annotated parameters."""
    return Field(title=label, json_schema_extra={
        name: value for name, value in {
            'label': label, 'label_key': label_key, 'widget': widget,
            'advanced': advanced, 'suggest': suggest,
            'model_index': model_index, 'internal': internal,
            'recipe_purpose': recipe_purpose, 'experiment_role': experiment_role,
            'node': reference(node) if node is not None else None,
        }.items() if value is not None
    })
