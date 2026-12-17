"""Run Python unit tests and native C tests from a clean checkout."""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
subprocess.run([sys.executable, "-m", "unittest", "discover"], cwd=ROOT, check=True)
with tempfile.TemporaryDirectory() as folder:
    for test in ["page_turner", "serial_protocol", "store", "demo_app"]:
        binary = Path(folder) / (test + ".exe" if sys.platform == "win32" else test)
        subprocess.run(["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-pedantic",
                        "-Icore", "core/page_turner.c", "core/serial_protocol.c",
                        "core/config_store.c", "core/demo_app.c", f"tests/test_{test}.c", "-o", str(binary)],
                       cwd=ROOT / "firmware", check=True)
        subprocess.run([str(binary)], cwd=folder, check=True)
