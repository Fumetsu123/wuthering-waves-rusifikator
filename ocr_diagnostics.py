"""Bounded OCR diagnostic, independent of dictionary / capture."""
from pathlib import Path
import subprocess
import sys
import os

TEST_TIMEOUT = 25
TEST_TEXT = "The quiet workshop is ready."

def run_test(timeout=TEST_TIMEOUT, *, command=None):
    cmd=command or [sys.executable, "-u", str(Path(__file__).with_name("app.py")), "--ocr-test-worker"]
    kwargs={"creationflags": getattr(subprocess,"CREATE_NO_WINDOW",0)} if sys.platform=="win32" else {}
    env=dict(os.environ,PYTHONIOENCODING="utf-8")
    def as_text(value):
        return value.decode("utf-8",errors="replace") if isinstance(value,bytes) else (value or "")
    try:
        p=subprocess.run(cmd,capture_output=True,encoding="utf-8",errors="replace",env=env,timeout=timeout,**kwargs)
        details=(p.stdout+"\n"+p.stderr).strip()
        return p.returncode==0, details or f"Процесс OCR завершился без текста. Код: {p.returncode}."
    except subprocess.TimeoutExpired as e:
        details=(as_text(e.stdout)+"\n"+as_text(e.stderr)).strip()
        return False, f"За {timeout:g} секунд OCR не завершился. Диагностический процесс остановлен.\n\n"+details
    except OSError as e:
        return False, f"Не удалось запустить диагностический процесс OCR: {e!r}"
