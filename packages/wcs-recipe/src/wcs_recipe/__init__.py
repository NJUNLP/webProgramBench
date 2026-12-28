"""Assemble experiment Compose models without allocating or starting resources."""

__version__ = "0.1.0"

from .assembly import Assembly, RecipeError, assemble_experiment, export_assembly

__all__ = ["Assembly", "RecipeError", "assemble_experiment", "export_assembly", "__version__"]
