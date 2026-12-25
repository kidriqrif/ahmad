import ast
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

# Never loaded by core: only the voice daemon, the video factory and the call child use them.
CALL_LIBS = {"pytgcalls", "ntgcalls", "kokoro_onnx", "faster_whisper", "onnxruntime"}


def test_core_never_imports_voice_deps():
    """The deployed core is synced without the voice extra, so it must not import numpy and friends. It does
    import telethon (the plain ring), so that is not in this list. The two modules that only the call child
    uses are never reached from core either: their models must be in memory only while a call runs."""
    code = (
        "import sys, ahmad.cli, ahmad.server, ahmad.voice.cli, ahmad.voice.client; "
        "bad = {'av', 'numpy', 'faster_whisper', 'kokoro_onnx', 'onnxruntime', 'pytgcalls', 'ntgcalls', "
        "'ahmad.core.callproc', 'ahmad.core.callaudio'} & set(sys.modules); "
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603 - fixed code, our interpreter


# What each two-way-call module must keep out of memory when it is imported (spec/SPEC-calls.md, sections 11.1
# and 12). callproto, calltext and callmodels are plain Python, so not even telethon or numpy may come in.
# callctl is core's side and imports ringer, which imports telethon, so its own imports are checked below
# instead. callaudio is the child's, so numpy is its business, but the models and the phone libraries are
# loaded inside its functions, never at import.
CALL_MODULES = {
    "callproto": CALL_LIBS | {"numpy", "telethon"},
    "calltext": CALL_LIBS | {"numpy", "telethon"},
    "callmodels": CALL_LIBS | {"numpy", "telethon"},
    "callctl": CALL_LIBS | {"numpy"},
    "callaudio": CALL_LIBS | {"telethon"},
    "noteproc": CALL_LIBS | {"av", "numpy", "telethon"},  # core reads its limits
}


@pytest.mark.parametrize("name", CALL_MODULES)
def test_call_modules_import_no_heavy_dependency(name):
    # the module alone, in a fresh interpreter, so what other tests imported cannot hide or cause anything
    code = (
        f"import sys, ahmad.core.{name}; "
        f"bad = set({sorted(CALL_MODULES[name])!r}) & set(sys.modules); "
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603 - fixed code, our interpreter


def test_callctl_has_no_telethon_or_phone_import_of_its_own():
    """callctl reaches telethon only through ringer: it never imports telethon or the call libs itself."""
    spec = importlib.util.find_spec("ahmad.core.callctl")
    tree = ast.parse(Path(spec.origin).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):  # anywhere in the file: not even a function may import them
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            imported.add(node.module.split(".")[0])
    assert not imported & (CALL_LIBS | {"telethon", "numpy"}), imported
