"""Генератор Lua-кода: обход AST Python (class LuaGenerator)."""
import ast
import builtins
from .pyutil import lua_string, lua_number, literal_number, LUA_KEYWORDS

# --- транслитерация не-ASCII идентификаторов -------------------------------
# Lua-лексер принимает только ASCII-имена. Кириллические идентификаторы
# («Сounter» с кириллической «С») транслируем в уникальные Lua-имена:
# префикс «cy_» + посимвольная транслитерация. Префикс нужен, чтобы
# визуально одинаковые кирилл/латиница («С» vs «C») не слипались в одно имя.
CYR_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "А": "A", "Б": "B", "В": "V", "Г": "G", "Д": "D", "Е": "E", "Ё": "Yo",
    "Ж": "Zh", "З": "Z", "И": "I", "Й": "Y", "К": "K", "Л": "L", "М": "M",
    "Н": "N", "О": "O", "П": "P", "Р": "R", "С": "S", "Т": "T", "У": "U",
    "Ф": "F", "Х": "H", "Ц": "Ts", "Ч": "Ch", "Ш": "Sh", "Щ": "Shch",
    "Ъ": "", "Ы": "Y", "Ь": "", "Э": "E", "Ю": "Yu", "Я": "Ya",
}


def _translit(name):
    """Posymbolno: кириллица -> латиница, прочие не-ASCII -> «_»."""
    return "".join(ch if ch.isascii() else CYR_MAP.get(ch, "_")
                   for ch in name)


def build_name_map(tree):
    """Python-идентификатор -> уникальное Lua-имя (весь обход AST сразу).

    ASCII-имена остаются как есть. Не-ASCII получают префикс «cy_» и
    транслитерацию; коллизии (разные py-имя -> одно lua-имя, например
    «аъб» и «аьб» оба в «ab») разрешаются суффиксами _2, _3... Сортировка
    детерминирована: ASCII-имя забирает «чистое» имя раньше кириллицы.
    """
    py_names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            py_names.add(n.id)
        elif isinstance(n, ast.arg):
            py_names.add(n.arg)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            py_names.add(n.name)
        elif isinstance(n, ast.alias) and n.asname:
            py_names.add(n.asname)
    name_map, taken = {}, {}
    for py in sorted(py_names):
        lua = py if py.isascii() else "cy_" + _translit(py)
        if lua in taken:
            base, i = lua, 2
            while lua in taken:
                lua = f"{base}_{i}"
                i += 1
        taken[lua] = py
        name_map[py] = lua
    return name_map


# Строковые методы -> имя Lua-хелпера (см. _STR_HELPER в runtime.py).
# rsplit без maxsplit идентичен split (разница только при maxsplit, а его
# мы не поддерживаем), поэтому оба маппятся на _str_split.
_STR_METHOD_MAP = {
    "split": "_str_split", "rsplit": "_str_split",
    "strip": "_str_strip", "lstrip": "_str_lstrip", "rstrip": "_str_rstrip",
    "lower": "_str_lower", "upper": "_str_upper",
    "capitalize": "_str_capitalize", "replace": "_str_replace",
    "startswith": "_str_startswith", "endswith": "_str_endswith",
    "count": "_str_count", "find": "_str_find",
    "splitlines": "_str_splitlines", "join": "_str_join",
}

# Builtin-функции Python, которые осознанно НЕ поддержаны: при конвертации
# падаем с понятным текстом вместо генерации заведомо битого Lua.
_UNSUPPORTED_BUILTINS = frozenset({
    "enumerate", "zip",
    "map", "tuple", "set", "dict", "frozenset",
    "type", "isinstance", "issubclass", "chr", "ord", "hex", "bin",
    "oct", "repr", "ascii", "format", "divmod", "pow", "eval", "exec",
    "compile", "vars", "dir", "globals", "locals", "hash", "id", "reversed",
    "iter", "next", "any", "all", "callable", "getattr", "setattr",
    "hasattr", "delattr", "bytes", "bytearray", "memoryview", "complex",
    "super", "property", "staticmethod", "classmethod", "object",
})
# Модули с shim — их можно вызывать как obj.func (math.floor, sys.exit,
# random.randint). Должно совпадать с ключами runtime.SHIMS.
_SHIM_MODULES = frozenset({"math", "sys", "random", "os", "statistics", "shutil", "re"})


def _is_seq_literal(node):
    """True для литералов-последовательностей ("abc", [..], (..)) — чтобы
    поймать умножение-повтор ("ab"*3, [1,2]*2), которое Lua не умеет."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    return isinstance(node, (ast.List, ast.Tuple))


def _collect_local_names(stmts):
    """Имена, которым присваивается внутри тела функции (по порядку, без дублей).

    Не заходит во вложенные function/class/lambda — у них своя область.
    Присваивание в элемент/атрибут (x[0]=..., o.a=...) НЕ делает x/o локальным
    (там Name стоит в контексте Load, а Store — у самого Subscript/Attribute).
    """
    names = []
    seen = set()

    def visit(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef, ast.Lambda)):
            return  # вложенная область видимости
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            if node.id not in seen:
                seen.add(node.id)
                names.append(node.id)
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    for st in stmts:
        visit(st)
    return names


class LuaGenerator(ast.NodeVisitor):
    name_map = {}  # выставляется prepare/pipeline: py-имя -> lua-имя

    def __init__(self):
        self.out = []
        self.level = 0
        self._match_ctr = 0   # временные переменные для match/case
        self._try_ctr = 0     # временные переменные для try/except
        self._unpack_ctr = 0  # временные переменные для распаковки a, b = f()
        # глубина «нахождения внутри try-тела» (текущей функции). >0 =>
        # return внутри try-тела оборачивается в sentinel, чтобы всплыть
        # через pcall-замыкание наружу (см. s_Try / s_Return).
        self._in_try_body = 0
        self._module_aliases = {}  # alias -> имя модуля (import math as m)

    # --- отступы -----------------------------------------------------------
    def line(self, text):
        self.out.append("    " * self.level + text)

    def push(self):
        self.level += 1

    def pop(self):
        self.level -= 1

    # --- диспетчер выражений ----------------------------------------------
    def e(self, node):
        """Вернуть строку Lua-выражения для узла AST."""
        method = getattr(self, "e_" + type(node).__name__, None)
        if method is None:
            raise NotImplementedError(
                f"не реализовано выражение: {type(node).__name__}")
        return method(node)

    def wrap(self, node):
        s = self.e(node)
        if isinstance(node, (ast.BinOp, ast.BoolOp, ast.UnaryOp, ast.Compare)):
            return "(" + s + ")"
        return s

    # --- выражения: литералы и имена --------------------------------------
    def e_Constant(self, node):
        v = node.value
        if v is None:
            return "nil"
        if v is True:
            return "true"
        if v is False:
            return "false"
        if isinstance(v, str):
            return lua_string(v)
        if isinstance(v, (int, float)):
            return lua_number(v)
        raise NotImplementedError(f"не реализована константа: {type(v).__name__}")

    def e_JoinedStr(self, node):
        """f-строка -> конкатенация: литеральные куски + _pystr/_pyrepr для {…}.

        Escaped braces {{ }} парсер уже превратил в обычные Constant('{'),
        так что здесь их отдельно обрабатывать не нужно. Вложенные f-строки
        работают рекурсивно (self.e -> e_JoinedStr)."""
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(lua_string(v.value))
            elif isinstance(v, ast.FormattedValue):
                parts.append(self._formatted(v))
            else:
                raise NotImplementedError(
                    f"не реализовано в f-строке: {type(v).__name__}")
        if not parts:
            return '""'                       # f"" -> пустая строка
        if len(parts) == 1:
            return parts[0]
        # несколько кусков -> конкатенация; внешние скобки страхуют от приоритета
        # унарных ops (иначе  not f"{x}"  дало бы  (not "a") .. _pystr(x)  в Lua)
        return "(" + " .. ".join(parts) + ")"

    def _formatted(self, node):
        """Один {…}: conversion (!r/!s/!a) и format_spec (:…).

        format_spec компилируется в вызов _pyformat(value, spec) — рантайм-хелпер
        повторяет format(v, spec) из Python. Спек может быть динамическим
        (f"{x:{w}}"), поэтому передаётся как выражение, а не парсится здесь."""
        inner = self.e(node.value)
        conv = node.conversion               # -1 | ord('s')=115 | ord('r')=114 | ord('a')=97
        if node.format_spec is not None:
            spec = self.e(node.format_spec)  # выражение-строка (часто константа)
            # Python: сначала conversion (!r/!s), потом format по спеку.
            if conv == -1 or conv == 115:    # без конверсии / !s
                return f"_pyformat({inner}, {spec})"
            if conv == 114:                  # !r -> repr(), потом форматируем как строку
                return f"_pyformat(_pyrepr({inner}), {spec})"
            if conv == 97:                   # !a -> ascii()
                raise NotImplementedError("f-string {!a} (ascii) не поддерживается")
            raise NotImplementedError(f"неизвестная конверсия f-string: {conv}")
        if conv == -1 or conv == 115:        # без конверсии / !s -> str()
            return f"_pystr({inner})"
        if conv == 114:                      # !r -> repr()
            return f"_pyrepr({inner})"
        if conv == 97:                       # !a -> ascii()
            raise NotImplementedError("f-string {!a} (ascii) не поддерживается")
        raise NotImplementedError(f"неизвестная конверсия f-string: {conv}")

    def nm(self, py_id):
        """Python-имя -> Lua-имя (для не-ASCII — транслит с префиксом cy_)."""
        return self.name_map.get(py_id, py_id)

    def _attr_access(self, node):
        """Доступ к атрибуту: ASCII и не keyword -> точка; иначе скобочный
        ключ (Lua-таблицы хранят UTF-8-ключи, семантика сохраняется)."""
        base = self.e(node.value)
        if node.attr.isascii() and node.attr not in LUA_KEYWORDS:
            return f"{base}.{node.attr}"
        return f"{base}[{lua_string(node.attr)}]"

    def e_Name(self, node):
        if node.id in LUA_KEYWORDS:
            raise NotImplementedError(
                f"имя '{node.id}' — зарезервированное слово Lua")
        return self.nm(node.id)

    # --- выражения: операторы ---------------------------------------------
    def e_BinOp(self, node):
        op = type(node.op).__name__
        l = self.wrap(node.left)
        r = self.wrap(node.right)
        if op == "FloorDiv":
            return f"_idiv({l}, {r})"
        if op == "Pow":
            return f"{l} ^ {r}"
        if op == "Add":
            # точная семантика Python: оба числа -> "+", иначе -> _add(...)
            ln, rn = literal_number(node.left), literal_number(node.right)
            if ln is not None and rn is not None:
                return f"{l} + {r}"
            return f"_add({l}, {r})"
        if op == "Mult":
            # повторение последовательности Lua не умеет -> падаем при конвертации
            if _is_seq_literal(node.left) or _is_seq_literal(node.right):
                raise NotImplementedError(
                    "умножение последовательности (\"ab\"*3, [1,2]*2) "
                    "пока не реализовано")
        if op == "Div":
            return f"_fdiv({l}, {r})"
        if op == "Mod":
            return f"_imod({l}, {r})"
        sym = {"Sub": "-", "Mult": "*"}.get(op)
        if sym is None:
            raise NotImplementedError(f"не реализован бинарный оператор: {op}")
        return f"{l} {sym} {r}"

    def e_UnaryOp(self, node):
        op = type(node.op).__name__
        if op == "UAdd":
            return self.e(node.operand)
        if op == "USub":
            return "-" + self.wrap(node.operand)
        if op == "Not":
            # Python-truthiness: not ""/0/[]/{} -> True. Нативный Lua not считает
            # falsy только nil/false, поэтому оборачиваем в _pytruthy (он вернёт
            # булево по Python-семантике, а уже к нему применяем Lua not).
            return "not _pytruthy(" + self.e(node.operand) + ")"
        raise NotImplementedError(f"не реализован унарный оператор: {op}")

    def cmp_op(self, op):
        return {
            "Eq": "==", "NotEq": "~=", "Lt": "<", "LtE": "<=",
            "Gt": ">", "GtE": ">=", "Is": "==", "IsNot": "~=",
        }.get(type(op).__name__)

    def e_Compare(self, node):
        parts = []
        prev = node.left
        for op, comp in zip(node.ops, node.comparators):
            if isinstance(op, (ast.In, ast.NotIn)):
                # in / not in -> _has(container, item); аргументы — выражения,
                # приоритеты не важны, wrap не нужен
                has = f"_has({self.e(comp)}, {self.e(prev)})"
                part = f"(not {has})" if isinstance(op, ast.NotIn) else has
            else:
                sym = self.cmp_op(op)
                if sym is None:
                    raise NotImplementedError(
                        f"оператор сравнения не реализован: {type(op).__name__}")
                part = f"{self.wrap(prev)} {sym} {self.wrap(comp)}"
            parts.append(part)
            prev = comp
        if len(parts) == 1:
            return parts[0]
        return "(" + " and ".join(parts) + ")"

    def e_BoolOp(self, node):
        # Python: "a and b and c" -> _pyand(_pyand(a, b), c)
        # Lua: нативный "and"/"or" не эмулирует Python truthiness (0 и "" ложны в Python).
        # Хелперы _pyand/_pyor делают проверку по Python-семантике.
        fname = "_pyand" if isinstance(node.op, ast.And) else "_pyor"
        acc = self.e(node.values[0])
        for v in node.values[1:]:
            acc = f"{fname}({acc}, {self.e(v)})"
        return acc

    def e_IfExp(self, node):
        # a if cond else b  ->  IIFE:
        #   (function() if cond then return a else return b end end)()
        # Выбран IIFE, а не трюк «cond and a or b», по двум причинам:
        #   1) ленивость — вычисляется только выбранная ветка (как в Python);
        #   2) корректность с falsy — «cond and a or b» вернёт b, когда a равно
        #      false/nil, а Python вернул бы a.
        return (f"(function() if {self.e(node.test)} then "
                f"return {self.e(node.body)} else return {self.e(node.orelse)} "
                f"end end)()")

    # --- выражения: структуры данных --------------------------------------
    def e_List(self, node):
        return "{" + ", ".join(self.e(x) for x in node.elts) + "}"

    def e_Tuple(self, node):
        return "{" + ", ".join(self.e(x) for x in node.elts) + "}"

    def e_Dict(self, node):
        # {"a": 1} -> {["a"] = 1, __is_dict__ = true, __order__ = {"a"}}
        # __is_dict__ — мета для рантайм-различия dict/список;
        # __order__ — порядок вставки ключей (как dict в Python 3.7+).
        pairs, order = [], []
        for k, v in zip(node.keys, node.values):
            if k is None:  # **unpack (dict unpacking) — не поддерживаем
                raise NotImplementedError("dict unpacking (**) пока не реализован")
            if isinstance(k, (ast.Tuple, ast.List, ast.Set)):
                raise NotImplementedError(
                    "dict с составными ключами (tuple/list/set) не поддерживается")
            if isinstance(k, ast.Constant) and k.value is None:
                raise NotImplementedError("dict с ключом None не поддерживается")
            ke = self.e(k)
            # Значение через _aelc_none: любой None (литерал или переменная)
            # становится sentinel-ом, иначе ключ «исчез» бы (t[k] = nil)
            ve = f"_aelc_none({self.e(v)})"
            pairs.append(f"[{ke}] = {ve}")
            order.append(ke)
        pairs.append("__is_dict__ = true")
        pairs.append("__order__ = {" + ", ".join(order) + "}")
        return "{" + ", ".join(pairs) + "}"

    def e_Attribute(self, node):
        return self._attr_access(node)

    def e_Subscript(self, node):
        # Чтение по индексу/срез: тип-зависимый хелпер (строка -> string.sub,
        # таблица -> 0-based и отрицательные). Запись — отдельно, в lvalue.
        s = node.slice
        cont = self.e(node.value)
        if isinstance(s, ast.Slice):
            return self._slice_call(cont, s)
        return f"_get({cont}, {self.e(s)})"    # индекс -> тип-зависимый хелпер

    def _slice_call(self, cont, s):
        """a[i:j:k] -> _slice(cont, i, j, k); отсутствующие границы -> nil."""
        lo = "nil" if s.lower is None else self.e(s.lower)
        hi = "nil" if s.upper is None else self.e(s.upper)
        st = "nil" if s.step is None else self.e(s.step)
        return f"_slice({cont}, {lo}, {hi}, {st})"

    def _lua_index(self, cont, n):
        """Python-индекс n -> Lua-индекс-выражение для контейнера cont."""
        if n >= 0:
            return str(n + 1)
        off = n + 1                            # -1 -> 0,  -2 -> -1
        if off == 0:
            return "#" + cont
        if off > 0:
            return f"#{cont} + {off}"
        return f"#{cont} - {-off}"

    # --- вызовы функций ----------------------------------------------------
    def _e_str_method(self, node):
        """Генерирует вызов строкового метода: recv.method(args...) -> _str_xxx."""
        attr = node.func.attr
        recv = self.e(node.func.value)
        margs = [self.e(a) for a in node.args]
        fn = _STR_METHOD_MAP[attr]
        # join вызывается на разделителе: sep.join(list) -> _str_join(sep, list)
        if attr == "join":
            if len(margs) != 1:
                raise NotImplementedError("str.join() требует 1 аргумент (список)")
            return f"{fn}({recv}, {margs[0]})"
        if attr == "replace":
            if len(margs) != 2:
                raise NotImplementedError("str.replace() требует 2 аргумента (old, new)")
            return f"{fn}({recv}, {margs[0]}, {margs[1]})"
        if margs:  # split(sep) / strip(chars) / startswith(x) / count(x) / find(x)
            return f"{fn}({recv}, {margs[0]})"
        return f"{fn}({recv})"  # lower/upper/capitalize/splitlines/split()/strip()

    def _e_list_method(self, node):
        attr = node.func.attr
        recv = self.e(node.func.value)
        margs = [self.e(a) for a in node.args]
        if len(margs) != 1:
            raise NotImplementedError(f"list.{attr}() требует 1 аргумент")
        if attr == "append":
            return f"table.insert({recv}, {margs[0]})"
        return f"_list_remove({recv}, {margs[0]})"

    def e_Lambda(self, node):
        # lambda args: expr  ->  (function(args) return expr end)
        # Обёрнута в скобки, чтобы годилась как выражение: аргумент filter(...),
        # элемент списка, часть крупного выражения. Тело — одно выражение.
        a = node.args
        if a.vararg or a.kwarg or a.kwonlyargs or a.defaults:
            raise NotImplementedError(
                "сложные аргументы lambda (*args, **kwargs, defaults) "
                "пока не реализованы")
        params = ", ".join(self.nm(x.arg) for x in a.args)
        body = self.e(node.body)
        return f"(function({params}) return {body} end)"

    def e_Call(self, node):
        fname = node.func.id if isinstance(node.func, ast.Name) else None

        # print — отдельно: умеет sep=/end= и должен печатать как Python
        if fname == "print":
            return self.py_print(node)

        # Явно неподдерживаемые builtin'ы — понятная ошибка при конвертации.
        if fname in _UNSUPPORTED_BUILTINS:
            raise NotImplementedError(
                f"builtin '{fname}' пока не реализован")

        # Методы объектов obj.method(...) не поддерживаются; исключение —
        # shim-модули (math.floor, sys.exit) и dict-методы (keys/values/items/get).
        if isinstance(node.func, ast.Attribute):
            # Вызов функции модуля (os.system, math.floor, sys.exit, ...).
            # Проверяем ДО веток dict/str/list/file-методов: иначе os.remove
            # spuriously попадал бы в «методы списков» (коллизия имён remove).
            _mroot = node.func
            while isinstance(_mroot, ast.Attribute):
                _mroot = _mroot.value
            if isinstance(_mroot, ast.Name) and (
                    _mroot.id in _SHIM_MODULES or
                    _mroot.id in self._module_aliases):
                if node.keywords:
                    raise NotImplementedError(
                        "keyword-аргументы вызова модульной функции "
                        "пока не реализованы")
                margs = [self.e(a) for a in node.args]
                return f"{self.e(node.func)}({', '.join(margs)})"
            # dict-методы: d.keys(), d.values(), d.items(), d.get()
            if node.func.attr in ("keys", "values", "items", "get"):
                obj = self.e(node.func.value)
                args = [self.e(a) for a in node.args]
                if node.func.attr == "keys":
                    return f"_dict_keys({obj})"
                if node.func.attr == "values":
                    return f"_dict_values({obj})"
                if node.func.attr == "items":
                    return f"_dict_items({obj})"
                if node.func.attr == "get":
                    # d.get(key, default) — default опционален
                    if len(args) == 1:
                        return f"_dict_get({obj}, {args[0]}, nil)"
                    return f"_dict_get({obj}, {args[0]}, {args[1]})"
            # Методы файла: f.read() / f.readline() / f.readlines() /
            # f.write(s) / f.close() — из open() (см. _FILE_HELPER)
            if node.func.attr in ("read", "readline", "readlines",
                                  "write", "close"):
                obj = self.e(node.func.value)
                margs = [self.e(a) for a in node.args]
                if node.func.attr == "read":
                    # read(n) передаётся как есть: Lua принимает и число, и строку
                    return f"{obj}:read({margs[0]})" if margs \
                        else f"{obj}:read()"
                if node.func.attr == "readline":
                    return f"{obj}:readline()"
                if node.func.attr == "readlines":
                    return f"{obj}:readlines()"
                if node.func.attr == "write":
                    return f"{obj}:write({margs[0]})" if margs \
                        else "error('IOError: write() требует данные', 0)"
                return f"{obj}:close()"
            # Методы строк: split/strip/lower/replace/... (см. _STR_HELPER)
            if node.func.attr in _STR_METHOD_MAP:
                return self._e_str_method(node)
            # Методы списков: append / remove
            if node.func.attr in ("append", "remove"):
                return self._e_list_method(node)
            # Обычные методы объектов не поддерживаются
            root = node.func
            while isinstance(root, ast.Attribute):
                root = root.value
            if not (isinstance(root, ast.Name) and
                    (root.id in _SHIM_MODULES or
                     root.id in self._module_aliases)):
                raise NotImplementedError(
                    f"методы объектов (obj.{node.func.attr}(...)) "
                    "пока не реализованы")

        # open() — раньше проверки keyword-аргументов: encoding= игнорируется,
        # т.к. Lua 5.4 работает с UTF-8 нативно (Python-ный encoding — no-op)
        if fname == "open":
            for kw in node.keywords:
                if kw.arg != "encoding":
                    raise NotImplementedError(
                        f"open(): keyword-аргумент '{kw.arg}' пока не реализован")
            oargs = [self.e(a) for a in node.args]
            if not oargs:
                raise NotImplementedError("open() требует имя файла")
            if len(oargs) == 1:
                return f"_file_open({oargs[0]})"
            return f"_file_open({oargs[0]}, {oargs[1]})"

        if node.keywords and fname != "sorted":
            raise NotImplementedError(
                "keyword-аргументы вызова (кроме print(sep=, end=) "
                "и sorted(key=, reverse=)) пока не реализованы")
        args = [self.e(a) for a in node.args]

        if fname == "input":
            if args:
                return f"_input({args[0]})"
            return "_input()"
        if fname == "int":
            return f"_pyint({args[0]})" if args else "0"
        if fname == "float":
            # _pyfloat: float-подвид (tonumber("3262") в Lua 5.4 вернул бы
            # integer -> str "3262" вместо Python "3262.0") + ValueError.
            return f"_pyfloat({args[0]})" if args else "0.0"
        if fname == "str":
            return f"_pystr({args[0]})" if args else '""'
        if fname == "round":
            # round(x) / round(x, ndigits) — banker's rounding (см. _pyround)
            if not args:
                raise NotImplementedError("round() требует аргумент")
            if len(args) == 1:
                return f"_pyround({args[0]})"
            return f"_pyround({args[0]}, {args[1]})"
        if fname == "bool":
            return f"_pybool({args[0]})" if args else "false"
        # --- list() конструктор: list() -> [], list(x) -> _pylist(x) (копия) ---
        if fname == "list":
            if node.keywords:
                raise NotImplementedError("list() не принимает keyword-аргументы")
            if len(args) == 0:
                return "{}"
            if len(args) == 1:
                return f"_pylist({args[0]})"
            raise NotImplementedError("list() принимает 0 или 1 аргумент")
        # --- filter(func, it): список элементов, где func(elem) истинно ---
        if fname == "filter":
            if node.keywords:
                raise NotImplementedError("filter() не принимает keyword-аргументы")
            if len(args) != 2:
                raise NotImplementedError(
                    "filter() требует 2 аргумента (func, iterable)")
            return f"_pyfilter({args[0]}, {args[1]})"
        # --- «мелкие» builtin'ы: min/max/sum/abs/sorted (см. _PY_SMALL_HELPER) ---
        if fname in ("min", "max", "sum", "abs", "sorted"):
            if fname != "sorted":
                for kw in node.keywords:
                    raise NotImplementedError(
                        f"{fname}(): keyword-аргумент '{kw.arg}' пока не реализован")
            if fname == "abs":
                if len(args) != 1:
                    raise NotImplementedError("abs() требует 1 аргумент")
                return f"_pyabs({args[0]})"
            if fname == "sum":
                if len(args) == 1:
                    return "_pysum({})".format(args[0])
                if len(args) == 2:
                    return f"_pysum({args[0]}, {args[1]})"
                raise NotImplementedError("sum() требует 1–2 аргумента")
            if fname in ("min", "max"):
                if not args:
                    raise NotImplementedError(f"{fname}() требует хотя бы 1 аргумент")
                return f"_py{fname}({', '.join(args)})"
            if fname == "sorted":
                if len(args) != 1:
                    raise NotImplementedError("sorted() принимает 1 аргумент")
                # key=<callable> и reverse=True/False (см. _pysorted в runtime)
                key_arg, rev_arg = "nil", "false"
                for kw in node.keywords:
                    if kw.arg == "key":
                        v = kw.value
                        # голое имя builtin (key=len) в Lua стало бы nil-глобалом,
                        # и _pysorted молча откатился бы на сортировку без ключа.
                        # Падаем с понятной ошибкой вместо тихой подмены результата.
                        if isinstance(v, ast.Name) and hasattr(builtins, v.id):
                            raise NotImplementedError(
                                f"sorted(key={v.id}): builtin-функция как значение "
                                "пока не поддерживается (в Lua это было бы nil). "
                                "Передай свою функцию (def) — lambda появится позже.")
                        key_arg = self.e(v)
                    elif kw.arg == "reverse":
                        v = kw.value
                        if isinstance(v, ast.Constant) and v.value is True:
                            rev_arg = "true"
                        elif isinstance(v, ast.Constant) and v.value is False:
                            rev_arg = "false"
                        else:
                            raise NotImplementedError(
                                "sorted(): reverse= пока поддерживает только True/False")
                    else:
                        raise NotImplementedError(
                            f"sorted(): keyword-аргумент '{kw.arg}' не поддерживается")
                return f"_pysorted({args[0]}, {key_arg}, {rev_arg})"
        if fname == "len":
            return f"_len({args[0]})" if args else "0"
        if fname == "range":
            raise NotImplementedError("range вне for пока не реализован")

        return f"{self.e(node.func)}({', '.join(args)})"

    def py_print(self, node):
        """print(...) -> Lua с выводом как в Python: разделитель-пробел,
        None/True/False вместо nil/true/false, поддержка sep= и end=."""
        sep = end = None
        for kw in node.keywords:
            if kw.arg == "sep":
                sep = self.e(kw.value)
            elif kw.arg == "end":
                end = self.e(kw.value)
            else:
                raise NotImplementedError(
                    f"print: неизвестный именованный аргумент '{kw.arg}'")
        args = [self.e(a) for a in node.args]

        # обычный случай (без sep/end) — компактный читаемый вызов
        if sep is None and end is None:
            return "_pyprint(" + ", ".join(args) + ")"

        # sep/end заданы — раскрываем в io.write с явным разделителем
        sep_e = sep if sep is not None else lua_string(" ")
        end_e = end if end is not None else lua_string(chr(10))
        if not args:
            return f"io.write({end_e})"
        joined = (" .. " + sep_e + " .. ").join(f"_pystr({a})" for a in args)
        return f"io.write({joined} .. {end_e})"

    # --- диспетчер инструкций ---------------------------------------------
    def s(self, node):
        method = getattr(self, "s_" + type(node).__name__, None)
        if method is None:
            raise NotImplementedError(
                f"не реализована инструкция: {type(node).__name__}")
        method(node)

    def s_Expr(self, node):
        v = node.value
        if isinstance(v, ast.Call):
            self.line(self.e(v))
        elif isinstance(v, ast.Constant) and isinstance(v.value, str):
            # docstring / строка-выражение -> комментарий
            for ln in (v.value.splitlines() or [""]):
                self.line("-- " + ln)
        else:
            self.line("-- " + self.e(v))

    def lvalue(self, node):
        if isinstance(node, ast.Name):
            return self.nm(node.id)
        if isinstance(node, ast.Attribute):
            return self._attr_access(node)
        if isinstance(node, (ast.Tuple, ast.List)):
            return ", ".join(self.lvalue(x) for x in node.elts)
        if isinstance(node, ast.Subscript):
            return self._subscript_lvalue(node)
        raise NotImplementedError(f"не реализована lvalue: {type(node).__name__}")

    def _subscript_lvalue(self, node):
        """L-value для a[i] = v — запасной путь (основные ветки идут через _set)."""
        s = node.slice
        cont = self.e(node.value)
        n = literal_number(s)
        if n is not None:
            if n >= 0:
                return f"{cont}[{n + 1}]"
            return f"{cont}[#{cont} + {n} + 1]"
        idx = self.e(s)
        return f"{cont}[({idx} < 0 and #{cont} + {idx} + 1) or ({idx} + 1)]"

    def _assign_target(self, t, rhs):
        """Присваивание одной цели: a[i] = v -> _set (dict/список), иначе lvalue."""
        if isinstance(t, ast.Subscript):
            self.line(f"_set({self.e(t.value)}, {self.e(t.slice)}, {rhs})")
        else:
            self.line(f"{self.lvalue(t)} = {rhs}")

    def s_Assign(self, node):
        # распаковка кортежа:  a, b = x, y  ->  a, b = x, y
        # Lua выполняет множественное присваивание нативно (все правые части
        # вычисляются до присваивания), поэтому swap  a, b = b, a  корректен.
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Tuple):
            targets = node.targets[0].elts
            if isinstance(node.value, ast.Tuple):
                # a, b = x, y  ->  нативное множественное присваивание Lua
                # (все правые части вычисляются до присваивания -> swap корректен)
                values = node.value.elts
                if len(targets) != len(values):
                    raise NotImplementedError(
                        "распаковка: не совпадает число целей и значений")
                if any(isinstance(t, ast.Subscript) for t in targets):
                    # цели с индексами: по одной строке _set на каждую
                    rhss = [self.e(v) for v in values]
                    for t, v in zip(targets, rhss):
                        self._assign_target(t, v)
                    return
                lhs = ", ".join(self.lvalue(t) for t in targets)
                rhs = ", ".join(self.e(v) for v in values)
                self.line(f"{lhs} = {rhs}")
                return
            # a, b = f()  (или [1, 2] / переменной-кортежем): f() возвращает
            # кортеж как таблицу {..}. Вычисляем правую часть ОДИН раз во
            # временную переменную, затем распаковываем прямой 1-based
            # индексацией (тот же приём, что в for k, v in lst:). Без доп. хелперов.
            # Примечание: проверка числа элементов не добавляется -- как и в
            # for-распаковке; при несовпадении лишний цель получит nil.
            self._unpack_ctr += 1
            tmp = f"_unpack_{self._unpack_ctr}"
            self.line(f"local {tmp} = {self.e(node.value)}")
            if any(isinstance(t, ast.Subscript) for t in targets):
                for i, t in enumerate(targets):
                    self._assign_target(t, f"{tmp}[{i + 1}]")
                return
            lhs = ", ".join(self.lvalue(t) for t in targets)
            rhs = ", ".join(f"{tmp}[{i + 1}]" for i in range(len(targets)))
            self.line(f"{lhs} = {rhs}")
            return
        rhs = self.e(node.value)
        for t in node.targets:
            self._assign_target(t, rhs)

    def s_AnnAssign(self, node):
        # x: int = 5  ->  x = 5   (аннотацию отбрасываем)
        if node.value is not None:
            self._assign_target(node.target, self.e(node.value))
        else:
            self._assign_target(node.target, "nil")

    def s_AugAssign(self, node):
        op = type(node.op).__name__
        r = self.e(node.value)
        sym = {"Sub": "-", "Mult": "*"}.get(op)
        if sym is None and op not in ("FloorDiv", "Pow", "Add", "Div", "Mod"):
            raise NotImplementedError(f"не реализован += оператор: {op}")
        if isinstance(node.target, ast.Subscript):
            # a[i] op= v: читаем _get, пишем _set; cont/idx — по одному разу (_c/_i)
            cont = self.e(node.target.value)
            idx = self.e(node.target.slice)
            g = "_get(_c, _i)"
            if op == "FloorDiv":
                expr = f"_idiv({g}, {r})"
            elif op == "Pow":
                expr = f"({g}) ^ ({r})"
            elif op == "Add":
                # тип цели неизвестен статически -> рантайм-диспетчер _add
                expr = f"_add({g}, {r})"
            elif op == "Div":
                expr = f"_fdiv({g}, {r})"
            elif op == "Mod":
                expr = f"_imod({g}, {r})"
            else:
                expr = f"({g}) {sym} ({r})"
            self.line(f"do local _c = {cont} local _i = {idx} "
                      f"_set(_c, _i, {expr}) end")
            return
        t = self.lvalue(node.target)
        if op == "FloorDiv":
            self.line(f"{t} = _idiv({t}, {r})")
        elif op == "Pow":
            self.line(f"{t} = ({t}) ^ ({r})")
        elif op == "Add":
            self.line(f"{t} = _add({t}, {r})")
        elif op == "Div":
            self.line(f"{t} = _fdiv({t}, {r})")
        elif op == "Mod":
            self.line(f"{t} = _imod({t}, {r})")
        else:
            self.line(f"{t} = {t} {sym} {r}")

    def s_If(self, node):
        cur = node
        first = True
        while True:
            kw = "if" if first else "elseif"
            self.line(f"{kw} {self.e(cur.test)} then")
            self.push()
            for st in cur.body:
                self.s(st)
            self.pop()
            first = False
            if len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If):
                cur = cur.orelse[0]
                continue
            if cur.orelse:
                self.line("else")
                self.push()
                for st in cur.orelse:
                    self.s(st)
                self.pop()
            break
        self.line("end")

    def s_While(self, node):
        if node.orelse:
            raise NotImplementedError("while...else пока не реализован")
        self.line(f"while {self.e(node.test)} do")
        self.push()
        for st in node.body:
            self.s(st)
        self._continue_label(node)
        self.pop()
        self.line("end")

    def s_For(self, node):
        if node.orelse:
            raise NotImplementedError("for...else пока не реализован")
        it = node.iter
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
                and it.func.id == "range":
            self._for_range(node)
        else:
            # Итерация по списку/dict. _iter: dict -> ключи (порядок вставки),
            # список/строка -> сам объект. Статически тип неизвестен — решает
            # рантайм, поэтому обёртка _iter стоит всегда.
            iter_expr = self.e(it)
            already_pushed = False
            if isinstance(node.target, ast.Tuple):
                vars = [self.e(t) for t in node.target.elts]
                if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) \
                        and it.func.attr == "items":
                    # for k, v in d.items(): _dict_items -> список пар {k, v}
                    self.line(f"for _, pair in ipairs({iter_expr}) do")
                    self.push()
                    self.line("local " + ", ".join(vars) + " = " +
                              ", ".join(f"pair[{i+1}]" for i in range(len(vars))))
                    already_pushed = True
                else:
                    # for k, v in lst: — распаковка каждого элемента-кортежа
                    self.line(f"for _, elem in ipairs(_iter({iter_expr})) do")
                    self.push()
                    self.line("local " + ", ".join(vars) + " = " +
                              ", ".join(f"elem[{i+1}]" for i in range(len(vars))))
                    already_pushed = True
            else:
                var = self.e(node.target)
                self.line(f"for _, {var} in ipairs(_iter({iter_expr})) do")
            if not already_pushed:
                self.push()
            for st in node.body:
                self.s(st)
            self._continue_label(node)
            self.pop()
            self.line("end")

    def _for_range(self, node):
        call = node.iter
        a = call.args
        t = self.e(node.target)
        if len(a) == 1:
            # range(n) в Python = 0..n-1  ->  стартуем с 0, а не с 1
            start, stop = "0", self.e(a[0])
            step_expr = None
        elif len(a) == 2:
            start, stop = self.e(a[0]), self.e(a[1])
            step_expr = None
        elif len(a) == 3:
            start, stop = self.e(a[0]), self.e(a[1])
            step_expr = self.e(a[2])
        else:
            raise NotImplementedError("range с >3 аргументами пока не реализован")

        # знак шага -> подстройка исключающего stop
        step_val = literal_number(a[2]) if len(a) == 3 else None
        if step_val is None:
            step_val = 1                        # нет шага / не-литерал -> считаем +
        if step_val >= 0:
            end = f"({stop}) - 1"               # range исключает stop
            default_step = "1"
        else:
            end = f"({stop}) + 1"
            default_step = "-1"
        step = step_expr if step_expr is not None else default_step

        self.line(f"for {t} = {start}, {end}, {step} do")
        self.push()
        for st in node.body:
            self.s(st)
        self._continue_label(node)
        self.pop()
        self.line("end")

    def _contains_continue(self, node):
        return any(isinstance(c, ast.Continue) for c in ast.walk(node))

    def _continue_label(self, node):
        if self._contains_continue(node):
            self.line("::continue::")

    def s_Return(self, node):
        # return ВНУТРИ try-тела: его нельзя просто «return» — это вернуло бы
        # из pcall-замыкания, а не из функции. Оборачиваем в sentinel-таблицу;
        # s_Try после pcall ловит её и делает настоящий return наружу.
        if self._in_try_body > 0:
            val = self.e(node.value) if node.value is not None else "nil"
            self.line(f"return {{__aelc_ret = true, value = {val}}}")
            return
        if node.value is not None:
            self.line(f"return {self.e(node.value)}")
        else:
            self.line("return")

    def s_Break(self, node):
        self.line("break")

    def s_Continue(self, node):
        self.line("goto continue")

    def s_Pass(self, node):
        pass  # пустой блок в Lua допустим

    def s_Import(self, node):
        # import a, b as c  ->  local a = _py_a;  local c = _py_b
        for alias in node.names:
            root = alias.name.split(".")[0]
            bind = alias.asname or root
            self._module_aliases[bind] = root
            self.line(f"local {bind} = _py_{root}")

    def s_ImportFrom(self, node):
        # from a import x, y as z  ->  local x, y = _py_a.x, _py_a.y
        if node.level:
            raise NotImplementedError("относительный import (from . ) пока не реализован")
        if not node.module:
            raise NotImplementedError("from . import пока не реализован")
        root = node.module.split(".")[0]
        lhs, rhs = [], []
        for alias in node.names:
            if alias.name == "*":
                raise NotImplementedError("from ... import * пока не реализован")
            lhs.append(self.nm(alias.asname or alias.name))
            rhs.append(f"_py_{root}.{alias.name}")
        self.line(f"local {', '.join(lhs)} = {', '.join(rhs)}")

    def s_FunctionDef(self, node):
        if node.args.vararg or node.args.kwarg or node.args.kwonlyargs \
                or node.args.defaults:
            raise NotImplementedError(
                "сложные аргументы функции (*args, **kwargs, defaults) "
                "пока не реализованы")
        params = ", ".join(self.nm(a.arg) for a in node.args.args)
        self.line(f"function {self.nm(node.name)}({params})")
        self.push()
        body = node.body
        if body and isinstance(body[0], ast.Expr) and isinstance(
                body[0].value, ast.Constant) and isinstance(
                body[0].value.value, str):
            body = body[1:]  # пропуск docstring
        # Python: переменная, присвоенная внутри функции, — локальна для неё.
        # В Lua без `local` она стала бы глобальной и затёрла бы внешнюю
        # (x=100 ... def f(): x=5 ... -> в Python print(x) даёт 100, без local дало бы 5).
        # Объявляем все локалы функции одной строкой в начале тела.
        param_names = {a.arg for a in node.args.args}
        local_names = [self.nm(n) for n in _collect_local_names(body)
                       if n not in param_names]
        if local_names:
            self.line("local " + ", ".join(local_names))
        # Тело функции — новый scope для try-sentinel: return внутри вложенной
        # функции принадлежит ЕЙ, а не внешнему try. Сбрасываем счётчик и
        # восстанавливаем после (внешний try-контекст не теряем).
        saved_try = self._in_try_body
        self._in_try_body = 0
        for st in body:
            self.s(st)
        if not body:
            self.line("-- (пустое тело)")
        # Python-функция, не закончившаяся return, возвращает None; в Lua —
        # "ничего" (0 значений). Явный return nil выравнивает семантику,
        # чтобы print(f()) давало None, а не пустую строку.
        if not body or not isinstance(body[-1], ast.Return):
            self.line("return nil")
        self._in_try_body = saved_try
        self.pop()
        self.line("end")

    def s_ClassDef(self, node):
        raise NotImplementedError("классы пока не реализованы")

    # --- match / case  (структурное сопоставление, Python 3.10+) -----------
    def s_Match(self, node):
        # match/case -> цепочка if/elseif. Subject вычисляем ОДИН раз во
        # временную переменную (на случай сложного выражения в match x[...]:).
        cases = node.cases
        #  case _:  (wildcard)  имеет смысл только последним -> это Lua else
        for i, c in enumerate(cases):
            if self._is_wildcard(c) and i != len(cases) - 1:
                raise NotImplementedError(
                    "match/case: case _: должен быть последним")
        self._match_ctr += 1
        subj = f"_match_{self._match_ctr}"
        self.line(f"local {subj} = {self.e(node.subject)}")
        first = True
        for c in cases:
            if self._is_wildcard(c):
                # wildcard:  else  (если не первый), иначе  if true then
                self.line("if true then" if first else "else")
            else:
                kw = "if" if first else "elseif"
                self.line(f"{kw} {self._match_value_cond(subj, c)} then")
            first = False
            self.push()
            for st in c.body:
                self.s(st)
            self.pop()
        self.line("end")

    @staticmethod
    def _is_wildcard(case):
        p = case.pattern
        return (isinstance(p, ast.MatchAs) and p.pattern is None
                and p.name is None)

    def _match_value_cond(self, subj, case):
        p = case.pattern
        if not isinstance(p, ast.MatchValue):
            raise NotImplementedError(
                f"match/case: паттерн {type(p).__name__} пока не реализован "
                f"(поддерживаются  case <литерал>:  и  case _: )")
        cond = f"{subj} == {self.e(p.value)}"
        if case.guard is not None:
            cond = f"({cond}) and ({self.e(case.guard)})"
        return cond

    # --- try / except  ->  pcall + выборка обработчика по типу --------------
    def s_Try(self, node):
        if node.orelse:
            raise NotImplementedError("try...else пока не реализован")
        if node.finalbody:
            raise NotImplementedError(
                "try...finally пока не реализован (потребует xpcall)")

        # Оптимизация KeyboardInterrupt: pcall в Lua НЕ перехватывает Ctrl-C
        # (сигнал убивает процесс), а в ALTA после `except KeyboardInterrupt`
        # всё равно стоит sys.exit(). Поэтому такие обработчики выкидываем.
        # Если не осталось ни одного -- раскрываем try: тело выполняется
        # напрямую (ошибки всплывают, Ctrl-C убивает процесс -- поведение
        # эквивалентно sys.exit()).
        handlers = [h for h in node.handlers
                    if not self._is_keyboard_interrupt(h)]
        if not handlers:
            for st in node.body:
                self.s(st)
            return

        # break/continue в try-теле работают, только если их цикл НАХОДИТСЯ
        # внутри этого же try-тела: Lua-шний break/continue не может «перепрыгнуть»
        # границу pcall-замыкания. Если цикл снаружи try -- падает компилятор Lua,
        # поэтому отсекаем это на этапе конвертации с понятной ошибкой.
        if self._try_dangling_ctrl(node.body):
            raise NotImplementedError(
                "break/continue внутри try нацелен на цикл ВНЕ try -- так не "
                "работает через pcall-замыкание (вынеси try из цикла или "
                "помести сам цикл внутрь try)")

        self._try_ctr += 1
        ok, err = f"_ok_{self._try_ctr}", f"_err_{self._try_ctr}"
        etype = f"_etype_{self._try_ctr}"
        # Нужна ли после pcall «ловля return-sentinel»: есть ли в теле return
        # (принадлежащий этой же функции, не во вложенной def).
        has_return = self._body_has_return(node.body)

        # --- тело try внутри pcall-замыкания ---
        # return в теле оборачивается в sentinel-таблицу (см. s_Return), чтобы
        # не запереть его в замыкании, а всплыть наружу как настоящий return.
        self._in_try_body += 1
        self.line(f"local {ok}, {err} = pcall(function()")
        self.push()
        for st in node.body:
            self.s(st)
        self.pop()
        self.line("end)")
        self._in_try_body -= 1

        # Одиночный bare-except -- старый путь: catch-all без диспетча (и без
        # хелпера _py_exc_type). Всё остальное (типизированный или несколько)
        # идёт через выборку по типу.
        if len(handlers) == 1 and handlers[0].type is None:
            h = handlers[0]
            self.line(f"if not {ok} then  -- исключение: любое (bare except)")
            self.push()
            for st in h.body:
                self.s(st)
            self.pop()
            self._try_emit_return_sentinel(err, has_return)
            self.line("end")
            return

        # --- диспетч по типу исключения ---
        self.line(f"if not {ok} then  -- исключение: выборка по типу")
        self.push()
        self.line(f"local {etype} = _py_exc_type({err})")
        # Цепочка if/elseif по обработчикам в исходном порядке (первый совпавший
        # побеждает, как в Python). Catch-all (bare / Exception / BaseException)
        # -- резерв, который ловит всё остальное.
        has_catchall = False
        for i, h in enumerate(handlers):
            cond = self._exc_match_cond(h.type, etype)
            is_last = (i == len(handlers) - 1)
            if cond is None:  # catch-all
                has_catchall = True
                # i==0 -- ПЕРВАЯ ветка цепочки: должен быть `if`, а не `else`
                # (одиночный `except Exception:` -- был баг: голый `else`).
                if i == 0:
                    self.line(f"if true then  -- {self._exc_name(h.type)}")
                elif is_last:
                    self.line(f"else  -- исключение: {self._exc_name(h.type)}")
                else:
                    self.line(f"elseif true then  -- {self._exc_name(h.type)}")
            else:
                kw = "if" if i == 0 else "elseif"
                self.line(f"{kw} {cond} then  -- {self._exc_name(h.type)}")
            self.push()
            for st in h.body:
                self.s(st)
            self.pop()
        if not has_catchall:
            # Ни один обработчик не совпал -> исключение всплывает (семантика
            # Python). Re-raise с level=0 (без позиционного префикса Lua).
            self.line("else")
            self.line(f"error({err}, 0)")
        self.line("end")  # закрываем цепочку диспетча (if/elseif/else)
        self.pop()
        # elseif-ловля return-sentinel — часть ВНЕШНЕЙ if-цепочки (сibling
        # «if not ok»), поэтому уже на уровне 0.
        self._try_emit_return_sentinel(err, has_return)
        self.line("end")  # закрываем внешнее «if not ok ... elseif ... end»

    def _try_emit_return_sentinel(self, err, has_return):
        """Если в теле try был return -- после pcall эмитим elseif-ловлю
        return-sentinel: return из тела всплыл как sentinel-таблица, делаем
        настоящий return. Во вложенном try re-raise тоже sentinel (иначе
        внешний try его не поймает)."""
        if not has_return:
            return
        # type() -- через _aelc_type: параметр с именем `type` (ALTA:
        # getinfolvl/lvlcha) затеняет builtin, и голый вызов упал бы.
        self.line(f"elseif _aelc_type({err}) == 'table' and {err}.__aelc_ret then")
        self.push()
        if self._in_try_body > 0:
            self.line(f"return {{__aelc_ret = true, value = {err}.value}}")
        else:
            self.line(f"return {err}.value")
        self.pop()

    @staticmethod
    def _is_keyboard_interrupt(handler):
        t = handler.type
        return isinstance(t, ast.Name) and t.id == "KeyboardInterrupt"

    def _exc_match_cond(self, t, etype_var):
        """Lua-условие совпадения типа исключения с обработчиком.
        Возвращает None, если обработчик -- catch-all (ловит любое): bare
        except, except Exception, except BaseException. Для составных имён
        (shutil.SameFileError) сверяем и по последнему компоненту, и по
        полному -- наши ошибки кидаются то как "SameFileError: ...", то как
        "shutil.Error: ..."."""
        if t is None:
            return None
        if isinstance(t, ast.Name):
            if t.id in ("Exception", "BaseException"):
                return None
            return f"{etype_var} == {lua_string(t.id)}"
        if isinstance(t, ast.Attribute):
            full = self._exc_full_name(t)
            return (f"({etype_var} == {lua_string(t.attr)}"
                    f" or {etype_var} == {lua_string(full)})")
        if isinstance(t, ast.Tuple):
            conds = []
            for elt in t.elts:
                c = self._exc_match_cond(elt, etype_var)
                if c is None:
                    return None  # catch-all внутри кортежа -> ловит всё
                conds.append(c)
            if not conds:
                return None
            return "(" + " or ".join(conds) + ")"
        return None  # неизвестная форма типа -> безопасный catch-all

    @staticmethod
    def _exc_full_name(t):
        """Полное составное имя типа для комментария/сравнения: a.b.C -> 'a.b.C'."""
        if isinstance(t, ast.Attribute):
            base = LuaGenerator._exc_full_name(t.value) if isinstance(
                t.value, (ast.Attribute, ast.Name)) else None
            return f"{base}.{t.attr}" if base else t.attr
        if isinstance(t, ast.Name):
            return t.id
        return "exception"

    # --- анализ try-тела ----------------------------------------------------
    @staticmethod
    def _contains_return(node):
        """Есть ли return в поддереве (вложенные def/классы — свой scope,
        их return сюда не thuộcят)."""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.Lambda, ast.ClassDef)):
            return False
        if isinstance(node, ast.Return):
            return True
        return any(LuaGenerator._contains_return(c)
                   for c in ast.iter_child_nodes(node))

    @classmethod
    def _body_has_return(cls, body):
        """Есть ли return в теле try (среди всех вложенных блоков, но не во
        вложенных функциях). Нужно, чтобы решать, эмитить ли ловлю
        return-sentinel после pcall."""
        return any(cls._contains_return(st) for st in body)

    @staticmethod
    def _try_dangling_ctrl(body):
        """True, если в теле try есть break/continue, нацеленный на цикл ВНЕ
        try. Такой break/continue не может перепрыгнуть pcall-замыкание, поэтому
        падаем с понятной ошибкой ещё на конвертации.

        Критерий: break/continue «безопасен», если внутри ЭТОГО try-тела есть
        цикл (for/while), который его содержит. Если такого цикла нет — значит
        break/continue нацелен на внешний цикл (родитель try).
        """
        def walk(node, in_loop, brks):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.Lambda, ast.ClassDef)):
                return  # вложенная функция — свой scope
            if isinstance(node, (ast.For, ast.While)):
                for c in ast.iter_child_nodes(node):
                    walk(c, True, brks)
                return
            if isinstance(node, (ast.Break, ast.Continue)):
                brks.append(in_loop)
                return
            for c in ast.iter_child_nodes(node):
                walk(c, in_loop, brks)

        brks = []
        for st in body:
            walk(st, False, brks)
        # Хотя бы один break/continue без цикла внутри try => нацелен снаружи.
        return any(not ok for ok in brks)

    @staticmethod
    def _exc_name(t):
        # человекочитаемое имя исключения — для комментария в Lua
        if t is None:
            return "любое (bare except)"
        if isinstance(t, ast.Name):
            return t.id
        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name):
            return f"{t.value.id}.{t.attr}"
        if isinstance(t, ast.Tuple):
            return " или ".join(LuaGenerator._exc_name(x) for x in t.elts)
        return "exception"
