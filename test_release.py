"""Public regression suite: all text, data and images are synthetic."""
from pathlib import Path
from tempfile import TemporaryDirectory
import queue, unittest
from unittest.mock import patch
from PIL import Image
from translator_core import CacheIndex, Match
from google_fallback import GoogleFallback
from stable_overlay import StabilityGate, filter_lines, translate_body
import app

class TestGoogle(unittest.TestCase):
    def test_only_unknown_cache_and_privacy(self):
        calls=[]
        with TemporaryDirectory() as d:
            p=Path(d)/"cache.json"
            g=GoogleFallback(p,lambda text:(calls.append(text) or "Перевод"),clock=lambda:1.)
            items=[Match("Known","Известно","exact"),Match("An original new sentence.","An original new sentence.","unknown"),Match("User ID: 123456789","User ID: 123456789","unknown")]
            out=g.apply(items,lambda:True)
            self.assertEqual([x.kind for x in out],["exact","google","unknown"])
            self.assertEqual(calls,["An original new sentence."])
            self.assertNotIn("An original new sentence.",p.read_text())
            g2=GoogleFallback(p,lambda _:self.fail("Unexpected request"),clock=lambda:1.)
            self.assertEqual(g2.translate("An original new sentence.",lambda:True),"Перевод")
            self.assertIsNone(g2.translate("Password: synthetic.",lambda:True))
            self.assertIsNone(g2.translate("New sentence.",lambda:False))
    def test_cooldown(self):
        clock=[0.];calls=[]
        def fail(t):
            calls.append(t)
            raise TimeoutError
        with TemporaryDirectory() as d:
            g=GoogleFallback(Path(d)/"cache.json",fail,lambda:clock[0])
            self.assertIsNone(g.translate("A new line.",lambda:True))
            clock[0]=10
            self.assertIsNone(g.translate("Another new line.",lambda:True))
            self.assertEqual(len(calls),1)
            self.assertGreaterEqual(g.block_until,60)

class TestStability(unittest.TestCase):
    def test_noisy_body_salvage(self):
        lines=["Хеlло, непонятно.","Lina","Please inspect the wooden lantern."]
        clean=filter_lines(lines)
        self.assertEqual(clean,lines[1:])
        idx=CacheIndex([("Please inspect the wooden lantern.","Осмотрите деревянный фонарь.")])
        self.assertEqual(translate_body(idx,clean,True)[0].russian,"Осмотрите деревянный фонарь.")
        self.assertEqual(filter_lines(["Please сome here."]),["Please come here."])
    def test_fragment_consensus_empty(self):
        clock=[0.];gate=StabilityGate(lambda:clock[0])
        def step(lines):
            clock[0]+=1.2
            return gate.observe(lines)[0]
        old=["Lina","Please examine the wooden lantern."]
        self.assertEqual(step(old),"hold");self.assertEqual(step(old),"translate")
        self.assertTrue(gate.accept(old,[Match("x","Осмотрите фонарь.","exact")]))
        for _ in range(5):
            self.assertEqual(step(["Lina","wooden lantern."]),"hold")
            self.assertEqual(step(old),"same")
        self.assertEqual(step(["Lina","Now test the blue dial."]),"hold")
        self.assertEqual(step(["Lina","Now test the blue dail."]),"translate")
        self.assertTrue(gate.accept(["Lina","Now test the blue dial."],[Match("x","Проверьте синюю ручку.","exact")]))
        self.assertEqual([step([]) for _ in range(3)],["hold","hold","hide"])
    def test_deadline(self):
        clock=[0.];gate=StabilityGate(lambda:clock[0])
        out=[]
        for text in ["A large cabinet is here.","Another completely different sentence.","Finally inspect this object."]:
            clock[0]+=1.2;out.append(gate.observe([text])[0])
        self.assertEqual(out,["hold","hold","translate"])
    def test_unknown_not_published(self):
        g=StabilityGate()
        self.assertFalse(g.accept(["Unknown"],[Match("Unknown","Unknown","unknown")]))
        self.assertFalse(g.accept(["x","y"],[Match("x","Русский","exact"),Match("y","y","unknown")]))

class Engine:
    def __init__(self):
        self.image=Image.new("RGB",(300,60),20)
        self.lines=["The lantern is ready."]
        self.calls=0
    def capture(self,_):return self.image
    def recognize(self,_):self.calls+=1;return self.lines

class TestWorker(unittest.TestCase):
    def test_local_then_noisy_body_and_self_capture(self):
        w=app.Worker(queue.Queue());engine=Engine();w.ocr=engine
        w.index=CacheIndex([("The lantern is ready.","Фонарь готов."),("Please turn the blue knob.","Поверните синюю ручку.")])
        with patch.object(app,"game_in_focus",return_value=True),patch.object(app,"foreground_title",return_value="Wuthering Waves"):
            r=w.scan((0,0,300,60),True,True,None,True,False)
            self.assertEqual(r["overlay_action"],"show")
            engine.lines=["Теst, непонятно.","Lin","Please turn the blue knob."]
            engine.image=Image.new("RGB",(300,60),40)
            r=w.scan((0,0,300,60),True,True,None,False,False)
            self.assertEqual(r["matches"][0].russian,"Поверните синюю ручку.")
            self.assertEqual(r["overlay_action"],"show")
        with patch.object(app,"foreground_title",return_value=app.APP_NAME):
            self.assertTrue(w.scan((0,0,300,60),False,True,None,False,True,lambda:True)["paused"])
    def test_without_database_google(self):
        w=app.Worker(queue.Queue());w.ocr=Engine()
        calls=[]
        with TemporaryDirectory() as d:
            w.google=GoogleFallback(Path(d)/"fake-cache.json",lambda t:(calls.append(t) or "Фонарь готов."))
            with patch.object(app,"game_in_focus",return_value=True),patch.object(app,"foreground_title",return_value="Wuthering Waves"):
                self.assertTrue(w.scan((0,0,300,60),True,True,None,True,True,lambda:True)["same"])
                r=w.scan((0,0,300,60),True,True,None,False,True,lambda:True)
                self.assertEqual(r["overlay_action"],"show")
                self.assertEqual(r["matches"][0].kind,"google")
                self.assertEqual(calls,["The lantern is ready."])
                self.assertEqual(w.ocr.calls,1)
if __name__=="__main__":unittest.main()
