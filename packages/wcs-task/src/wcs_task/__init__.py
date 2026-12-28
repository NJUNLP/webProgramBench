"""Optional persistent business contexts, separate from Prefect tasks."""

from .context import Task, TaskError

__version__ = "0.1.0"
__all__ = ["Task", "TaskError"]
