"""AELC — ALTA Experimental Lua Compiler: конвертер Python -> Lua."""
__version__ = "0.4.0"
from .pipeline import convert
from .cli import main
__all__ = ["convert", "main", "__version__"]
