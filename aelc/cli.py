"""CLI: аргументы, чтение/запись файлов, обработка ошибок."""
import sys
import argparse
from .pipeline import convert


def main():
    p = argparse.ArgumentParser(
        prog="aelc", description="AELC — конвертер Python -> Lua (.py -> .lua)")
    p.add_argument("input", nargs="?", help="входной .py (иначе stdin)")
    p.add_argument("-o", "--output", help="выходной .lua (иначе stdout)")
    args = p.parse_args()
    if args.input:
        with open(args.input, encoding="utf-8") as f:
            source = f.read()
    else:
        source = sys.stdin.read()
    try:
        lua = convert(source)
    except NotImplementedError as ex:
        print("aelc: " + str(ex), file=sys.stderr); sys.exit(1)
    except SyntaxError as ex:
        print("aelc: ошибка синтаксиса Python: " + str(ex), file=sys.stderr)
        sys.exit(1)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(lua)
        print("aelc: записано в " + args.output)
    else:
        sys.stdout.write(lua)
