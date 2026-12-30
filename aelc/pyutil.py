"""Утилиты: Lua-ключевые слова и генерация строковых/чисковых литералов."""
import ast


LUA_KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function",
    "goto", "if", "in", "local", "nil", "not", "or", "repeat", "return", "then",
    "true", "until", "while",
}


def lua_string(s: str) -> str:
    """Питоновскую строку -> безопасный Lua-строковый литерал."""
    out = ['"']
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 32:
            out.append("\\%d" % ord(ch))
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def lua_number(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    return str(v)


def literal_number(node):
    """Число, если узел — числовой литерал (в т.ч. отрицательный,
    т.к. в AST '-2' — это UnaryOp(USub, Constant(2)), а не Constant(-2)).
    Иначе — None."""
    if isinstance(node, ast.Constant) and not isinstance(node.value, bool) \
            and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.USub):
            v = literal_number(node.operand)
            return None if v is None else -v
        if isinstance(node.op, ast.UAdd):
            return literal_number(node.operand)
    return None
