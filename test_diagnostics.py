import sys
import time
import unittest
from ocr_diagnostics import run_test

class TestDiagnostics(unittest.TestCase):
    def command(self,text):
        return [sys.executable,"-u","-c",text]
    def test_success(self):
        ok,details=run_test(command=self.command('print("OCR: The quiet workshop is ready.")'))
        self.assertTrue(ok)
        self.assertIn("quiet workshop",details)
    def test_error(self):
        ok,details=run_test(command=self.command('import sys; print("Нет английского OCR",file=sys.stderr);sys.exit(1)'))
        self.assertFalse(ok)
        self.assertIn("Нет английского OCR",details)
    def test_timeout_keeps_stage(self):
        start=time.monotonic()
        ok,details=run_test(.2,command=self.command('import time; print("Stage 2",flush=True);time.sleep(30)'))
        self.assertFalse(ok)
        self.assertIn("Stage 2",details)
        self.assertIn("остановлен",details)
        self.assertLess(time.monotonic()-start,5)
    def test_launch_failure(self):
        ok,details=run_test(command=["this-executable-does-not-exist-99"])
        self.assertFalse(ok)
        self.assertIn("Не удалось запустить",details)
