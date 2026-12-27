"""OCR stability, fragment suppression and optional heading handling."""
from __future__ import annotations
from pathlib import Path
import difflib,re,time
from collections import deque

def filter_lines(lines):
    from translator_core import clean_ocr_lines
    clean=[]
    for line in clean_ocr_lines(lines):
        # English OCR source: never treat Russian translation / Russian UI
        # leftovers as English, even when OCR mixed Latin and Cyrillic.
        latin=len(re.findall(r"[A-Za-z]",line));cyr=len(re.findall(r"[\u0400-\u052f]",line))
        if cyr:
            # Recover a few visually identical glyphs in otherwise English OCR.
            # A predominantly Russian/gibberish line is not reliable English.
            if latin<max(4,3*cyr):continue
            corrected=line.translate(str.maketrans("АВЕКМНОРСТУХаеорсухІі","ABEKMHOPCTYXaeopcyxIi"))
            if re.search(r"[\u0400-\u052f]",corrected):continue
            line=corrected
        if not re.search(r"[A-Za-z]{2,}",line):continue
        if re.search(r"(?i)\b(?:ocr|google|ollama|wuwascreentranslator)\s*:",line):continue
        clean.append(line)
    return clean

def split_speaker(lines):
    """Treat a short isolated heading/name before substantive body as optional."""
    if len(lines)>1:
        first=lines[0].strip()
        rest=" ".join(lines[1:])
        if len(rest)>=18 and len(first)<=28 and re.fullmatch(r"[A-Za-z][A-Za-z' -]*", first) and len(first.split())<=2:
            return [first],list(lines[1:])
    return [],list(lines)

def signature(lines):
    from translator_core import normalized,OCR_DOT,printable
    _,body=split_speaker(lines)
    return re.sub(r"\s+","",normalized(OCR_DOT.sub("i",printable(" ".join(body)))))

def similar(a,b):
    if a==b:return True
    if not a or not b or min(len(a),len(b))<18:return False
    if re.findall(r"\d+",a)!=re.findall(r"\d+",b):return False
    from translator_core import likely_ocr_edit
    return likely_ocr_edit(a,b) and difflib.SequenceMatcher(None,a,b,autojunk=False).ratio()>=.95

def consistent(a,b):
    if a==b:return True
    if not a or not b or min(len(a),len(b))<10:return False
    if abs(len(a)-len(b))>max(3,.22*max(len(a),len(b))):return False
    if re.findall(r"\d+",a)!=re.findall(r"\d+",b):return False
    return difflib.SequenceMatcher(None,a,b,autojunk=False).ratio()>=.84

def shrinking(new,old):
    if not new or not old or len(new)>=len(old)*.78:return False
    if new in old:return True
    if len(new)<5:return False
    matched=sum(b.size for b in difflib.SequenceMatcher(None,new,old,autojunk=False).get_matching_blocks())
    return matched/len(new)>=.93

class StabilityGate:
    def __init__(self,clock=time.monotonic):
        self.clock=clock;self.reset()
    def reset(self):
        self.accepted=""
        self.pending=""
        self.pending_lines=[]
        self.hits=0;self.since=0.;self.empty=0
        self.window_since=None;self.history=deque(maxlen=3)
        self.attempted={};self.visible=False
        self.raw_digest=None;self.raw_lines=[]
    def _clear_window(self):
        self.pending="";self.hits=0
        self.window_since=None;self.history.clear()
    def observe(self,lines):
        now=self.clock();sig=signature(lines)
        if not sig:
            self.empty+=1;self._clear_window()
            if self.empty>=3:
                self.accepted="";self.attempted.clear()
                if self.visible:self.visible=False;return "hide",[]
            return "hold",[]
        self.empty=0
        if similar(sig,self.accepted):
            self._clear_window();return "same",[]
        is_fragment=shrinking(sig,self.accepted)
        if consistent(sig,self.pending):
            self.hits+=1
        else:self.hits=1;self.since=now
        self.pending=sig
        if is_fragment:
            # Full accepted subtitle still contains this fragment. Hold it
            # while OCR intermittently drops a line; only sustained fragments
            # can become genuinely new shorter dialogue.
            self.window_since=None;self.history.clear()
            if self.hits<5 or now-self.since<3.5:return "hold",[]
            chosen=(sig,list(lines),now)
            duration=now-self.since
        else:
            if self.window_since is None:self.window_since=now
            self.history.append((sig,list(lines),now))
            duration=now-self.window_since
            cluster=[x for x in self.history if consistent(sig,x[0])]
            if len(cluster)>=2:
                # Best complete candidate among recent similar readings.
                chosen=max(cluster,key=lambda x:(len(x[0]),x[2]))
            elif duration>=2.2:
                # Deadline: no consensus; prefer latest actual body, not
                # unrelated older long subtitle. A recent strict expansion
                # of the latest OCR may be a more complete candidate.
                chosen=self.history[-1]
                for x in self.history:
                    if shrinking(sig,x[0]) and consistent(sig,x[0]):
                        if len(x[0])>len(chosen[0]):chosen=x
            else:return "hold",[]
        key,source,_=chosen
        # Avoid repeated requests under OCR jitter. An exact accepted reading
        # or a single deferred local-throttle retry is the only fast recheck.
        # Similar failed attempts are ignored unless a materially new body
        # arrives; clear them when a new full translation is accepted.
        equivalent=next((k for k in self.attempted if not k.startswith("retry:") and consistent(key,k)),None)
        if equivalent is not None:
            retry=self.attempted[equivalent]
            if retry is not None and now>=retry:
                self.attempted[equivalent]=None
                self.attempted[key]=None
                return "translate",source
            if self.visible and duration>=8:
                self.visible=False;self.accepted="";return "hide",[]
            return "hold",[]
        self.attempted[key]=None
        if len(self.attempted)>128:self.attempted.pop(next(iter(self.attempted)))
        return "translate",source
    def quick_local(self,lines):
        sig=signature(lines)
        return bool(len(sig)>=14 and not similar(sig,self.accepted) and not shrinking(sig,self.accepted))

    def accept(self,lines,matches,error=""):
        sig=signature(lines)
        full=bool(matches) and all(m.kind in ("exact","fuzzy","google","model") and bool(m.russian.strip()) for m in matches)
        if full:
            self.accepted=sig;self._clear_window();self.visible=True;self.attempted.clear()
            return True
        if "слишком частая" in error and self.attempted.get(sig) is None:
            marker="retry:"+sig
            if marker not in self.attempted:
                self.attempted[marker]=None;self.attempted[sig]=self.clock()+3.2
        return False

def translate_body(index,lines,fuzzy):
    """Optional heading never blocks a fully matched dialogue body."""
    heading,body=split_speaker(lines)
    from translator_core import Match
    # Prefer the normal index matcher to preserve original markup/line joining.
    combined=index.translate_lines(lines,fuzzy)
    if not heading:return combined
    if combined and all(m.kind=="exact" for m in combined):return combined
    matches=index.translate_lines(body,fuzzy)
    label=index.translate_lines(heading,fuzzy)
    if matches and all(m.kind!="unknown" for m in matches):
        return label+matches if label and all(m.kind!="unknown" for m in label) else matches
    if combined and all(m.kind!="unknown" for m in combined):return combined
    if label and all(m.kind!="unknown" for m in label):return label+matches
    return matches
