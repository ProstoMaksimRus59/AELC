"""Сборка конвертации: parse -> generate -> assemble."""
import ast
from .generator import LuaGenerator, build_name_map
from .runtime import build_output


def convert(source: str) -> str:
    tree = ast.parse(source)
    gen = LuaGenerator()
    gen.name_map = build_name_map(tree)  # транслитерация не-ASCII имён
    for st in tree.body:
        gen.s(st)
    return build_output(tree, chr(10).join(gen.out))
