import subprocess
import sys


def test_core_never_imports_voice_deps():
    """The deployed core is synced without the voice extra, so it must not import numpy and friends."""
    code = (
        "import sys, ahmad.cli, ahmad.server, ahmad.voice.cli, ahmad.voice.client; "
        "bad = {'numpy', 'faster_whisper', 'kokoro_onnx', 'onnxruntime'} & set(sys.modules); "
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603 - fixed code, our interpreter
