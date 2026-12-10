"""Between fork and exec, a Process participant's child calls only
async-signal-safe functions (#430).

A Native participant thread can hold the malloc lock or the environment lock
at fork. A child that then allocates, calls setenv or looks up a map can
deadlock before exec. The child path in kernel/src/process_spawn.cpp is a
marked section; this test reads every call in it.
"""

import re

from conftest import ROOT

SOURCE = ROOT / "kernel" / "src" / "process_spawn.cpp"
BEGIN = "// --- child path: from fork to exec"
END = "// --- end of the child path"

# POSIX lists each of these as async-signal-safe. execvp is not in the list:
# the parent resolves the PATH search, and the child calls execve.
SAFE_CALLS = {"setpgid", "write", "dup2", "fcntl", "chdir", "sigemptyset",
              "sigaction", "execve", "_exit"}
# The section's own functions, and the language words that take parentheses.
LOCAL_CALLS = {"exit_child", "move_stdio", "exec_first_candidate",
               "run_child"}
LANGUAGE = {"if", "for", "while", "sizeof", "char", "int", "unsigned",
            "return"}


def child_path() -> str:
    text = SOURCE.read_text()
    section = text[text.index(BEGIN):text.index(END)]
    section = re.sub(r"//[^\n]*", "", section)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', section)


def test_the_child_path_calls_only_async_signal_safe_functions():
    calls = set(re.findall(r"([A-Za-z_][A-Za-z_0-9]*)\s*\(", child_path()))
    assert calls - SAFE_CALLS - LOCAL_CALLS - LANGUAGE == set()


def test_the_child_path_does_not_allocate_or_use_the_standard_library():
    code = child_path()
    assert "std::" not in code
    assert not re.search(r"\bnew\b|\bdelete\b", code)
