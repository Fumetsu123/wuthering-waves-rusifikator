"""Optional, explicitly enabled network fallback. No game resource access."""
from __future__ import annotations
import hashlib, json, os, re, time, urllib.parse, urllib.request, urllib.error
from pathlib import Path

NOTICE = ("Google — неофициальный онлайн-перевод без API-ключа. "
          "Неизвестный английский OCR-текст из выделенной области активной WuWa отправляется Google; "
          "не снимки, не файлы, не весь экран. Не выделяйте чат, профиль, пароли. "
          "Google может ограничить или отключить этот способ; без гарантий и без обхода ограничений. "
          "Можно выключить галочку в любой момент.")
CACHE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WuWaScreenTranslator" / "google_cache.json"
PRIVATE = re.compile(r"(?i)(?:\b(?:user\s*[i1l]d|uid|player\s*id|account\s*id|password|passcode|verification\s*code|one.time\s*code|e.mail|phone\s*number|login|sign.?in|account\s*name|user\s*name|friend\s*code|chat)\b|\b\d(?:[\s-]*\d){6,}\b|\S+@\S+|https?://|www\.|\b(?:\d{1,3}\.){3}\d{1,3}\b)")
ALPHA = re.compile(r"[A-Za-z]")
CYRILLIC = re.compile(r"[А-Яа-яЁё]")
MAX_TEXT = 1200
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def eligible(text):
    return 2<=len(text)<=MAX_TEXT and bool(ALPHA.search(text)) and not PRIVATE.search(text)

def fetch_google(text):
    if not eligible(text):raise ValueError("Небезопасный или слишком длинный текст.")
    url="https://translate.googleapis.com/translate_a/single?"+urllib.parse.urlencode({"client":"gtx","sl":"en","tl":"ru","dt":"t","q":text})
    request=urllib.request.Request(url,headers={"Accept":"application/json"})
    with urllib.request.build_opener(NoRedirect()).open(request,timeout=4) as response:
        payload=json.loads(response.read(65536))
    if not isinstance(payload,list) or not payload or not isinstance(payload[0],list):
        raise ValueError("Неожиданный ответ Google.")
    result="".join(row[0] for row in payload[0] if isinstance(row,list) and row and isinstance(row[0],str)).strip()
    if not CYRILLIC.search(result) or len(result)>4000:
        raise ValueError("Нет русского перевода в ответе Google.")
    return result

class GoogleFallback:
    def __init__(self,path=CACHE,fetch=fetch_google,clock=time.monotonic):
        self.path=Path(path);self.fetch=fetch;self.clock=clock
        self.next_request=0.0;self.block_until=0.0;self.why=""
        self.cache={}
        try:
            data=json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data,dict):
                self.cache={k:v for k,v in list(data.items())[-3000:] if isinstance(k,str) and isinstance(v,str) and CYRILLIC.search(v)}
        except (OSError,ValueError):pass

    def _save(self):
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            temp=self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.cache,ensure_ascii=False),encoding="utf-8")
            temp.replace(self.path)
        except OSError:pass

    def translate(self,text,allowed):
        self.why=""
        if not eligible(text):self.why="Google: строка пропущена (личные данные или длина).";return None
        if not allowed():self.why="Google: только в активной WuWa.";return None
        key=hashlib.sha256(text.encode("utf-8")).hexdigest()
        if key in self.cache:return self.cache[key]
        now=self.clock()
        if now<self.block_until:self.why="Google временно недоступен; пауза после ошибки.";return None
        if now<self.next_request:self.why="Google: слишком частая смена текста.";return None
        self.next_request=now+3.0
        try:
            answer=self.fetch(text)
            if not isinstance(answer,str) or not CYRILLIC.search(answer) or len(answer)>4000:
                raise ValueError("Пустой ответ.")
        except Exception as error:
            code=getattr(error,"code",None)
            self.block_until=self.clock()+(300 if code in (403,429) else 60)
            self.why=("Google ограничил запросы; пауза 5 минут." if code in (403,429) else "Google не ответил; пауза 1 минута.")
            return None
        self.cache[key]=answer
        while len(self.cache)>3000:self.cache.pop(next(iter(self.cache)))
        self._save()
        return answer

    def apply(self,matches,allowed):
        self.why=""
        from translator_core import Match
        # Request only unknown, eligible text, never matched translations.
        ids=[i for i,m in enumerate(matches) if m.kind=="unknown" and eligible(m.original)]
        if not ids:return matches
        joined="\n".join(matches[i].original for i in ids)
        if len(joined)>MAX_TEXT:self.why="Google: выделите меньший блок текста.";return matches
        answer=self.translate(joined,allowed)
        if answer is None:return matches
        pieces=[p.strip() for p in answer.splitlines() if p.strip()]
        if len(pieces)==len(ids):
            out=list(matches)
            for i,ru in zip(ids,pieces):out[i]=Match(matches[i].original,ru,"google")
            return out
        # Never guess line alignment when translator changes paragraph breaks.
        out=[]
        for i,m in enumerate(matches):
            if i==ids[0]:out.append(Match(joined,answer,"google"))
            if i not in ids:out.append(m)
        return out
