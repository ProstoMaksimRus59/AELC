"""Анализ AST: какие хелперы нужны (не-ASCII идентификаторы транслитерирует
генератор — см. build_name_map)."""
import ast


def _uses(tree, name) -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == name for n in ast.walk(tree))


def _uses_input(tree) -> bool:
    return _uses(tree, "input")


def _uses_print(tree) -> bool:
    return _uses(tree, "print")


def _uses_len(tree) -> bool:
    return _uses(tree, "len")


def _uses_str(tree) -> bool:
    return _uses(tree, "str")


def _uses_fstring(tree) -> bool:
    """Есть ли f-строка (JoinedStr / FormattedValue). Нужен хелпер _pystr/_pyrepr,
    чтобы превращать выражения внутри {…} в строки (str()/repr()-стиль).
    ast.walk заодно проходит вложенные выражения, поэтому _get/_add/etc.
    подтянутся своими детекторами."""
    return any(isinstance(n, (ast.JoinedStr, ast.FormattedValue))
               for n in ast.walk(tree))


def _uses_format_spec(tree) -> bool:
    """Есть ли f-строка с format_spec (:{…}) — нужен хелпер _pyformat.
    Формат-спек может быть динамическим (f"{x:{w}}"), поэтому хелпер принимает
    спек строкой в рантайме, а не парсит его на этапе компиляции."""
    return any(isinstance(n, ast.FormattedValue) and n.format_spec is not None
               for n in ast.walk(tree))


def _uses_int(tree) -> bool:
    return _uses(tree, "int")


def _uses_float(tree) -> bool:
    return _uses(tree, "float")


def _uses_round(tree) -> bool:
    """round(...) — нужен хелпер _pyround (banker's rounding)."""
    return _uses(tree, "round")


def _uses_bool_call(tree) -> bool:
    """bool(...) — нужен хелпер _pybool (Python-truthiness). Отличается от
    _uses_bool, который детектит оператор and/or (тоже truthiness)."""
    return _uses(tree, "bool")


_SMALL_BUILTINS = frozenset({"min", "max", "sum", "abs", "sorted"})


def _uses_small_builtins(tree) -> bool:
    """min/max/sum/abs/sorted — нужен хелпер _py_small (реализации в runtime).

    sorted дополнительно требует _len (сортировка идёт по парам value,index,
    а индекс берётся из _len), поэтому вызывающий код тянет и его."""
    return any(_uses(tree, name) for name in _SMALL_BUILTINS)


def _uses_list_call(tree) -> bool:
    """list(...) — конструктор списка; нужен хелпер _pylist (runtime)."""
    return _uses(tree, "list")


def _uses_filter(tree) -> bool:
    """filter(...) — нужен хелпер _pyfilter (runtime)."""
    return _uses(tree, "filter")


def _uses_div(tree) -> bool:
    """Есть ли //, % или / (нужен хелпер с проверкой деления на ноль)."""
    divops = (ast.FloorDiv, ast.Mod, ast.Div)
    for n in ast.walk(tree):
        if isinstance(n, ast.BinOp) and isinstance(n.op, divops):
            return True
        if isinstance(n, ast.AugAssign) and isinstance(n.op, divops):
            return True
    return False


def _uses_bool(tree) -> bool:
    """Есть ли and/or (нужны хелперы для Python truthiness-эмуляции)."""
    for n in ast.walk(tree):
        if isinstance(n, ast.BoolOp):
            return True
    return False


def _uses_not(tree) -> bool:
    """Есть ли унарный not. Нужен _pytruthy из _BOOL_HELPER: нативный Lua not
    считает falsy только nil/false, а Python — ещё "", 0, [], {}, None.
    Поэтому not компилируется в `not _pytruthy(x)`, а не в голый `not x`."""
    for n in ast.walk(tree):
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return True
    return False


def _uses_dict(tree) -> bool:
    """Есть ли dict (литерал или методы dict)."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Dict):
            return True
        # Методы dict: d.keys(), d.values(), d.items(), d.get()
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            if n.func.attr in ("keys", "values", "items", "get"):
                return True
    return False


def _uses_for(tree) -> bool:
    """Есть ли цикл for не по range (нужен хелпер _iter для итерации)."""
    for n in ast.walk(tree):
        if isinstance(n, ast.For):
            it = n.iter
            if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
                    and it.func.id == "range":
                continue
            return True
    return False


# Имена строковых методов, для которых нужен хелпер _STR_HELPER.
# (dict-методы keys/values/items/get и файловые read/write/... обрабатываются
#  отдельно и сюда НЕ входят.)
_STR_METHODS = frozenset({
    "split", "rsplit", "strip", "lstrip", "rstrip", "lower", "upper",
    "capitalize", "replace", "startswith", "endswith", "count", "find",
    "splitlines", "join",
})


def _uses_str_method(tree) -> bool:
    """Есть ли вызовы строковых методов (нужен хелпер _STR_HELPER)."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            if n.func.attr in _STR_METHODS:
                return True
    return False


def _uses_list_remove(tree) -> bool:
    """Есть ли list.remove(...) (нужен хелпер _list_remove).

    list.append -> table.insert, хелпер не нужен.
    """
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            if n.func.attr == "remove":
                return True
    return False


def _uses_open(tree) -> bool:
    """Есть ли файловый ввод-вывод (нужен хелпер _file_open)."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name) and f.id == "open":
                return True
    return False


def _uses_contains(tree) -> bool:
    """Есть ли оператор in / not in (нужен хелпер _has)."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Compare):
            for op in n.ops:
                if isinstance(op, (ast.In, ast.NotIn)):
                    return True
    return False


def _target_has_subscript(t) -> bool:
    """Цель присваивания — Subscript, либо Tuple/List, содержащий Subscript
    (распаковка вида L[0], L[1] = ...). Только для целей записи (Store)."""
    if isinstance(t, ast.Subscript):
        return True
    if isinstance(t, (ast.Tuple, ast.List)):
        return any(_target_has_subscript(e) for e in t.elts)
    return False


def _uses_setitem(tree) -> bool:
    """Есть ли запись по индексу/ключу (a[i] = v или a[i] op= v).

    Нужен хелпер _set: dict пишется по ключу (с __order__), список —
    с 0-based сдвигом и проверкой границ. Учитывает и распаковку с целями-
    индексами (L[0], L[1] = ...), где Subscript вложен в Tuple-цель.
    """
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            targets = n.targets
        elif isinstance(n, (ast.AnnAssign, ast.AugAssign)):
            targets = [n.target]
        else:
            continue
        for t in targets:
            if _target_has_subscript(t):
                return True
    return False


def _imported_modules(tree):
    """Корни импортируемых модулей:  import math -> {'math'};  from os import x -> {'os'}."""
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                mods.add(a.name.split(".")[0])
        elif isinstance(n, ast.ImportFrom):
            if n.module:
                mods.add(n.module.split(".")[0])
    return mods


def _is_keyboard_interrupt(handler) -> bool:
    """ExceptHandler ловит именно KeyboardInterrupt (его оптимально выкидываем:
    Ctrl-C в Lua убивает процесс минув pcall, а в ALTA после него всё равно
    sys.exit())."""
    t = handler.type
    return isinstance(t, ast.Name) and t.id == "KeyboardInterrupt"


def _uses_exc_dispatch(tree) -> bool:
    """Нужен ли хелпер _py_exc_type: есть ли try с выборкой по типу исключений
    (несколько обработчиков, либо типизированный — кроме KeyboardInterrupt,
    который выкидывается и не требует pcall-диспетча). Одиночный bare-except
    остаётся catch-all и диспетч не требует."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Try):
            hs = [h for h in n.handlers if not _is_keyboard_interrupt(h)]
            if len(hs) > 1:
                return True
            if hs and hs[0].type is not None:
                return True
    return False


def _uses_try(tree) -> bool:
    """Есть ли try/except? Механизм pcall эмитит inline вызовы type()/error()
    (в т.ч. sentinel-elseif), а пользовательский код может затенить `type`
    параметром/переменной с тем же именем (в ALTA `type` -- параметр
    getinfolvl/lvlcha). Для таких программ нужен алиас _aelc_type."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Try):
            return True
    return False


def _is_literal_int(node):
    """Целочисленный ли литерал (в т.ч. отрицательный, т.к. -2 это UnaryOp)?"""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, int) and not isinstance(node.value, bool)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        o = node.operand
        return isinstance(o, ast.Constant) and isinstance(o.value, int) \
            and not isinstance(o.value, bool)
    return False


def _uses_dyn_idx(tree) -> bool:
    """Есть ли индексация НЕ целым литералом (переменная/выражение)?
    Тогда нужен рантайм-хелпер _idx (сдвиг + отрицательные при выполнении)."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Subscript) and not isinstance(n.slice, ast.Slice):
            if not _is_literal_int(n.slice):
                return True
    return False


def _uses_subscript(tree) -> bool:
    """Есть ли вообще индексация (чтение/запись)? Нужен хелпер _get."""
    return any(isinstance(n, ast.Subscript) for n in ast.walk(tree))


def _uses_slice(tree) -> bool:
    """Есть ли срез a[i:j:k]? Нужен хелпер _slice."""
    return any(isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Slice)
               for n in ast.walk(tree))


def _num_lit(n) -> bool:
    """Числовой литерал (int/float)? Для точной эмиссии сложения."""
    return isinstance(n, ast.Constant) and isinstance(n.value, (int, float))


def _uses_add(tree) -> bool:
    """Нужен ли рантайм-диспетчер _add (конкат/сложение с неизвестным типом)?

    Статический '+' остаётся только для двух числовых литералов; всё остальное
    (строки, списки, переменные, +=) компилируется в _add(...) с точной
    семантикой Python.
    """
    for n in ast.walk(tree):
        if isinstance(n, ast.AugAssign) and isinstance(n.op, ast.Add):
            return True
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            if not (_num_lit(n.left) and _num_lit(n.right)):
                return True
    return False
