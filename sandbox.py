"""Isolated execution of model-written analysis code over one client's scoped rows.

Layers, outermost first:
1. Data isolation. The trusted server loads rows through the client-scoped FixtureTools.query
   and sends only those rows to the child over stdin. The child never receives a path, the
   fixture root, another client's ID, environment variables or credentials.
2. Process isolation. A fresh interpreter with an empty environment, no site packages, a
   temporary working directory, a wall-clock timeout, and (on Windows) a job object that caps
   memory and forbids child processes. On POSIX, rlimits cap memory, CPU, processes and file
   writes. macOS does not enforce the address-space cap, so there the timeout, CPU cap and
   audit hook bound the code instead.
3. Runtime guard. After setup, a CPython audit hook (which code cannot remove) blocks file,
   network, process, import, compile and introspection events.
4. Static checks. The code is parsed before it runs. Imports outside a small math/data
   allowlist, private or dunder attributes, dynamic attribute access and unsafe builtins are
   rejected, and the code runs with a restricted builtins table.
"""
import ast
import json
import os
import subprocess
import sys
import tempfile
from math import isfinite

MAX_CODE = 6000
MAX_OUTPUT = 256_000
MAX_RESULT_ROWS = 50
MAX_RESULT_KEYS = 12
TIMEOUT_SECONDS = 6
MEMORY_BYTES = 512 * 1024 * 1024
ALLOWED_MODULES = ("math", "statistics", "collections", "itertools", "functools", "operator",
                   "datetime", "decimal", "fractions", "heapq", "bisect")
BANNED_NAMES = {"eval", "exec", "compile", "open", "getattr", "setattr", "delattr", "hasattr",
                "globals", "locals", "vars", "dir", "type", "object", "breakpoint", "input",
                "help", "memoryview", "super", "classmethod", "staticmethod", "property",
                "__import__", "__builtins__", "print", "exit", "quit", "id", "callable"}
BANNED_ATTRIBUTES = {"format", "format_map", "mro", "gi_frame", "gi_code", "cr_frame",
                     "ag_frame", "f_globals", "f_locals", "f_back", "f_builtins", "tb_frame",
                     "tb_next", "attrgetter", "methodcaller"}
BANNED_NODES = (ast.ClassDef, ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Await,
                ast.Yield, ast.YieldFrom, ast.AsyncFor, ast.AsyncWith, ast.With,
                ast.Delete)


class AnalysisError(ValueError):
    pass


def check_code(code):
    """Reject code that reaches outside the data-analysis surface before it runs."""
    if not isinstance(code, str) or not code.strip():
        raise AnalysisError("Analysis code is empty.")
    if len(code) > MAX_CODE:
        raise AnalysisError(f"Analysis code exceeds {MAX_CODE} characters.")
    try:
        tree = ast.parse(code, "<analysis>", "exec")
    except SyntaxError as error:
        raise AnalysisError(f"Syntax error on line {error.lineno}: {error.msg}.") from None
    for node in ast.walk(tree):
        if isinstance(node, BANNED_NODES):
            raise AnalysisError(f"{type(node).__name__} statements are not allowed in analysis code.")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in ALLOWED_MODULES:
                    raise AnalysisError(f"Import of {alias.name} is not allowed.")
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_MODULES:
                raise AnalysisError(f"Import from {node.module} is not allowed.")
            if any(alias.name == "*" or alias.name.startswith("_") or alias.name in BANNED_ATTRIBUTES
                   for alias in node.names):
                raise AnalysisError("That import form is not allowed.")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in BANNED_ATTRIBUTES:
                raise AnalysisError(f"Attribute {node.attr} is not allowed.")
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in BANNED_NAMES:
                raise AnalysisError(f"Name {node.id} is not allowed.")
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
            # Typed-in tables of numbers are how a model fabricates data; figures must come from select().
            values = node.values if isinstance(node, ast.Dict) else node.elts
            for value in values:
                if (isinstance(value, ast.Constant) and type(value.value) in (int, float)
                        and value.value not in (0, 1)):
                    raise AnalysisError("Numeric data typed into lists, tuples, sets or dicts is not allowed. "
                                        "Read every figure from select().")
        elif isinstance(node, (ast.FunctionDef, ast.Lambda)):
            names = [a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)]
            if any(name.startswith("__") for name in names):
                raise AnalysisError("Dunder argument names are not allowed.")
    return tree


def check_result(result):
    """Accept a flat dict of scalars or a short table of flat dicts."""
    def scalar(value):
        if isinstance(value, bool) or value is None or isinstance(value, str):
            return True
        return isinstance(value, (int, float)) and isfinite(value)

    def record(value):
        return (isinstance(value, dict) and 0 < len(value) <= MAX_RESULT_KEYS
                and all(isinstance(k, str) and scalar(v) for k, v in value.items()))

    if record(result):
        return result
    if (isinstance(result, list) and 0 < len(result) <= MAX_RESULT_ROWS
            and all(record(row) for row in result)):
        return result
    raise AnalysisError("Assign `result` a dict of numbers/strings (at most 12 keys) "
                        "or a list of up to 50 such dicts.")


# The child source runs in a fresh interpreter. It reads one JSON request from stdin,
# arms the audit hook, executes the checked code, and writes one JSON reply to stdout.
CHILD = r'''
import json, sys
request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
ALLOWED = tuple(request["allowed_modules"])
import math, statistics, collections, itertools, functools, operator, datetime, decimal
import fractions, heapq, bisect, types
from collections import defaultdict, Counter, OrderedDict
import _strptime  # datetime.strptime imports this lazily; preload it before the guard is armed.
datetime.datetime.strptime("2026-01-01", "%Y-%m-%d")
INTERNAL = {"_strptime": sys.modules["_strptime"]}

def proxy(module):
    blocked = {"attrgetter", "methodcaller", "namedtuple"}
    public = {name: value for name, value in vars(module).items()
              if not name.startswith("_") and name not in blocked
              and not isinstance(value, types.ModuleType)}
    return types.SimpleNamespace(**public)

MODULES = {name: proxy(sys.modules[name]) for name in ALLOWED}
_b = __builtins__ if isinstance(__builtins__, dict) else vars(__builtins__)
SAFE = {name: _b[name] for name in (
    "abs", "all", "any", "bool", "dict", "divmod", "enumerate", "filter", "float", "frozenset",
    "int", "isinstance", "len", "list", "map", "max", "min", "pow", "range", "repr", "reversed",
    "round", "set", "slice", "sorted", "str", "sum", "tuple", "zip", "ArithmeticError",
    "Exception", "ImportError", "KeyError", "IndexError", "TypeError", "ValueError",
    "ZeroDivisionError")}

# Helpers live in their own namespace, so their __globals__ expose only this client's rows.
HELPERS = """
def select(dataset, start=None, end=None, **filters):
    if dataset not in DATA:
        raise KeyError("Unknown dataset " + repr(dataset) + ". Available: " + ", ".join(sorted(DATA)))
    rows = DATA[dataset]["rows"]
    fields = set().union(*(row.keys() for row in rows)) if rows else set()
    unknown = sorted(set(filters) - fields)
    if unknown:
        raise KeyError("Unknown filter field(s) for " + dataset + ": " + ", ".join(unknown))
    date_field = DATA[dataset]["date_field"]
    chosen = []
    for row in rows:
        day = row[date_field]
        if start is not None and day < start:
            continue
        if end is not None and day > end:
            continue
        if any((row.get(k) not in v) if isinstance(v, (list, tuple)) else row.get(k) != v
               for k, v in filters.items()):
            continue
        chosen.append(dict(row))
    SELECTIONS.append(dict(dataset=dataset, start=start, end=end,
                           filters={k: list(v) if isinstance(v, tuple) else v for k, v in filters.items()},
                           row_ids=[r[DATA[dataset]["id_field"]] for r in chosen]))
    return chosen

def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    # Lazy imports made inside allowed C modules (static checks stop analysis code naming these).
    if not level and name in INTERNAL:
        return INTERNAL[name]
    if level or name not in MODULES:
        raise ImportError("Import of " + str(name) + " is not allowed.")
    return MODULES[name]
"""
SELECTIONS = []
helpers = {"__builtins__": SAFE, "DATA": request["data"], "SELECTIONS": SELECTIONS, "MODULES": MODULES,
           "INTERNAL": INTERNAL}
exec(compile(HELPERS, "<helpers>", "exec"), helpers)
user_builtins = dict(SAFE, __import__=helpers["guarded_import"])
namespace = {"__builtins__": user_builtins, "select": helpers["select"],
             "PERIODS": request["periods"], "CURRENCY": request["currency"],
             "TIMEZONE": request["timezone"]}
code = compile(request["code"], "<analysis>", "exec")
out_write, out_flush, dumps = sys.stdout.write, sys.stdout.flush, json.dumps
del request

def install():
    def hook(event, args):
        # Constant allowlist inside the code object; nothing the analysis can reach mutates it.
        if event != "exec" and event != "builtins.id":
            raise RuntimeError("Sandbox blocked " + event)
    sys.addaudithook(hook)
install()
del install
try:
    exec(code, namespace)
    if "result" not in namespace:
        raise ValueError("Assign the final figures to a variable named result.")
    reply = {"ok": True, "result": namespace["result"], "selections": SELECTIONS}
except BaseException as error:
    reply = {"ok": False, "error": type(error).__name__ + ": " + str(error)[:400]}
try:
    text = dumps(reply, allow_nan=False, sort_keys=True)
except (TypeError, ValueError):
    text = dumps({"ok": False, "error": "result must contain only JSON numbers, strings, booleans or null."})
out_write(text)
out_flush()
'''


def _limit_windows(process):
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Counters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in
                    ("Read", "Write", "Other", "ReadBytes", "WriteBytes", "OtherBytes")]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", Counters), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise OSError("Could not create the sandbox job object.")
    info = Extended()
    # Process memory limit, one active process, kill the process when the job handle closes.
    info.Basic.LimitFlags = 0x100 | 0x8 | 0x2000
    info.Basic.ActiveProcessLimit = 1
    info.ProcessMemoryLimit = MEMORY_BYTES
    if not (kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            and kernel32.AssignProcessToJobObject(job, int(process._handle))):
        kernel32.CloseHandle(job)
        raise OSError("Could not apply sandbox limits.")
    return lambda: kernel32.CloseHandle(job)


def _limit_posix():
    import resource
    limits = [(resource.RLIMIT_CPU, TIMEOUT_SECONDS), (resource.RLIMIT_FSIZE, 0),
              (resource.RLIMIT_NPROC, 0), (resource.RLIMIT_AS, MEMORY_BYTES)]
    for kind, value in limits:
        try:
            resource.setrlimit(kind, (value, value))
        except (ValueError, OSError):
            # macOS rejects an address-space cap below the large virtual size every process
            # reserves, and does not enforce RLIMIT_AS at all. Every other limit is required.
            if not (sys.platform == "darwin" and kind == resource.RLIMIT_AS):
                raise


def execute(code, data, periods, currency, timezone, *, static_check=True, require_data=True):
    """Run code once in a fresh sandbox process. Returns dict(result, selections)."""
    if static_check:
        check_code(code)
    request = json.dumps(dict(code=code, data=data, periods=periods, currency=currency,
                              timezone=timezone, allowed_modules=ALLOWED_MODULES)).encode("utf-8")
    env = {"PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8"}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    # In a Windows venv, sys.executable is a launcher that starts the real interpreter as a child
    # process, which the job object forbids. The child needs only the standard library, so run the base one.
    command = [getattr(sys, "_base_executable", None) or sys.executable, "-S", "-s", "-P", "-c", CHILD]
    with tempfile.TemporaryDirectory(prefix="analysis-") as workdir:
        options = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       cwd=workdir, env=env)
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            options["preexec_fn"] = _limit_posix
            options["start_new_session"] = True
        try:
            process = subprocess.Popen(command, **options)
        except (OSError, subprocess.SubprocessError):
            raise AnalysisError("The analysis sandbox could not start.") from None
        release = None
        try:
            if os.name == "nt":
                # The child blocks on stdin until the request is written, so limits apply first.
                release = _limit_windows(process)
            stdout, _ = process.communicate(request, timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise AnalysisError(f"Analysis exceeded the {TIMEOUT_SECONDS}-second limit.") from None
        except OSError:
            process.kill()
            process.communicate()
            raise AnalysisError("The analysis sandbox could not start.") from None
        finally:
            if release:
                release()
    if len(stdout) > MAX_OUTPUT:
        raise AnalysisError("Analysis output is too large.")
    try:
        reply = json.loads(stdout.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise AnalysisError("The analysis process stopped without a result "
                            "(it may have exceeded the memory limit).") from None
    if not reply.get("ok"):
        raise AnalysisError(reply.get("error", "Analysis failed."))
    if require_data and not any(item["row_ids"] for item in reply["selections"]):
        raise AnalysisError("The analysis read no client rows. Call select() with filters that match data; "
                            "results computed from typed-in numbers are rejected.")
    return dict(result=check_result(reply["result"]), selections=reply["selections"])


def run_verified(code, data, periods, currency, timezone):
    """Run twice in independent processes and require identical output."""
    first = execute(code, data, periods, currency, timezone)
    second = execute(code, data, periods, currency, timezone)
    if first != second:
        raise AnalysisError("Verifier rejected the analysis: two independent runs disagreed.")
    check_selections(data, first["selections"])
    return first


def replay_selection(data, selection):
    """Recompute one logged select() call in the trusted process."""
    source = data[selection["dataset"]]
    start, end, filters = selection["start"], selection["end"], selection["filters"]
    ids = []
    for row in source["rows"]:
        day = row[source["date_field"]]
        if (start is not None and day < start) or (end is not None and day > end):
            continue
        if any((row.get(k) not in v) if isinstance(v, list) else row.get(k) != v
               for k, v in filters.items()):
            continue
        ids.append(row[source["id_field"]])
    return ids


def check_selections(data, selections):
    """Reject a run whose logged source rows do not match the scoped data and filters."""
    for selection in selections:
        if selection.get("dataset") not in data or replay_selection(data, selection) != selection["row_ids"]:
            raise AnalysisError("Verifier rejected the analysis: logged source rows do not match the scoped data.")
