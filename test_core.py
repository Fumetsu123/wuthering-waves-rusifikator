"""Synthetic and read-only-cache regression tests. No game text included."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from translator_core import CacheIndex, normalized, local_model_translate, clean_ocr_lines

PAIRS=[
    ("<color=#FFF>The quiet workshop is ready.</color>","Тихая мастерская готова."),
    ("Look behind the wooden cabinet before opening the window.","Загляни за деревянный шкаф, прежде чем открывать окно."),
    ("Press the blue square to open the box.","Нажми синий квадрат, чтобы открыть ящик."),
    ("Open the box","Открой ящик"),
    ("Take exactly 10 silver coins.","Возьми ровно 10 серебряных монет."),
    ("Do not open the quiet workshop door.","Не открывай дверь тихой мастерской."),
    ("The red panel","Красная панель"),
    ("Save!","Сохрани"),
    ("Save.","Сбережение"),
    ("Collect {Count} lamps","Собери {Count} ламп"),
    ("No translation","No translation"),
]

class TestCore(unittest.TestCase):
    def setUp(self):
        self.idx=CacheIndex(PAIRS)

    def test_exact_markup_case(self):
        result=self.idx.lookup("THE QUIET WORKSHOP IS READY!")
        self.assertEqual(result.kind,"exact")
        self.assertEqual(result.russian,"Тихая мастерская готова.")

    def test_wrapped_lines(self):
        result=self.idx.translate_lines(["Look behind the wooden cabinet","before opening the window."])
        self.assertEqual(len(result),1)
        self.assertEqual(result[0].kind,"exact")

    def test_multiple_independent_lines(self):
        results=self.idx.translate_lines(["The red panel", "Open the box"])
        self.assertEqual([x.kind for x in results],["exact","exact"])

    def test_fuzzy_single_character(self):
        result=self.idx.lookup("Look behind the wooden cablnet before opening the window.")
        self.assertEqual(result.kind,"fuzzy")
        self.assertGreater(result.score,.95)

    def test_no_unknown_invention(self):
        self.assertEqual(self.idx.lookup("A completely new phrase unavailable in this database").kind,"unknown")
        self.assertEqual(self.idx.lookup("Press a switch").kind,"unknown")

    def test_numbers_unchanged(self):
        self.assertEqual(self.idx.lookup("Take exactly 11 silver coins.").kind,"unknown")

    def test_negation_guard(self):
        self.assertEqual(self.idx.lookup("Do open the quiet workshop door.").kind,"unknown")

    def test_ambiguity(self):
        self.assertEqual(self.idx.lookup("save").kind,"unknown")

    def test_dynamic_tokens(self):
        self.assertEqual(self.idx.lookup("Collect 3 lamps").kind,"unknown")
        self.assertEqual(self.idx.lookup("No translation").kind,"unknown")

    def test_cache_schema_and_readonly(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"тестовый cache.sqlite3"
            c=sqlite3.connect(p)
            c.execute("create table translations (key text primary key, source text not null, russian text not null, provider text not null, created integer not null)")
            c.executemany("insert into translations values (?,?,?,?,?)",[(str(i),s,t,"test",0) for i,(s,t) in enumerate(PAIRS)])
            c.commit();c.close()
            before=hashlib.sha256(p.read_bytes()).digest()
            idx=CacheIndex.from_file(p)
            self.assertEqual(idx.lookup("The quiet workshop is ready.").russian,"Тихая мастерская готова.")
            self.assertEqual(hashlib.sha256(p.read_bytes()).digest(),before)
            self.assertEqual(idx.source_rows,len(PAIRS))

    def test_json_and_csv(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"input.json"
            p.write_text(json.dumps({"Press the test button.":"Нажми тестовую кнопку."},ensure_ascii=False),encoding="utf-8")
            self.assertEqual(CacheIndex.from_file(p).lookup("Press the test button").kind,"exact")
            p=Path(d)/"input.csv"
            p.write_text("source,russian\nHello there,Привет\n",encoding="utf-8")
            self.assertEqual(CacheIndex.from_file(p).lookup("Hello there").kind,"exact")

    def test_user_observed_ocr(self):
        # Synthetic phrase; no game dialogue.
        idx=CacheIndex([("Well. How’s it flowing?","Что ж, как течёт вода?")])
        r=idx.lookup("Well. How'sit flow•ng?")
        self.assertEqual(r.russian,"Что ж, как течёт вода?")
        self.assertEqual(r.kind,"fuzzy")

    def test_wrapped_partial_match(self):
        idx=CacheIndex([("Well.","Что ж."),("Well. How’s it flowing?","Что ж, как течёт вода?")])
        results=idx.translate_lines(["Well.","How'sit flow•ng?","User ID. 123456789"])
        self.assertEqual([r.russian for r in results],["Что ж, как течёт вода?"])

    def test_uid_noise_filter(self):
        data=["...","User ID. 123456789","User ID","123456789","  Hello there. User ID: 123456789","•","Take 10 apples."]
        self.assertEqual(clean_ocr_lines(data),["Hello there.","Take 10 apples."])

    def test_short_glyph_confusion(self):
        idx=CacheIndex([("We can climb now.","Мы можем подняться сейчас.")])
        self.assertEqual(idx.lookup("We can cllmb now.").kind,"fuzzy")
        self.assertEqual(idx.lookup("We can climb not.").kind,"unknown")

    def test_compact_ambiguity(self):
        idx=CacheIndex([("I am nowhere.","Меня нигде нет."),("I am now here.","Я сейчас здесь.")])
        self.assertEqual(idx.lookup("Iamnowhere").kind,"unknown")

    def test_compact_preserve_numbers(self):
        idx=CacheIndex([("Take 10 coins.","Возьми 10 монет.")])
        self.assertEqual(idx.lookup("Take1 0coins.").kind,"unknown")

    def test_short_ambiguity(self):
        idx=CacheIndex([("The car is low.","Машина низкая."),("The car is iow.","Автомобиль далеко.")])
        # Exact results never replaced by fuzzy matching.
        self.assertEqual(idx.lookup("The car is low.").kind,"exact")
        self.assertEqual(idx.lookup("Thecarislow").russian,"Машина низкая.")

    def test_local_cloud_model_rejected(self):
        with self.assertRaises(ValueError):
            local_model_translate("Test","test:cloud")

def run():
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(TestCore)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()

if __name__=="__main__":
    raise SystemExit(0 if run() else 1)
