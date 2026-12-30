"""Lua-хелперы, встраиваемые в результат (print/input как в Python)."""
from .analysis import (_uses_print, _uses_input, _uses_subscript, _uses_slice,
                       _uses_add, _uses_len, _uses_str, _uses_fstring, _uses_format_spec,
                       _uses_int, _uses_float, _uses_div,
                       _uses_bool, _uses_not, _uses_bool_call, _uses_round, _uses_dict,
                       _uses_for, _uses_setitem,
                       _uses_contains, _uses_open, _uses_str_method,
                       _uses_list_remove, _uses_small_builtins, _uses_list_call,
                       _uses_filter, _uses_exc_dispatch, _uses_try,
                       _imported_modules)


_PYSTR_HELPER = """\
-- repr-стиль: как repr() в Python (кавычки у строк, dict в фигурных скобках)
local function _pyrepr(v)
    local t = type(v)
    if t == "nil" then return "None" end
    if t == "boolean" then return v and "True" or "False" end
    if t == "table" and v.__aelc_none then return "None" end
    if t == "string" then
        if v:find("'", 1, true) and not v:find('"', 1, true) then
            return '"' .. v .. '"'
        end
        return "'" .. v .. "'"
    end
    if t == "table" then
        if v.__is_dict__ then
            local parts = {}
            for _, k in ipairs(v.__order__ or {}) do
                parts[#parts + 1] = _pyrepr(k) .. ": " .. _pyrepr(v[k])
            end
            return "{" .. table.concat(parts, ", ") .. "}"
        end
        local parts = {}
        for i = 1, #v do parts[i] = _pyrepr(v[i]) end
        return "[" .. table.concat(parts, ", ") .. "]"
    end
    return tostring(v)
end

local function _pystr(v)
    local t = type(v)
    if t == "nil" then return "None" end
    if t == "boolean" then return v and "True" or "False" end
    if t == "table" and v.__aelc_none then return "None" end
    if t == "string" then return v end
    if t == "table" then
        if v.__is_dict__ then return _pyrepr(v) end
        local parts = {}
        for i = 1, #v do
            local e = v[i]
            if type(e) == "string" then
                if e:find("'", 1, true) then
                    parts[i] = '"' .. e .. '"'
                else
                    parts[i] = "'" .. e .. "'"
                end
            else
                parts[i] = _pystr(e)
            end
        end
        return "[" .. table.concat(parts, ", ") .. "]"
    end
    return tostring(v)
end"""


_PYPRINT_HELPER = """\
local function _pyprint(...)
    local n = select("#", ...)
    local parts = {}
    for i = 1, n do
        local v = select(i, ...)
        parts[i] = _pystr(v)
    end
    io.write(table.concat(parts, " "), string.char(10))
end"""


_INPUT_HELPER = """\
local function _input(prompt)
    if prompt ~= nil then
        io.write(prompt)
        io.flush()  -- Python input() тоже флешит stdout перед чтением (виден промпт)
    end
    local ln = io.read("*l")
    if ln == nil then
        -- Python input() на исчерпанном stdin кидает EOFError (тегируем --
        -- try_multi сможет выбрать обработчик except EOFError).
        error("EOFError: EOF when reading a line", 0)
    end
    return ln
end"""

_GET_HELPER = """\
local function _get(t, i)
    -- dict: доступ по ключу; отсутствующий ключ -> KeyError (как в Python)
    if type(t) == "table" and t.__is_dict__ then
        local v = t[i]
        if v == _AELC_NONE then return nil end
        if v == nil then error("KeyError: ключ не найден", 0) end
        return v
    end
    if type(t) == "string" then
        -- UTF-8: индекс по символам, а не по байтам
        local arr = {}
        for _, cp in utf8.codes(t) do arr[#arr + 1] = utf8.char(cp) end
        local k = (i < 0) and (#arr + i + 1) or (i + 1)
        if k < 1 or k > #arr then
            error("IndexError: string index out of range", 0)
        end
        return arr[k]
    end
    local k = (i < 0) and (#t + i + 1) or (i + 1)
    if k < 1 or k > #t then
        error("IndexError: list index out of range", 0)
    end
    local v = t[k]
    if v == _AELC_NONE then return nil end
    return v
end"""

_FILE_HELPER = """\
-- _file_open(name, mode) — Python-совместимый open():
--   режим по умолчанию 'r'; Python-режимы r/w/a/x транслируются в io.open;
--   неизвестный режим -> понятная ошибка; encoding игнорируется (Lua 5.4 = UTF-8).
-- Файл оборачивается в таблицу-методы: read/readline/readlines/write/close.
local function _file_open(name, mode)
    -- [RC-5] Детерминированная сборка «осиротевших» хендлов перед открытием
    -- файла: CPython закрывает хендл функции сразу при её выходе (счётчик
    -- ссылок), а финализаторы (__gc -> fclose) у Lua срабатывают в
    -- недетерминированный момент. Victors/infopla в ALTA открывают файлы без
    -- close() -- без явного collectgarbage() они копят fd до следующего
    -- цикла GC (исчерпание fd в долгой сессии). Здесь это даёт паритет с
    -- CPython: перед новым open все недостижимые хендлы закрыты (и их буферы,
    -- если бы они были, сброшены на диск).
    collectgarbage()
    mode = mode or "r"
    local modes = {
        r = "r", w = "w", a = "a", x = "w",
        rb = "r", wb = "w", ab = "a", xb = "w",
    }
    local lm = modes[mode]
    if not lm then
        error("ValueError: неизвестный режим файла '" .. tostring(mode) .. "'", 0)
    end
    -- Режим 'x' (Python): создание исключительно -- FileExistsError, если файл
    -- уже есть. В Lua нет O_EXCL, эмулируем предварительным открытием на чтение.
    if mode == "x" or mode == "xb" then
        local probe = io.open(name, "r")
        if probe then
            probe:close()
            error("FileExistsError: [Errno 17] File exists: '" .. tostring(name) .. "'", 0)
        end
    end
    local f, err = io.open(name, lm)
    if not f then
        -- Python open() кидает ТИПИЗИРОВАННЫЕ исключения (FileNotFoundError и
        -- др.), а Lua даёт лишь "<имя файла>: <strerror>". Без тега типа
        -- try_multi не сможет выбрать обработчик -- маппим известный strerror
        -- в тип Python-исключения. Lua не зовёт setlocale, поэтому strerror
        -- всегда английский (C-локаль) -- сверка стабильна на любой системе.
        local msg = tostring(err)
        local prefix = tostring(name) .. ": "
        local reason = (msg:sub(1, #prefix) == prefix)
            and msg:sub(#prefix + 1) or msg
        local errno_map = {
            ["No such file or directory"] = "FileNotFoundError: [Errno 2]",
            ["Permission denied"]         = "PermissionError: [Errno 13]",
            ["Is a directory"]            = "IsADirectoryError: [Errno 21]",
            ["File exists"]               = "FileExistsError: [Errno 17]",
            ["Not a directory"]           = "NotADirectoryError: [Errno 20]",
        }
        local head = errno_map[reason]
        if head then
            error(head .. " " .. reason .. ": '" .. tostring(name) .. "'", 0)
        end
        -- Неизвестный errno -- кидаем с тегом OSError (ловится try/except).
        error("OSError: " .. msg, 0)
    end
    -- [RC-5] Небуферизованная ЗАПИСЬ: каждый write() сразу виден на диске.
    -- Без этого «осиротевший» write-хендл (deleteplalvl не закрывает его --
    -- в Python-исходнике так же, но CPython закрывает по счётчику ссылок при
    -- выходе из функции, а Lua -- по GC) приводил к тому, что следующий
    -- читатель того же файла видел усечённый/пустой файл, а буфер потом
    -- «воскрешался» финализатором GC (порча данных + краш rebal:
    -- deleteplalvl -> addvict видит пустой файл). Для режимов чтения
    -- буферизация сохранена -- readlines() остаётся быстрым (setvbuf("no")
    -- замедлил бы и чтение).
    if lm == "w" or lm == "a" then
        local ok, serr = f:setvbuf("no")
        if ok == nil then
            error("OSError: не удалось отключить буферизацию файла: "
                  .. tostring(serr), 0)
        end
    end
    local o = {}
    local closed = false
    -- Universal newlines Python: в ТЕКСТОВОМ режиме \\r\\n и одиночный \\r
    -- читаются как \\n. io.open у Lua читает байты как есть -- без этой
    -- нормализации CRLF-файлы (созданные в Windows) ломают попострочное
    -- сравнение (баг translation() в ALTA: строки с \\r на хвосте никогда
    -- не совпадают с текстом). Бинарный режим ('rb' и пр.) -- без конверсии.
    local is_text = not (mode == "rb" or mode == "wb"
                         or mode == "ab" or mode == "xb")
    local function to_lf(s)
        if not is_text or type(s) ~= "string" then return s end
        -- скобки вокруг цепочки gsub: без них вернулось бы 2 значения (строка+count)
        return (s:gsub("\\r\\n", "\\n"):gsub("\\r", "\\n"))
    end
    -- Python: при операциях над закрытым файлом кидает ValueError (тегируем --
    -- чтобы try_multi мог выбрать обработчик); сам close() ИДЕМПОТЕНТЕН
    -- (повторный вызов -- no-op; в ALTA есть двойные file.close()).
    -- У Lua нативная ошибка "attempt to use a closed file" без тега --
    -- эмулируем Python-семантику явно.
    local function require_open()
        if closed then
            error("ValueError: I/O operation on closed file", 0)
        end
    end
    o.read = function(self, n)
        require_open()
        if n == nil then return to_lf(f:read("*a")) end
        -- Lua read() принимает ЧИСЛО (count символов) или ФОРМАТ-строку ("*a");
        -- передаём как есть — и то и другое работает (n считается ПО БАЙТАМ до
        -- нормализации; Python в тексте считает символы ПОСЛЕ -- редкий edge)
        return to_lf(f:read(n))
    end
    o.readline = function(self)
        require_open()
        -- '*L' (заглавная) сохраняет '\\n' — ровно как Python readline();
        -- '*l' (строчная) его отбрасывает и не совпала бы с Python
        local ln = f:read("*L")
        if ln == nil then return "" end  -- EOF -> пустая строка, как Python
        return to_lf(ln)
    end
    o.readlines = function(self)
        require_open()
        local res, ln = {}, f:read("*L")
        while ln do res[#res + 1] = to_lf(ln); ln = f:read("*L") end
        return res
    end
    o.write = function(self, s)
        require_open()
        return f:write(tostring(s)) and 1 or error("IOError: запись не удалась", 0)
    end
    o.close = function(self)
        if closed then return nil end  -- идемпотентный close, как Python
        closed = true
        return f:close()
    end
    return o
end"""

def _case_tables():
    """Генерирует Lua-таблицы соответствия регистра (кодпоинт -> кодпоинт).

    Покрывает ASCII, Latin-1 Supplement / Latin Extended-A и кириллицу —
    этого хватает для Python-совместимого lower()/upper()/capitalize()
    с юникод-текстом (Lua 5.4 сам по себе регистр трогает только ASCII).
    Таблицы вычисляются из UnicodeData Python ВРЕМЯ КОНВЕРТАЦИИ, поэтому
    в runtime.py исходник компактный, а большая таблица появляется только
    в сгенерированном .lua (и только если в коде есть строковые методы).
    """
    lower, upper = {}, {}
    for a, b in ((0, 128), (0xC0, 0x2AF), (0x400, 0x500)):
        for cp in range(a, b):
            ch = chr(cp)
            lo = ch.lower()
            if lo != ch and len(lo) == 1:
                lower[cp] = ord(lo)
            up = ch.upper()
            if up != ch and len(up) == 1:
                upper[cp] = ord(up)

    def fmt(m):
        return "{" + ",".join("[%d]=%d" % (k, v)
                               for k, v in sorted(m.items())) + "}"

    return fmt(lower), fmt(upper)


_LOWER_MAP_LUA, _UPPER_MAP_LUA = _case_tables()

_STR_HELPER = """\
-- === Строковые методы Python (UTF-8-корректные) ===
-- Lua 5.4 :lower()/:upper() трогает только ASCII; здесь таблицы регистра
-- (сгенерированы из Python-UnicodeData) дают полный Python-совместимый
-- lower()/upper()/capitalize() для юникода (в т.ч. кириллицы).
local _LOWER_MAP = __LOWER_MAP__
local _UPPER_MAP = __UPPER_MAP__

local function _uni_map(s, map)
    local out = {}
    for _, cp in utf8.codes(s) do
        local m = map[cp]
        out[#out + 1] = m and utf8.char(m) or utf8.char(cp)
    end
    return table.concat(out)
end

local function _str_lower(s) return _uni_map(s, _LOWER_MAP) end
local function _str_upper(s) return _uni_map(s, _UPPER_MAP) end

-- split(sep): литеральный разделитель; split() — по пробелам (пустые
-- отбрасываются); split("") — ValueError, как в Python.
local function _str_split(s, sep)
    if sep == nil then
        local res = {}
        for w in s:gmatch("%S+") do res[#res + 1] = w end
        return res
    end
    if sep == "" then
        error("ValueError: empty separator", 0)  -- как в Python
    end
    local res, pos = {}, 1
    while true do
        local i = s:find(sep, pos, true)
        if not i then
            res[#res + 1] = s:sub(pos)
            break
        end
        res[#res + 1] = s:sub(pos, i - 1)
        pos = i + #sep
    end
    return res
end

local function _make_char_set(chars)
    local set = {}
    for _, cp in utf8.codes(chars) do set[cp] = true end
    return set
end

local function _str_lstrip(s, chars)
    if chars == nil then
        local r = s:gsub("^%s+", "")
        return r
    end
    local set = _make_char_set(chars)
    local res, skipping = {}, true
    for _, cp in utf8.codes(s) do
        local ch = utf8.char(cp)
        if skipping and set[cp] then
            -- пропускаем ведущий символ из набора
        else
            skipping = false
            res[#res + 1] = ch
        end
    end
    return table.concat(res)
end

local function _str_rstrip(s, chars)
    if chars == nil then
        local r = s:gsub("%s+$", "")
        return r
    end
    local set = _make_char_set(chars)
    local arr = {}
    for _, cp in utf8.codes(s) do arr[#arr + 1] = cp end
    local n = #arr
    while n >= 1 and set[arr[n]] do n = n - 1 end
    local out = {}
    for i = 1, n do out[#out + 1] = utf8.char(arr[i]) end
    return table.concat(out)
end

local function _str_strip(s, chars)
    return _str_rstrip(_str_lstrip(s, chars), chars)
end

-- replace(old, new): литеральная замена всех вхождений (как Python).
-- Пустой old вставляет new между символами (фишка Python "abc".replace("",X)).
local function _str_replace(s, old, new)
    if old == "" then
        local out = { new }
        for _, cp in utf8.codes(s) do
            out[#out + 1] = utf8.char(cp)
            out[#out + 1] = new
        end
        return table.concat(out)
    end
    local res, pos = {}, 1
    while true do
        local i, j = s:find(old, pos, true)
        if not i then
            res[#res + 1] = s:sub(pos)
            break
        end
        res[#res + 1] = s:sub(pos, i - 1) .. new
        pos = j + 1
    end
    return table.concat(res)
end

-- startswith/endswith: байтовое сравнение корректно для UTF-8 (символы
-- не делят байты), поэтому #s/#pfx — в байтах.
local function _str_startswith(s, pfx)
    return s:sub(1, #pfx) == pfx
end

local function _str_endswith(s, suf)
    return #s >= #suf and s:sub(#s - #suf + 1) == suf
end

local function _str_count(s, sub)
    if sub == "" then return utf8.len(s) + 1 end
    local cnt, pos = 0, 1
    while true do
        local i = s:find(sub, pos, true)
        if not i then break end
        cnt = cnt + 1
        pos = i + #sub
    end
    return cnt
end

-- find: Python-стиль — 0-based индекс или -1 (Lua 1-based, поэтому -1).
local function _str_find(s, sub)
    local i = s:find(sub, 1, true)
    if not i then return -1 end
    return i - 1
end

local function _str_splitlines(s)
    if s == "" then return {} end
    local norm = (s:gsub("\\r\\n", "\\n"):gsub("\\r", "\\n"))
    local parts = _str_split(norm, "\\n")
    if norm:sub(-1) == "\\n" then table.remove(parts) end
    return parts
end

local function _str_capitalize(s)
    if s == "" then return "" end
    local out, first = {}, true
    for _, cp in utf8.codes(s) do
        local ch = utf8.char(cp)
        if first then
            local m = _UPPER_MAP[cp]
            out[#out + 1] = m and utf8.char(m) or ch
            first = false
        else
            local m = _LOWER_MAP[cp]
            out[#out + 1] = m and utf8.char(m) or ch
        end
    end
    return table.concat(out)
end

-- sep.join(list): разделитель — получатель вызова.
-- Python: str.join() принимает ЛЮБОЙ итерируемый объект (список, строку, итератор).
-- table.concat требует таблицу, поэтому для строки итерируем по символам (UTF-8).
local function _str_join(sep, list)
    if type(list) == "string" then
        local chars = {}
        local i = 1
        while i <= #list do
            local b = list:byte(i)
            local len = 1
            if b >= 0xF0 then len = 4
            elseif b >= 0xE0 then len = 3
            elseif b >= 0xC0 then len = 2
            end
            chars[#chars+1] = list:sub(i, i + len - 1)
            i = i + len
        end
        return table.concat(chars, sep)
    end
    return table.concat(list, sep)
end
"""

_STR_HELPER = (_STR_HELPER
               .replace("__LOWER_MAP__", _LOWER_MAP_LUA)
               .replace("__UPPER_MAP__", _UPPER_MAP_LUA))

_LIST_HELPER = """\
-- list.remove(x): удалить ПЕРВОЕ вхождение значения x (не по индексу!);
-- если нет — ValueError, как в Python. (list.append -> table.insert.)
local function _list_remove(t, v)
    for i = 1, #t do
        if t[i] == v then
            table.remove(t, i)
            return
        end
    end
    error("ValueError: list.remove(x): x not in list", 0)
end"""

_HAS_HELPER = """\
-- _has(t, item): проверка вхождения (оператор in / not in).
-- dict -> по ключу (None-значение тоже «присутствует»: sentinel ≠ nil)
-- список -> линейный поиск; строка -> подстрока (plain find)
local function _has(t, item)
    if type(t) == "table" then
        if t.__is_dict__ then
            if item == nil then return false end
            return t[item] ~= nil
        end
        for i = 1, #t do
            if t[i] == item then return true end
        end
        return false
    end
    if type(t) == "string" then
        if type(item) ~= "string" then return false end
        return t:find(item, 1, true) ~= nil
    end
    error("TypeError: argument of type '" .. type(t) .. "' is not iterable", 0)
end"""

_SET_HELPER = """\
-- _set(t, i, v): запись по индексу/ключу.
-- dict: по ключу + порядок вставки (__order__); None хранится sentinel-ом.
-- список: 0-based сдвиг (Python-индексы) + проверка границ.
local function _set(t, i, v)
    if type(t) == "table" and t.__is_dict__ then
        if t[i] == nil and t.__order__ then
            t.__order__[#t.__order__ + 1] = i
        end
        if v == nil then v = _AELC_NONE end
        t[i] = v
    else
        local k = (i < 0) and (#t + i + 1) or (i + 1)
        if k < 1 or k > #t then
            error("IndexError: list assignment index out of range", 0)
        end
        t[k] = v
    end
end"""

_ITER_HELPER = """\
-- _iter(d) — для итерации: dict -> ключи (в порядке вставки), иначе сам объект.
-- Подключается ПОСЛЕ _DICT_HELPER, чтобы _dict_keys уже была видна как upvalue.
local function _iter(d)
    if type(d) == "table" and d.__is_dict__ then
        return _dict_keys(d)
    end
    if type(d) == "string" then
        -- [RC-2] Python итерирует строку по СИМВОЛАМ (кодоpoint'ам), а
        -- ipairs(string) в Lua молча даёт ничего (тело цикла 0 раз) --
        -- `for ch in "abc"` был бы тихим расхождением. Режем на UTF-8
        -- символы (кириллица = 1 символ). Для битого UTF-8 (бинарные
        -- данные) -- посимвольный байтовый фолбэк, чтобы не падать.
        local out = {}
        local ok = pcall(function()
            for _, cp in utf8.codes(d) do out[#out + 1] = utf8.char(cp) end
        end)
        if not ok then
            out = {}
            for i = 1, #d do out[i] = d:sub(i, i) end
        end
        return out
    end
    return d
end"""

_DICT_HELPER = """\
-- Sentinel для None как значения dict (Lua не хранит nil в таблице —
-- ключ «исчез» бы). Определяется до всех, кто его читает.
_AELC_NONE = {__aelc_none = true}

-- _aelc_none(v): nil -> sentinel. Любой выражение-значение dict, давшее
-- None (литерал или переменная), становится «существующим» ключом.
local function _aelc_none(v)
    if v == nil then return _AELC_NONE end
    return v
end

-- Хелперы для dict: .keys(), .values(), .items(), .get().
-- Порядок ключей = порядок вставки (как dict в Python 3.7+), через __order__.
local function _dict_keys(d)
    local keys = {}
    if d.__order__ then
        for _, k in ipairs(d.__order__) do keys[#keys + 1] = k end
        return keys
    end
    for k in pairs(d) do
        if k ~= "__is_dict__" and k ~= "__order__" then keys[#keys + 1] = k end
    end
    return keys
end
local function _dict_values(d)
    local vals = {}
    if d.__order__ then
        for _, k in ipairs(d.__order__) do vals[#vals + 1] = d[k] end
        return vals
    end
    for k, v in pairs(d) do
        if k ~= "__is_dict__" and k ~= "__order__" then vals[#vals + 1] = v end
    end
    return vals
end
local function _dict_items(d)
    local items = {}
    if d.__order__ then
        for _, k in ipairs(d.__order__) do items[#items + 1] = {k, d[k]} end
        return items
    end
    for k, v in pairs(d) do
        if k ~= "__is_dict__" and k ~= "__order__" then
            items[#items + 1] = {k, v}
        end
    end
    return items
end
local function _dict_get(d, key, default)
    local v = d[key]
    if v == nil then return default end
    if v == _AELC_NONE then return nil end
    return v
end"""

_SLICE_HELPER = """\
local function _slice(t, i, j, k)
    -- срез dict: в Python -> TypeError (slice неhashable)
    if type(t) == "table" and t.__is_dict__ then
        error("TypeError: unhashable type: 'slice'", 0)
    end
    local isstr = type(t) == "string"
    if isstr then
        -- UTF-8: режем по символам, а не по байтам
        local arr = {}
        for _, cp in utf8.codes(t) do arr[#arr + 1] = utf8.char(cp) end
        t = arr
    end
    local n = #t
    if k == nil then k = 1 end
    if k == 0 then error("slice step cannot be zero") end
    if k > 0 then
        if i == nil then
            i = 0
        else
            if i < 0 then
                i = i + n
                if i < 0 then i = 0 end
            elseif i > n then
                i = n
            end
        end
        if j == nil then
            j = n
        else
            if j < 0 then
                j = j + n
                if j < 0 then j = 0 end
            elseif j > n then
                j = n
            end
        end
        local parts = {}
        for idx = i, j - 1, k do
            parts[#parts + 1] = t[idx + 1]
        end
        return isstr and table.concat(parts) or parts
    else
        if i == nil then
            i = n - 1
        else
            if i < 0 then
                i = i + n
                if i < -1 then i = -1 end
            elseif i > n - 1 then
                i = n - 1
            end
        end
        if j == nil then
            j = -1
        else
            if j < 0 then
                j = j + n
            end
            if j > n - 1 then
                j = n - 1
            end
        end
        local parts = {}
        for idx = i, j + 1, k do
            parts[#parts + 1] = t[idx + 1]
        end
        return isstr and table.concat(parts) or parts
    end
end"""


_ADD_HELPER = """\
local function _add(a, b)
    local ta, tb = type(a), type(b)
    if ta == "string" and tb == "string" then return a .. b end
    if ta == "number" and tb == "number" then return a + b end
    if ta == "table" and tb == "table" then
        local r = {}
        for i = 1, #a do r[#r + 1] = a[i] end
        for i = 1, #b do r[#r + 1] = b[i] end
        return r
    end
    error("unsupported operand type(s) for +: '" .. ta .. "' and '" .. tb .. "'")
end"""


_PYINT_HELPER = """\
local function _pyint(v)
    local n = tonumber(v)          -- int("42") и int(3.9)
    if n == nil then
        -- int("abc") / int("") в Python кидает ValueError -- эмулируем
        -- (иначе nil < 0 дал бы нативную Lua-ошибку без тега типа).
        error("ValueError: invalid literal for int()", 0)
    end
    if n < 0 then
        return -math.floor(-n)     -- усечение к нулю: int(-3.9) == -3
    end
    return math.floor(n)
end"""

_PYFLOAT_HELPER = """\
local function _pyfloat(v)
    local n
    if type(v) == "boolean" then
        n = v and 1.0 or 0.0      -- float(True) == 1.0, как в Python
    else
        n = tonumber(v)           -- float("42"), float(3.9)
    end
    if n == nil then
        -- float("abc") в Python кидает ValueError -- эмулируем (nil дальше
        -- дал бы нативную Lua-ошибку без тега типа).
        error("ValueError: could not convert string to float", 0)
    end
    -- РЕГРЕСС ALTA (top): в Lua 5.4 tonumber("3262") возвращает ЦЕЛОЕ 3262
    -- (tostring -> "3262"), а Python float("3262") == 3262.0 (str ->
    -- "3262.0"). Приводим к float-подвиду: integer + 0.0 -> float.
    if math.type(n) == "integer" then
        n = n + 0.0
    end
    return n
end"""

_DIV_HELPER = """\
local function _idiv(a, b)
    if b == 0 then error("ZeroDivisionError: integer division or modulo by zero", 0) end
    return math.floor(a / b)
end
local function _fdiv(a, b)
    if b == 0 then error("ZeroDivisionError: division by zero", 0) end
    return a / b
end
local function _imod(a, b)
    if b == 0 then error("ZeroDivisionError: integer division or modulo by zero", 0) end
    return a % b
end"""

_BOOL_HELPER = """\
-- Python truthiness: ложь = nil, false, 0, 0.0, "", пустая таблица
local function _pytruthy(v)
    if v == nil or v == false then return false end
    if type(v) == "number" then return v ~= 0 end
    if type(v) == "string" then return #v > 0 end
    if type(v) == "table" then
        if v.__aelc_none then return false end  -- None ложен, как в Python
        -- dict: ключи лежат в __order__/__map, а не в #v/next(v)
        if v.__is_dict__ then
            if v.__order__ then return #v.__order__ > 0 end
            return false
        end
        return #v > 0 or next(v) ~= nil
    end
    return true  -- function, userdata и т.д. всегда truthy
end
local function _pyand(a, b)
    if _pytruthy(a) then return b else return a end
end
local function _pyor(a, b)
    if _pytruthy(a) then return a else return b end
end"""

_ROUND_HELPER = """\
-- round(x[, ndigits]): Python-семантика «banker's rounding» (round-half-even).
-- 0.5 -> 0, 1.5 -> 2, 2.5 -> 2, 3.5 -> 4 (Lua math.floor дал бы 0,2,2,4).
-- [RC-1] Тип результата -- как в Python:
--   round(x)    -> int (round(2.0) == 2, не 2.0);
--   round(x, n) -> тот же тип, что и x: int остаётся int
--                  (round(1234, -2) == 1200), float остаётся float
--                  (round(1000.6, 0) == 1001.0, не 1001) -- иначе str()
--                  и print дают разный текст ("1001" vs "1001.0").
local function _pyround(v, ndigits)
    local nd = ndigits or 0
    local pow = 10 ^ nd
    local scaled = v * pow
    local fl = math.floor(scaled)
    local fr = scaled - fl
    if fr > 0.5 then
        fl = fl + 1
    elseif fr == 0.5 then
        if fl % 2 ~= 0 then fl = fl + 1 end
    end
    local r = fl / pow
    if ndigits == nil then
        -- round(x) без ndigits -> int (math.tointeger: если значение точно
        -- representable в int64; иначе остаётся float -- у Python round
        -- для гигантских значений отдаёт int, здесь limitation int64).
        return math.tointeger(r) or r
    end
    if math.type(v) == "integer" then
        -- round(int, n) -> int (Python сохраняет тип аргумента)
        return math.tointeger(r) or r
    end
    -- round(float, n) -> float (r уже float: fl / pow)
    return r
end"""

_BOOL_CALL_HELPER = """\
-- bool(x): Python-truthiness как булево значение. nil -> false.
local function _pybool(v)
    if v == nil then return false end
    if _pytruthy then return _pytruthy(v) end
    if type(v) == "number" then return v ~= 0 end
    if type(v) == "string" then return #v > 0 end
    if type(v) == "table" then return #v > 0 or next(v) ~= nil end
    return true
end"""

_AELC_TYPE_HELPER = """\
-- _aelc_type: затенение-устойчивый type(). Пользовательский код может иметь
-- переменную/параметр с именем `type` (в ALTA `type` -- параметр
-- getinfolvl/lvlcha) -- внутри такой функции голый `type` превращается в
-- локальную строку, и sentinel-elseif механизма try падает с "attempt to
-- call a string value". Алиас захвачен в прамбуле при загрузке файла, где
-- пользовательских локалов ещё нет.
local _aelc_type = type"""

_PY_EXC_HELPER = """\
-- _py_exc_type: имя типа исключения из ошибки pcall (основа try_multi).
-- Наши ошибки (shim/builtin) кидаются в формате "TypeName: message" — извлекаем
-- TypeName регуляркой. Для нативных Lua-ошибок (без такого префикса) и
-- не-строк (return-sentinel — это таблица) возвращаем nil.
local function _py_exc_type(err)
    if type(err) ~= "string" then return nil end
    -- Захватываем имя типа до первого двоеточия (в т.ч. составное вроде
    -- "shutil.Error"); для сообщений без такого префикса — nil.
    return err:match("^([%a_][%w_.]*):")
end"""

_PY_SMALL_HELPER = """\
-- «мелкие» builtin'ы: abs/min/max/sum/sorted с Python-семантикой.
-- Числа, пришедшие из Python как float с целым значением (3.0), при выводе
-- приводятся к int (print(3.0) в Python — это «3», а не «3.0").
-- sum принимает только числа (Python 3.12 кидает TypeError на строках).
-- Порядок хелперов важен: _py_cmp -> _py_minmax -> _pymin/_pymax -> _pysum/_pysorted.

-- abs(x) -> |x|. Тип результата = тип аргумента (abs(-3.0) -> float 3.0,
-- как в Python); знак теряется для -0.0 (Lua печатает 0, как Python).
local function _pyabs(v)
    return math.abs(v)
end

-- _py_cmp(a, b): «естественный» порядок Python (числа и строки).
-- Число всегда «меньше» строки (Python 3 бросил бы TypeError; здесь такой
-- сравнимо-странный код вне рамок конвертера). NaN всегда «больше».
local function _py_cmp(a, b)
    local ta, tb = type(a), type(b)
    if ta == "number" and tb == "number" then
        if a ~= a then return false end      -- NaN > x
        if b ~= b then return true end       -- x > NaN
        return a < b
    end
    if ta == "string" and tb == "string" then
        return a < b
    end
    if ta == "number" then return true end   -- число < строка
    if tb == "number" then return false end
    error("'<' not supported between '" .. ta .. "' and '" .. tb .. "'", 0)
end

-- min/max: единый обход candidates (Python-семантика: при равенстве
-- возвращается ПЕРВЫЙ из равных, поэтому обновляем только на строгом cmp).
local function _py_minmax(cands, cmp)
    if type(cands) ~= "table" or #cands == 0 then
        error("ValueError: min() arg is an empty sequence", 0)
    end
    local best = cands[1]
    for i = 2, #cands do
        if cmp(cands[i], best) then best = cands[i] end
    end
    return best
end

-- min(...): один аргумент-список ИЛИ несколько скалярных аргументов.
-- _pymin([3,1,2]) -> 1;  _pymin(5, 3) -> 3.
-- Одиночный НЕ-список аргумент (_pymin(5)) -> ошибка «not iterable»,
-- как в Python (min(5) кидает TypeError: 'int' object is not iterable).
local function _pymin(...)
    local n = select("#", ...)
    if n == 0 then error("TypeError: min expected at least 1 argument", 0) end
    local first = select(1, ...)
    local cands
    if n == 1 then
        if type(first) ~= "table" then
            error("TypeError: '" .. type(first) .. "' object is not iterable", 0)
        end
        cands = first
    else
        cands = {}
        for i = 1, n do cands[i] = select(i, ...) end
    end
    return _py_minmax(cands, _py_cmp)
end

local function _pymax(...)
    local n = select("#", ...)
    if n == 0 then error("TypeError: max expected at least 1 argument", 0) end
    local first = select(1, ...)
    local cands
    if n == 1 then
        if type(first) ~= "table" then
            error("TypeError: '" .. type(first) .. "' object is not iterable", 0)
        end
        cands = first
    else
        cands = {}
        for i = 1, n do cands[i] = select(i, ...) end
    end
    return _py_minmax(cands, function(x, y) return _py_cmp(y, x) end)
end

-- sum(iterable[, start]): только числа (Python 3.12 sum(["a"]) кидает
-- TypeError). Тип результата = тип элементов/start: sum([1,2]) -> int 6,
-- sum([1.0,2.0]) -> float 3.0, sum([]) -> int 0. В Lua 1+2=3 (int),
-- 1.0+2.0=3.0 (float) — нативно совпадает с Python, нормализация не нужна.
local function _pysum(it, start)
    local acc = start or 0
    if type(acc) ~= "number" then
        error("TypeError: sum() can only concatenate numbers", 0)
    end
    if it == nil then error("TypeError: 'NoneType' object is not iterable", 0) end
    if type(it) ~= "table" then
        error("TypeError: sum() can't sum " .. type(it), 0)
    end
    for i = 1, #it do
        local x = it[i]
        if type(x) ~= "number" then
            error("TypeError: unsupported operand type(s) for +: 'int' and '" ..
                  type(x) .. "'", 0)
        end
        acc = acc + x
    end
    return acc
end

-- sorted(iterable, key, reverse): стабильная сортировка (Python Timsort на
-- списках стабильна; tie-break по исходному индексу даёт то же самое).
-- key — функция ключа (nil -> идентичность); reverse — true -> по убыванию.
-- Равные по ключу элементы при reverse НЕ переворачиваются (стабильность,
-- как в Python). Работает со списками чисел и строк.
local function _pysorted(it, key, reverse)
    if type(it) ~= "table" then
        error("TypeError: 'sorted' requires iterable, got " .. type(it), 0)
    end
    if #it == 0 then return {} end
    if key == nil then key = function(x) return x end end
    local pairs_t = {}
    for i = 1, #it do pairs_t[i] = { it[i], key(it[i]), i } end
    table.sort(pairs_t, function(a, b)
        local ka, kb = a[2], b[2]
        if reverse then
            if _py_cmp(kb, ka) then return true end
            if _py_cmp(ka, kb) then return false end
        else
            if _py_cmp(ka, kb) then return true end
            if _py_cmp(kb, ka) then return false end
        end
        return a[3] < b[3]   -- ключи равны: стабильность по исходному индексу
    end)
    local res = {}
    for i = 1, #pairs_t do res[i] = pairs_t[i][1] end
    return res
end"""

_LIST_CONSTR_HELPER = """\
-- list(x): новый список из итерируемого x (копия — как в Python list([1,2])
-- создаёт новый список, а не ссылку). Строка раскладывается по UTF-8 символам
-- (list("аб") -> ["а","б"], а не по байтам). dict -> ключи в порядке вставки.
-- list() -> [] генератор обрабатывает отдельно (хелпер не нужен).
local function _pylist(x)
    if x == nil then
        error("TypeError: 'NoneType' object is not iterable", 0)
    end
    local res = {}
    if type(x) == "string" then
        local i, n = 1, #x
        while i <= n do
            local b = string.byte(x, i)
            local w = (b >= 0xF0) and 4 or (b >= 0xE0) and 3
                      or (b >= 0xC0) and 2 or 1
            res[#res + 1] = string.sub(x, i, i + w - 1)
            i = i + w
        end
        return res
    end
    if type(x) == "table" then
        if x.__is_dict__ then          -- list(dict) -> ключи (порядок вставки)
            local order = x.__order__ or {}
            for i = 1, #order do res[#res + 1] = order[i] end
            return res
        end
        for i = 1, #x do res[#res + 1] = x[i] end   -- список/кортеж -> копия
        return res
    end
    error("TypeError: '" .. type(x) .. "' object is not iterable", 0)
end"""


_FILTER_HELPER = """\
-- filter(func, it): список элементов it, для которых func(elem) истинно.
-- func=None -> фильтр по истинности самого элемента (filter(None, it)).
-- Возвращает список (жадно), а не ленивый итератор: для типового
-- использования (list(filter(...)), for x in filter(...), x = filter(...))
-- результат тот же. Самодостаточен — не зависит от других хелперов.
local function _pyfilter(func, it)
    local function truthy(v)
        if v == nil or v == false then return false end
        if v == 0 or v == "" then return false end
        if type(v) == "table" then
            if v.__is_dict__ then
                local order = v.__order__ or {}
                return #order > 0
            end
            return #v > 0
        end
        return true
    end
    local res = {}
    local function add(v)
        local keep
        if func == nil then keep = truthy(v) else keep = truthy(func(v)) end
        if keep then res[#res + 1] = v end
    end
    if it == nil then
        error("TypeError: 'NoneType' object is not iterable", 0)
    elseif type(it) == "string" then
        local i, n = 1, #it
        while i <= n do
            local b = string.byte(it, i)
            local w = (b >= 0xF0) and 4 or (b >= 0xE0) and 3
                      or (b >= 0xC0) and 2 or 1
            add(string.sub(it, i, i + w - 1))
            i = i + w
        end
    elseif type(it) == "table" then
        if it.__is_dict__ then
            local order = it.__order__ or {}
            for i = 1, #order do add(order[i]) end
        else
            for i = 1, #it do add(it[i]) end
        end
    else
        error("TypeError: '" .. type(it) .. "' object is not iterable", 0)
    end
    return res
end"""

_LEN_HELPER = """\
local function _len(t)
    if type(t) == "string" then
        return utf8.len(t)   -- длина в символах (UTF-8), а не в байтах
    end
    if type(t) == "table" and t.__is_dict__ then
        if t.__order__ then return #t.__order__ end
        local n = 0
        for k in pairs(t) do
            if k ~= "__is_dict__" and k ~= "__order__" then n = n + 1 end
        end
        return n
    end
    return #t
end"""


_PY_MATH = """\
-- shim Python-модуля math: Python-совместимые функции поверх нативного Lua math
_py_math = {
    pi = math.pi,
    e = math.exp(1),
    inf = math.huge,
    floor = function(x) return math.floor(x) end,
    ceil = function(x) return math.ceil(x) end,
    sqrt = function(x) return math.sqrt(x) end,
    pow = function(x, y) return x ^ y end,
}"""

_PY_SYS = """\
-- shim Python-модуля sys: exit/stderr/stdout поверх нативного Lua
_py_sys = {
    exit = function(code) os.exit(code or 0) end,
    stderr = io.stderr,
    stdout = io.stdout,
}"""

_PY_RANDOM = """\
-- shim Python-модуля random: RNG поверх нативного Lua math.random.
-- Lua 5.4 авто-сидится (разные последовательности между запусками), поэтому
-- явный seed не нужен. Семантика границ сверена с Python:
--   randint(a, b)   — [a, b] ВКЛЮЧИТЕЛЬНО (math.random(a, b) так же);
--   randrange(a, b) — [a, b) ИСКЛЮЧАЯ верх (math.random(a, b - 1));
--   random()        — float [0, 1);  choice(seq) — случайный элемент.
-- getrandbits/uniform/shuffle/sample и т.п. вне рамок «от скуки»-конвертера.
_py_random = {
    randint = function(a, b) return math.random(a, b) end,
    random = function() return math.random() end,
    seed = function(x) math.randomseed(x) end,
    choice = function(seq) return seq[math.random(#seq)] end,
    randrange = function(start, stop)
        if stop == nil then return math.random(0, start - 1) end
        return math.random(start, stop - 1)
    end,
}"""

_PY_COLORAMA = """\
-- shim Python-модуля colorama: ANSI-цвета терминала.
-- ESC-байт берём через string.char(27), чтобы не зависеть от экранирования.
-- Значения совпадают с colorama.Fore / colorama.Style (сверено с установкой).
-- На Linux/macOS ANSI-коды работают нативно, colorama.init() не нужен;
-- на Windows потребовался бы init() -- вне рамок «от скуки»-конвертера.
-- Только Fore (все 17 оттенков) + Style.RESET_ALL; Back не включён.
_py_colorama = (function()
    local e = string.char(27)
    return {
        Fore = {
            BLACK = e .. "[30m",
            RED = e .. "[31m",
            GREEN = e .. "[32m",
            YELLOW = e .. "[33m",
            BLUE = e .. "[34m",
            MAGENTA = e .. "[35m",
            CYAN = e .. "[36m",
            WHITE = e .. "[37m",
            RESET = e .. "[39m",
            LIGHTBLACK_EX = e .. "[90m",
            LIGHTRED_EX = e .. "[91m",
            LIGHTGREEN_EX = e .. "[92m",
            LIGHTYELLOW_EX = e .. "[93m",
            LIGHTBLUE_EX = e .. "[94m",
            LIGHTMAGENTA_EX = e .. "[95m",
            LIGHTCYAN_EX = e .. "[96m",
            LIGHTWHITE_EX = e .. "[97m",
        },
        Style = {
            RESET_ALL = e .. "[0m",
        },
    }
end)()"""

# Raw-строка (r"""): внутри Lua-литералы с \n и \\ должны дожить до .lua-файла
# как есть (иначе Python съел бы экранирование раньше Lua).
_PY_OS = r"""
-- shim Python-модуля os: системные/файловые операции.
-- Реализация: нативный Lua (os.remove/os.rename/os.execute) + системные утилиты
-- через io.popen -- БЕЗ внешних либ (lfs).
--
-- Семантика сверена с Python там, где это важно для ALTA:
--   * listdir на отсутствующей директории кидает FileNotFoundError
--     (ALTA ловит его через try/except в infopla);
--   * mkdir на существующей директории кидает FileExistsError;
--   * os.name -- 'posix'/'nt' (детект по первому байту package.config).
--
-- Платформенные особенности:
--   * Linux/macOS (POSIX): ls -U, mkdir, test -e/-d, pwd
--   * Windows (nt): dir /b, mkdir, if exist, cd
-- Ограничения (осознанные): listdir не поддерживает имена с переводами строк
-- и кавычками; порядок элементов на POSIX: ls -U (readdir, как в Python),
-- на Windows -- dir /b (может отличаться от Python os.listdir);
-- скрытые файлы (.) не выводятся; remove на отсутствующем файле возвращает
-- nil+err вместо FileNotFoundError; os.system возвращает числовой exit code,
-- а не сырой wait-status Python.
_py_os = (function()
    local is_win = (package.config:byte(1) == 92)  -- 92 = ASCII обратного слэша

    -- экранируем путь для системной оболочки:
    -- POSIX: в одинарные кавычки; апостроф внутри экранируется
    -- Windows: в двойные кавычки (cmd.exe)
    local function shq(p)
        if is_win then
            return '"' .. tostring(p) .. '"'
        else
            return "'" .. tostring(p):gsub("'", "'\\''") .. "'"
        end
    end

    -- выполнить команду, вернуть весь stdout (nil, если io.popen недоступен)
    local function run(cmd)
        local f = io.popen(cmd, "r")
        if not f then return nil end
        local out = f:read("a") or ""
        f:close()
        return out
    end

    -- существует ли файл/директория
    local function exists(p)
        if is_win then
            -- Windows: if exist (cmd.exe)
            local out = run('if exist ' .. shq(p) .. ' echo YES')
            return out ~= nil and out:find("YES", 1, true) ~= nil
        else
            -- POSIX: test -e
            local out = run("test -e " .. shq(p) .. " && echo YES")
            return out ~= nil and out:find("YES", 1, true) ~= nil
        end
    end

    -- существует ли директория
    local function is_dir(p)
        if is_win then
            -- Windows: if exist "path\" -- хвостовой обратный слэш в кавычках
            -- означает проверку «path -- директория» (GetFileAttributes с
            -- трейлящим разделителем). ВАЖНО: нельзя использовать dir /ad /b
            -- -- она ВЫВОДИТ СОДЕРЖИМОЕ директории, отфильтрованное по
            -- атрибуту «директория», т.е. для папки без подпапок (например
            -- Base/ с одними .altapl-файлами) вернёт ПУСТО -> ложный false
            -- -> listdir кидал FileNotFoundError и ALTA mostrala «Датабаза не
            -- найдена» + краш add.pla. if exist "path\" работает и для
            -- пустых директорий, и не срабатывает на файлы.
            local s = (tostring(p):gsub("[/\\]+$", ""))
            local out = run('if exist "' .. s .. '\\" echo YES')
            return out ~= nil and out:find("YES", 1, true) ~= nil
        else
            -- POSIX: test -d
            local out = run("test -d " .. shq(p) .. " && echo YES")
            return out ~= nil and out:find("YES", 1, true) ~= nil
        end
    end

    -- срезать единственный хвостовой перевод строки.
    -- На Windows io.popen даёт CRLF: срезаем CR вместе с LF,
    -- иначе в getcwd оставался хвостовой CR,
    -- ломающий пути при склейке.
    local function chomp(s)
        return (s:gsub("\r?\n$", ""))
    end

    return {
        name = is_win and "nt" or "posix",

        -- os.system(cmd): запустить команду в оболочке; вернуть exit code.
        system = function(cmd)
            local _, _, code = os.execute(cmd)
            if code ~= nil then return code end
            return 0
        end,

        -- os.remove(path): удалить файл. True при успехе, nil+err иначе.
        remove = function(path)
            return os.remove(path)
        end,

        -- os.rename(src, dst): переименовать/переместить.
        rename = function(src, dst)
            return os.rename(src, dst)
        end,

        -- os.getcwd(): текущая рабочая директория.
        getcwd = function()
            local out
            if is_win then
                -- Windows: cd (без параметров показывает текущую директорию)
                out = run("cd")
            else
                -- POSIX: pwd
                out = run("pwd")
            end
            if out then return chomp(out) end
            return "."
        end,

        -- os.mkdir(path): создать одну директорию (не makedirs).
        -- На существующей -- FileExistsError (как Python). Родитель должен
        -- существовать (иначе mkdir молча падает; для рекурсии -- makedirs).
        mkdir = function(path)
            if is_dir(path) then
                error("FileExistsError: [Errno 17] File exists: " .. tostring(path), 0)
            end
            if is_win then
                -- Windows: mkdir (cmd.exe автоматически создаёт рекурсивно)
                os.execute('mkdir ' .. shq(path) .. ' 2>nul')
            else
                -- POSIX: mkdir
                os.execute("mkdir " .. shq(path) .. " 2>/dev/null")
            end
            return nil
        end,

        -- os.listdir(path?): список имён (basenames) в директории.
        -- Без аргумента -- текущая директория. На отсутствующей -- FileNotFoundError.
        listdir = function(path)
            local target = path or "."
            if not is_dir(target) then
                error("FileNotFoundError: [Errno 2] No such file or directory: "
                      .. tostring(target), 0)
            end
            
            local res = {}
            if is_win then
                -- Windows: dir /b (bare format, только имена).
                -- /a -- включать скрытые/системные файлы (os.listdir Python
                -- их тоже возвращает; без /a dir скрывает hidden+system).
                local out = run('dir /b /a ' .. shq(target) .. ' 2>nul')
                if out == nil then return res end
                out = chomp(out)
                if out == "" then return res end
                for name in out:gmatch("[^\r\n]+") do
                    if name ~= "" then
                        res[#res + 1] = name
                    end
                end
            else
                -- POSIX: ls -U (readdir порядок, как Python os.listdir)
                -- Важно для стабильности ties при сортировке (в ALTA
                -- top игроки с равным pp менялись местами: ls сортировал,
                -- Python -- нет). BSD ls (macOS) не знает -U -- фолбэк на
                -- сортированный ls (порядок тогда может отличаться от Python).
                local out = run("ls -U -1 " .. shq(target) .. " 2>/dev/null")
                if out == nil or out == "" then
                    out = run("ls -1 " .. shq(target) .. " 2>/dev/null")
                end
                if out == nil then return res end
                out = chomp(out)
                if out == "" then return res end
                for name in out:gmatch("[^\n]+") do
                    if name ~= "." and name ~= ".." then
                        res[#res + 1] = name
                    end
                end
            end
            return res
        end,
    }
end)()"""

# Raw-строка не нужна: внутри нет \n и \\ (ошибки печатаем без экранирования).
_PY_STATISTICS = """\
-- shim Python-модуля statistics: mode / mean / median поверх нативного Lua.
-- Семантика сверена с CPython 3.12 (детерминированно -- значения совпадают
-- точь-в-точь, включая тип результата int/float):
--   * mode(data):   самое частое значение; при ничьей -- ПЕРВОЕ встреченное
--                   в данных (не наименьшее!); пустые данные -> StatisticsError;
--   * mean(data):   среднее арифметическое. Если ВСЕ элементы целые и сумма
--                   делится нацело -- результат тоже целый (путь Fraction в
--                   Python: mean([2,4]) == 3, а не 3.0), иначе float;
--                   пустые -> StatisticsError;
--   * median(data): медиана. Нечётная длина -- центральный элемент как есть
--                   (сохраняя тип), чётная -- среднее двух центральных ВСЕГДА
--                   float (Python true-division); пустые -> StatisticsError.
-- pstdev/stdev/variance/correlation/quantiles и пр. -- вне рамок конвертера.
-- Ограничения: работают со списками (таблицей-итератором); элементы должны
-- быть сравнимы; для mode -- хешируемы (числа/строки). Строковая median/mean
-- не поддерживаются (в Python тоже падают на арифметике).
_py_statistics = (function()
    -- StatisticsError с тем же текстом, что и в Python (level 0 -- без позиции)
    local function stat_err(msg)
        error("StatisticsError: " .. msg, 0)
    end

    -- все ли элементы -- целые числа (math.type == "integer")?
    local function all_integer(data)
        for i = 1, #data do
            if math.type(data[i]) ~= "integer" then return false end
        end
        return true
    end

    return {
        -- mean(data): среднее арифметическое (int при точном делении целых).
        mean = function(data)
            local n = #data
            if n == 0 then stat_err("mean requires at least one data point") end
            local s = 0
            for i = 1, n do s = s + data[i] end
            -- short-circuit: s % n считаем только когда все элементы целы
            if all_integer(data) and s % n == 0 then
                return s // n
            end
            return s / n
        end,

        -- mode(data): самое частое значение; ничья -> первое встреченное.
        mode = function(data)
            local n = #data
            if n == 0 then stat_err("no mode for empty data") end
            local counts = {}
            for i = 1, n do
                local v = data[i]
                counts[v] = (counts[v] or 0) + 1
            end
            local maxc = 0
            for _, c in pairs(counts) do
                if c > maxc then maxc = c end
            end
            for i = 1, n do
                if counts[data[i]] == maxc then return data[i] end
            end
        end,

        -- median(data): медиана (нечёт -> элемент, чёт -> float-среднее).
        median = function(data)
            local n = #data
            if n == 0 then stat_err("no median for empty data") end
            local s = {}
            for i = 1, n do s[i] = data[i] end
            table.sort(s)
            if n % 2 == 1 then
                return s[(n + 1) // 2]
            end
            return (s[n // 2] + s[n // 2 + 1]) / 2
        end,
    }
end)()"""

_PY_SHUTIL = r"""
-- shim Python-модуля shutil: операции с файлами и директориями.
-- Реализация: нативный Lua (os.execute) + системные утилиты через
-- io.popen/os.execute -- БЕЗ внешних либ (lfs).
--
-- Семантика сверена с Python там, где важно для ALTA:
--   * rmtree(path) -- рекурсивно удалить директорию с содержимым;
--     на отсутствующем пути -- FileNotFoundError (ловится try/except);
--   * copyfile(src, dst) -- копировать СОДЕРЖИМОЕ файла (не метаданные/права);
--     src и dst -- один и тот же файл -- SameFileError;
--     src не существует -- FileNotFoundError.
--
-- Платформенные особенности:
--   * Linux/macOS (POSIX): rm -rf, cp, test -e/-d/-ef
--   * Windows (nt): rmdir /s /q, copy /y, if exist, fc /b
-- Ограничения (осознанные): SameFileError детектится по device+inode
-- (POSIX: test -ef; Windows: fc /b для small files);
-- copyfile не сохраняет права/метаданные (как и Python copyfile);
-- rm/cp/rmdir/copy зависят от системной оболочки.
_py_shutil = (function()
    local is_win = (package.config:byte(1) == 92)  -- 92 = ASCII обратного слэша

    -- экранируем путь для системной оболочки:
    -- POSIX: в одинарные кавычки; апостроф внутри экранируется
    -- Windows: в двойные кавычки (cmd.exe)
    local function shq(p)
        if is_win then
            return '"' .. tostring(p) .. '"'
        else
            return "'" .. tostring(p):gsub("'", "'\\''") .. "'"
        end
    end

    -- выполнить команду, вернуть весь stdout (nil, если io.popen недоступен)
    local function run(cmd)
        local f = io.popen(cmd, "r")
        if not f then return nil end
        local out = f:read("a") or ""
        f:close()
        return out
    end

    -- существует ли файл/директория
    local function exists(p)
        if is_win then
            local out = run('if exist ' .. shq(p) .. ' echo YES')
            return out ~= nil and out:find("YES", 1, true) ~= nil
        else
            local out = run("test -e " .. shq(p) .. " && echo YES")
            return out ~= nil and out:find("YES", 1, true) ~= nil
        end
    end

    -- существует ли директория
    local function is_dir(p)
        if is_win then
            -- аналогично _PY_OS: if exist "path\" (хвостовой слэш = проверка на директорию);
            -- dir /ad /b негодится -- для папки без подпапок возвращает пустоту.
            local s = (tostring(p):gsub("[/\\]+$", ""))
            local out = run('if exist "' .. s .. '\\" echo YES')
            return out ~= nil and out:find("YES", 1, true) ~= nil
        else
            local out = run("test -d " .. shq(p) .. " && echo YES")
            return out ~= nil and out:find("YES", 1, true) ~= nil
        end
    end

    return {
        -- shutil.rmtree(path): рекурсивно удалить директорию с содержимым.
        -- На отсутствующем пути -- FileNotFoundError (как Python).
        rmtree = function(path)
            if not exists(path) then
                error("FileNotFoundError: [Errno 2] No such file or directory: "
                      .. tostring(path), 0)
            end
            -- rm -rf / rmdir /s /q молча удаляет дерево и игнорирует
            -- отсутствующие пути, поэтому проверку existence выше уже сделали отдельно.
            if is_win then
                os.execute('rmdir /s /q ' .. shq(path))
            else
                os.execute("rm -rf " .. shq(path))
            end
            return nil
        end,

        -- shutil.copyfile(src, dst): копировать содержимое файла (dst
        -- перезаписывается). SameFileError, если src и dst -- один файл;
        -- FileNotFoundError, если src нет.
        copyfile = function(src, dst)
            -- SameFileError: тот же device+inode (как Python)
            local same
            if is_win then
                -- Windows: fc /b (binary compare) -- если файлы идентичны, это тот же файл
                -- (хотя формально fc /b сравнивает содержимое, а не inode)
                local out = run('fc /b ' .. shq(src) .. ' ' .. shq(dst) .. ' >nul 2>nul && echo YES')
                same = out and out:find("YES", 1, true)
            else
                -- POSIX: test A -ef B -- тот же device+inode
                local out = run("test " .. shq(src) .. " -ef " .. shq(dst) .. " && echo YES")
                same = out and out:find("YES", 1, true)
            end
            if same then
                error("SameFileError: '" .. tostring(src) .. "' и '" ..
                      tostring(dst) .. "' являются одним и тем же файлом", 0)
            end
            if not exists(src) then
                error("FileNotFoundError: [Errno 2] No such file or directory: "
                      .. tostring(src), 0)
            end
            -- [RC-3] Python copyfile открывает dst на запись (open(dst,'wb'))
            -- ДО копирования: если каталога dst нет -> FileNotFoundError
            -- ([Errno 2], путь в тексте -- это dst), если родительский путь
            -- не каталог -> NotADirectoryError ([Errno 20]). Без этих
            -- проверок cp падал с generic shutil.Error и try_multi выбирал
            -- не тот обработчик (расхождение в save.db в несуществующий
            -- каталог -- сценарий S12).
            local dstdir
            if is_win then
                dstdir = tostring(dst):match("^(.*)\\[^\\]*$") or tostring(dst):match("^(.*)/[^/]*$")
            else
                dstdir = tostring(dst):match("^(.*)/[^/]*$")
            end
            if dstdir and dstdir ~= "" then
                if not exists(dstdir) then
                    error("FileNotFoundError: [Errno 2] No such file or directory: "
                          .. tostring(dst), 0)
                elseif not is_dir(dstdir) then
                    -- родительский путь существует, но НЕ каталог -> [Errno 20]
                    error("NotADirectoryError: [Errno 20] Not a directory: "
                          .. tostring(dst), 0)
                end
            end
            -- cp / copy /y перезаписывает dst; ловим неуспех по exit code
            local cmd
            if is_win then
                cmd = 'copy /y ' .. shq(src) .. ' ' .. shq(dst) .. ' >nul 2>nul'
            else
                cmd = "cp " .. shq(src) .. " " .. shq(dst)
            end
            local _, _, code = os.execute(cmd)
            if code ~= nil and code ~= 0 then
                error("shutil.Error: не удалось скопировать " .. tostring(src)
                      .. " -> " .. tostring(dst), 0)
            end
            return nil
        end,

        -- SameFileError -- маркер-тип для `except shutil.SameFileError`.
        -- Lua pcall не различает типы исключений, поэтому это заглушка;
        -- реальная выборка по типу появится вместе с try_multi.
        SameFileError = {__aelc_exc = "SameFileError"},
    }
end)()"""

_PY_RE = r"""
-- shim Python-модуля re: regex-поиск поверх Lua-patterns.
-- Lua-patterns НЕ равны regex, поэтому паттерн Python-regex транслируется
-- в Lua-pattern в рантайме (to_lua_pattern). Поддержанное подмножество
-- (покрывает ALTA, где единственное использование -- re.findall(r'\d+',...)):
--   классы \d \w \s \D \W \S;  управляющие \n \t \r;
--   кванторы . + * ?;  якоря ^ $;  группы (...);  классы [...];
--   экранированные спецсимволы (\. \+ \* и т.п.);  дефис -> %- (литерал).
-- НЕ поддерживаются (падение с понятной ошибкой): альтернатива |,
-- счётчики {n,m}, граница слова \b, незахватывающие группы (?:...).
-- re.search/re.match возвращают строку первого совпадения или None
-- (упрощение: не полный Match-объект).
_py_re = (function()
    local function to_lua_pattern(p)
        local out, i, n = {}, 1, #p
        local function emit(s) out[#out + 1] = s end
        while i <= n do
            local c = p:sub(i, i)
            if c == "\\" and i < n then
                local nx = p:sub(i + 1, i + 1)
                if nx == "d" then emit("%d")
                elseif nx == "D" then emit("[^%d]")
                elseif nx == "w" then emit("[%w_]")
                elseif nx == "W" then emit("[^%w_]")
                elseif nx == "s" then emit("%s")
                elseif nx == "S" then emit("[^%s]")
                elseif nx == "b" then
                    error("re: граница слова \\b не поддерживается Lua-patterns", 0)
                elseif nx == "n" then emit("\n")
                elseif nx == "t" then emit("\t")
                elseif nx == "r" then emit("\r")
                elseif nx:find("%p") then emit("%" .. nx)
                else emit(nx)
                end
                i = i + 2
            elseif c == "|" then
                error("re: альтернатива | не поддерживается Lua-patterns", 0)
            elseif c == "{" then
                error("re: счётчик {n,m} не поддерживается Lua-patterns", 0)
            elseif c == "(" then
                if p:sub(i + 1, i + 2) == "?:" then
                    error("re: незахватывающая группа (?:...) не поддерживается", 0)
                end
                emit("(") i = i + 1
            elseif c == ")" then
                emit(")") i = i + 1
            elseif c == "[" then
                emit("[") i = i + 1
                if p:sub(i, i) == "^" then emit("^") i = i + 1 end
                if p:sub(i, i) == "]" then emit("]") i = i + 1 end
                while i <= n and p:sub(i, i) ~= "]" do
                    emit(p:sub(i, i)) i = i + 1
                end
                if i <= n then emit("]") i = i + 1 end
            elseif c == "-" then
                emit("%-") i = i + 1
            else
                emit(c) i = i + 1
            end
        end
        return table.concat(out)
    end

    -- сколько захватывающих групп (неэкранированных "(" вне символич. класса)
    local function count_captures(lp)
        local n, i, in_class = 0, 1, false
        while i <= #lp do
            local c = lp:sub(i, i)
            if in_class then
                if c == "]" then in_class = false end
                i = i + 1
            elseif c == "%" then
                i = i + 2
            elseif c == "[" then
                in_class = true i = i + 1
            elseif c == "(" then
                n = n + 1 i = i + 1
            else
                i = i + 1
            end
        end
        return n
    end

    return {
        -- re.findall(pattern, string): список всех непересекающихся совпадений.
        -- Без групп -> список строк; 1 группа -> список строк (группы);
        -- 2+ групп -> список кортежей (таблиц).
        findall = function(pattern, s)
            local lp = to_lua_pattern(pattern)
            local ng = count_captures(lp)
            local res, it, m = {}, s:gmatch(lp), nil
            while true do
                m = {it()}
                if m[1] == nil then break end
                if ng <= 1 then
                    res[#res + 1] = m[1]
                else
                    res[#res + 1] = m
                end
            end
            return res
        end,

        -- re.search(pattern, string): строка первого совпадения или None.
        search = function(pattern, s)
            local lp = to_lua_pattern(pattern)
            local st, en = s:find(lp)
            if not st then return nil end
            return s:sub(st, en)
        end,

        -- re.match(pattern, string): совпадение только в начале строки.
        match = function(pattern, s)
            local lp = to_lua_pattern(pattern)
            local st, en = s:find("^" .. lp)
            if not st then return nil end
            return s:sub(st, en)
        end,
    }
end)()"""

SHIMS = {"math": _PY_MATH, "sys": _PY_SYS, "random": _PY_RANDOM,
         "colorama": _PY_COLORAMA, "os": _PY_OS, "statistics": _PY_STATISTICS,
         "shutil": _PY_SHUTIL, "re": _PY_RE}


_FORMAT_HELPER = """\
-- формат-спеки f-строк: _pyformat(v, spec) — как format(v, spec) в Python.
-- spec: [[fill]align][sign][#][0][width][,][.precision][type]
-- опирается на _pystr (определён раньше в _PYSTR_HELPER).

local function _tobin(num, alt)
    local n = math.floor(math.abs(num))
    local sign = (num < 0) and "-" or ""
    local bits
    if n == 0 then
        bits = "0"
    else
        bits = ""
        local m = n
        while m > 0 do
            bits = tostring(m % 2) .. bits
            m = math.floor(m / 2)
        end
    end
    return sign .. ((alt and "0b") or "") .. bits
end

local function _basedig(v, fmt, pre)
    local sign = (v < 0) and "-" or ""
    local d = string.format(fmt, math.floor(math.abs(v)))
    return sign .. ((pre and pre ~= "") and pre or "") .. d
end

local function _thousands(s)
    local prefix, core = "", s
    local c1 = core:sub(1, 1)
    if c1 == '+' or c1 == '-' or c1 == ' ' then
        prefix = c1
        core = core:sub(2)
    end
    local dot = core:find(".", 1, true)
    local intpart, fracpart
    if dot then
        intpart = core:sub(1, dot - 1)
        fracpart = core:sub(dot)
    else
        intpart = core
        fracpart = ""
    end
    local out, count = "", 0
    for j = #intpart, 1, -1 do
        out = intpart:sub(j, j) .. out
        count = count + 1
        if count % 3 == 0 and j > 1 then
            out = "," .. out
        end
    end
    return prefix .. out .. fracpart
end

local function _pyformat(v, spec)
    local s = (spec == nil) and "" or tostring(spec)
    local n, i = #s, 1
    local align, fill, sign, alt, width, comma, prec, typ = nil, nil, nil, false, nil, false, nil, nil
    local function is_align(c)
        return c == '<' or c == '>' or c == '^' or c == '='
    end
    if n >= 2 and is_align(s:sub(2, 2)) then
        fill = s:sub(1, 1)
        align = s:sub(2, 2)
        i = 3
    elseif n >= 1 and is_align(s:sub(1, 1)) then
        align = s:sub(1, 1)
        i = 2
    end
    do
        local c = (i <= n) and s:sub(i, i) or ""
        if c == '+' or c == '-' or c == ' ' then
            sign = c
            i = i + 1
        end
    end
    if i <= n and s:sub(i, i) == '#' then
        alt = true
        i = i + 1
    end
    if i <= n and s:sub(i, i) == '0' and fill == nil then
        fill = '0'
        align = '='
        i = i + 1
    end
    do
        local w = ""
        while i <= n do
            local c = s:sub(i, i)
            if c >= '0' and c <= '9' then
                w = w .. c
                i = i + 1
            else
                break
            end
        end
        if w ~= "" then
            width = tonumber(w)
        end
    end
    if i <= n and s:sub(i, i) == ',' then
        comma = true
        i = i + 1
    end
    if i <= n and s:sub(i, i) == '.' then
        i = i + 1
        local p = ""
        while i <= n do
            local c = s:sub(i, i)
            if c >= '0' and c <= '9' then
                p = p .. c
                i = i + 1
            else
                break
            end
        end
        prec = tonumber((p == "") and "0" or p)
    end
    if i <= n then
        typ = s:sub(i, i)
    end

    local is_str = (type(v) == "string")
    if align == nil then
        align = is_str and '<' or '>'
    end
    if fill == nil then
        fill = ' '
    end

    local body
    if type(v) == "number" then
        local t = typ
        if t == nil then
            body = _pystr(v)
            -- тысячи навешиваются один раз ниже (после диспетчера), не здесь
        elseif t == 'd' then
            body = string.format("%d", v)
        elseif t == 'b' then
            body = _tobin(v, alt)
        elseif t == 'o' then
            body = _basedig(v, "%o", alt and "0o" or "")
        elseif t == 'x' then
            body = _basedig(v, "%x", alt and "0x" or "")
        elseif t == 'X' then
            body = _basedig(v, "%X", alt and "0X" or "")
        elseif t == 'f' or t == 'F' then
            body = string.format("%." .. (prec or 6) .. "f", v)
        elseif t == 'e' then
            body = string.format("%." .. (prec or 6) .. "e", v)
        elseif t == 'E' then
            body = string.format("%." .. (prec or 6) .. "E", v)
        elseif t == 'g' or t == 'G' then
            local p = (prec == nil) and 6 or ((prec == 0) and 1 or prec)
            body = string.format("%." .. p .. "g", v)
            if t == 'G' then
                body = string.upper(body)
            end
        elseif t == '%' then
            body = string.format("%." .. (prec or 6) .. "f", v * 100) .. "%"
        elseif t == 's' then
            body = _pystr(v)
            if prec then
                body = body:sub(1, prec)
            end
        elseif t == 'c' then
            body = string.char(math.floor(v))
        else
            error("AELC: unsupported format type: " .. t)
        end
        if sign and t and t ~= 's' and t ~= 'c' and t ~= 'b' and t ~= 'o' and t ~= 'x' and t ~= 'X' then
            if v >= 0 then
                if sign == '+' then
                    body = "+" .. body
                elseif sign == ' ' then
                    body = " " .. body
                end
            end
        end
        if comma and (t == 'd' or t == 'f' or t == 'F' or t == nil) then
            -- научную запись (1e+20, 1e-05) Python с тысячами не трогает
            local sci = false
            if t == nil and (body:find("e", 1, true) or body:find("E", 1, true)) then
                sci = true
            end
            if not sci then
                body = _thousands(body)
            end
        end
    elseif is_str then
        body = v
        if typ == 's' or typ == nil then
            if prec then
                body = body:sub(1, prec)
            end
        else
            error("AELC: format type '" .. typ .. "' not supported for string")
        end
    else
        if typ == 's' or typ == nil then
            body = _pystr(v)
            if prec then
                body = body:sub(1, prec)
            end
        else
            error("AELC: format type '" .. tostring(typ) .. "' not supported for " .. type(v))
        end
    end

    if width and #body < width then
        local pad = width - #body
        local f = fill
        if align == '<' then
            body = body .. string.rep(f, pad)
        elseif align == '>' then
            body = string.rep(f, pad) .. body
        elseif align == '^' then
            local l = math.floor(pad / 2)
            body = string.rep(f, l) .. body .. string.rep(f, pad - l)
        elseif align == '=' then
            local core, prefix = body, ""
            local c1 = core:sub(1, 1)
            if c1 == '+' or c1 == '-' or c1 == ' ' then
                prefix = prefix .. c1
                core = core:sub(2)
            end
            for _, p in ipairs({"0x", "0X", "0b", "0o", "0B", "0O"}) do
                if core:sub(1, #p) == p then
                    prefix = prefix .. p
                    core = core:sub(#p + 1)
                    break
                end
            end
            body = prefix .. string.rep(f, pad) .. core
        end
    end
    return body
end"""


def build_output(tree, body):
    """Собрать итоговый .lua: заголовок + нужные хелперы + тело."""
    header = ["-- AELC (ALTA Experimental Lua Compiler): Python -> Lua, Lua 5.3+"]
    helpers = []
    # _pystr/_pyrepr нужны и для print/str(), и для f-строк ({…} -> str()/repr())
    if _uses_print(tree) or _uses_str(tree) or _uses_fstring(tree):
        helpers += [_PYSTR_HELPER]
    # _pyformat (format_spec f-строк) опирается на _pystr — поэтому после него.
    if _uses_format_spec(tree):
        helpers += [_FORMAT_HELPER]
    if _uses_print(tree):
        helpers += [_PYPRINT_HELPER]
    if _uses_input(tree):
        helpers += [_INPUT_HELPER]
    if _uses_subscript(tree):
        helpers += [_GET_HELPER]
    if _uses_contains(tree):
        helpers += [_HAS_HELPER]
    if _uses_open(tree):
        helpers += [_FILE_HELPER]
    if _uses_str_method(tree):
        helpers += [_STR_HELPER]
    if _uses_list_remove(tree):
        helpers += [_LIST_HELPER]
    if _uses_setitem(tree):
        helpers += [_SET_HELPER]
    if _uses_slice(tree):
        helpers += [_SLICE_HELPER]
    if _uses_add(tree):
        helpers += [_ADD_HELPER]
    if _uses_len(tree):
        helpers += [_LEN_HELPER]
    if _uses_int(tree):
        helpers += [_PYINT_HELPER]
    if _uses_float(tree):
        helpers += [_PYFLOAT_HELPER]
    if _uses_div(tree):
        helpers += [_DIV_HELPER]
    # _pytruthy (в _BOOL_HELPER) нужен и для and/or, и для унарного not
    if _uses_bool(tree) or _uses_not(tree):
        helpers += [_BOOL_HELPER]
    if _uses_round(tree):
        helpers += [_ROUND_HELPER]
    if _uses_small_builtins(tree):
        helpers += [_PY_SMALL_HELPER]
        # _py_cmp сравнивает только числа/строки — _len не нужен.
    if _uses_list_call(tree):
        helpers += [_LIST_CONSTR_HELPER]
    if _uses_filter(tree):
        helpers += [_FILTER_HELPER]
    # bool(x) использует _pytruthy из _BOOL_HELPER — он должен быть раньше.
    if _uses_bool_call(tree):
        if not (_uses_bool(tree) or _uses_not(tree)):
            helpers += [_BOOL_HELPER]
        helpers += [_BOOL_CALL_HELPER]
    # ВАЖНО: _DICT_HELPER до _ITER_HELPER — _iter захватывает _dict_keys
    # как upvalue, поэтому она должна быть определена раньше.
    if _uses_dict(tree):
        helpers += [_DICT_HELPER]
    if _uses_for(tree):
        helpers += [_ITER_HELPER]
    # _aelc_type нужен механизму try (sentinel-elseif с type()): параметр с
    # именем `type` затеняет builtin -- см. _AELC_TYPE_HELPER.
    if _uses_try(tree):
        helpers += [_AELC_TYPE_HELPER]
    # _py_exc_type нужен для try_multi (выборка обработчика по типу исключения).
    if _uses_exc_dispatch(tree):
        helpers += [_PY_EXC_HELPER]
    supported = ", ".join(sorted(SHIMS))
    for m in sorted(_imported_modules(tree)):
        shim = SHIMS.get(m)
        if shim is None:
            raise NotImplementedError(
                f"модуль '{m}' не поддерживается (пока доступны: {supported})")
        helpers.append(shim)
    
    # Windows: установить кодировку консоли UTF-8 перед первым выводом
    # (иначе кириллица в выводе/воде отображается кракозябрами)
    if 'os' in _imported_modules(tree) or 'shutil' in _imported_modules(tree):
        win_init = '''
-- Windows: UTF-8 console (для корректного отображения кириллицы)
if package.config:byte(1) == 92 then  -- 92 = ASCII обратного слэша
    os.execute("chcp 65001 > nul")
end
'''
        helpers.insert(0, win_init.strip())
    
    parts = header + helpers + ([body] if body.strip() else [])
    return chr(10).join(parts) + chr(10)
