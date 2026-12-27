"""WuWa Screen Translator — a separate local Windows app."""
from __future__ import annotations
import argparse
import concurrent.futures
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from translator_core import CacheIndex, Match, local_model_translate
from ocr_diagnostics import run_test,TEST_TEXT,TEST_TIMEOUT
from google_fallback import GoogleFallback, NOTICE, eligible
from stable_overlay import StabilityGate, filter_lines, translate_body
from win_ocr import WinOcr, bounds, enable_dpi_awareness, foreground_title, game_in_focus, position, window_style

APP_NAME = "WuWa Screen Translator"
BG="#17212b"; CARD="#22313e"; FG="#e9f1fb"; SUB="#aebdcd"; ACC="#58d2bc"
SETTINGS = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WuWaScreenTranslator" / "settings.json"

def load_settings():
    try:
        value=json.loads(SETTINGS.read_text(encoding="utf-8"))
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):
        return {}

def save_settings(data):
    SETTINGS.parent.mkdir(parents=True,exist_ok=True)
    f=SETTINGS.with_suffix(".tmp")
    f.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
    f.replace(SETTINGS)

def valid_region(region):
    if not isinstance(region,(list,tuple)) or len(region)!=4 or not all(isinstance(v,int) for v in region):
        return False
    a,b,c,d=region
    x,y,r,s=bounds()
    return x<=a<c<=r and y<=b<d<=s and c-a>=60 and d-b>=25

def monitor_bounds(rect):
    user32=ctypes.windll.user32
    class MonitorInfo(ctypes.Structure):
        _fields_=[("cbSize",wintypes.DWORD),("rcMonitor",wintypes.RECT),("rcWork",wintypes.RECT),("dwFlags",wintypes.DWORD)]
    user32.MonitorFromRect.argtypes=[ctypes.POINTER(wintypes.RECT),wintypes.DWORD]
    user32.MonitorFromRect.restype=wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes=[wintypes.HANDLE,ctypes.POINTER(MonitorInfo)]
    user32.GetMonitorInfoW.restype=wintypes.BOOL
    handle=user32.MonitorFromRect(ctypes.byref(wintypes.RECT(*rect)),2)
    info=MonitorInfo();info.cbSize=ctypes.sizeof(info)
    if handle and user32.GetMonitorInfoW(handle,ctypes.byref(info)):
        r=info.rcMonitor
        return r.left,r.top,r.right,r.bottom
    return bounds()

class Worker:
    """One thread owns WinRT & SQLite-derived index. No Tk calls here."""
    def __init__(self,events):
        self.events=events
        self.index=CacheIndex([])
        self.ocr=None
        self.last_digest=None
        self.last_lines=None
        self.last_matches=None
        self.last_options=None
        self.google=GoogleFallback()
        self.stability=StabilityGate()
        self.local_results={}
        self.last_model_error=""
    def load(self,path):
        idx=CacheIndex.from_file(Path(path),lambda n:self.events.put(("progress",n)))
        CacheIndex.lookup.cache_clear()
        self.index=idx
        self.reset()
        return idx.linked,idx.source_rows,idx.skipped
    def reset(self):
        self.stability.reset()
        self.last_digest=self.last_lines=self.last_matches=self.last_options=None
        self.local_results.clear()
        self.last_model_error=""
    def engine(self):
        if self.ocr is None:
            self.ocr=WinOcr()
        return self.ocr
    def test_ocr(self,progress=lambda message:None):
        from PIL import Image,ImageDraw,ImageFont
        progress("1/3: Создаю независимую тестовую картинку…")
        image=Image.new("RGB",(900,140),"#fff")
        draw=ImageDraw.Draw(image)
        try:font=ImageFont.truetype(str(Path(os.environ.get("WINDIR",r"C:\Windows"))/"Fonts"/"arial.ttf"),36)
        except OSError:font=ImageFont.load_default(size=36)
        draw.text((30,35),TEST_TEXT,font=font,fill="#111")
        progress("2/3: Подключаю английский Windows OCR…")
        engine=self.engine()
        progress("3/3: Распознаю тестовую картинку…")
        return engine.recognize(image)
    def scan(self,region,game_only,fuzzy,model,force=False,google=False,google_allowed=lambda:False):
        if foreground_title().casefold().startswith(APP_NAME.casefold()):
            return {"paused":True,"observed":[],"reason":"Окно переводчика активно; захват остановлен."}
        if game_only and not game_in_focus():
            return {"paused":True,"observed":[],"reason":"Ожидание активной игры."}
        image=self.engine().capture(region)
        # Exact thumbnail digest prevents redundant OCR on unchanged frames.
        digest=hashlib.blake2b(image.convert("L").resize((max(24,min(512,image.width//2)),max(12,min(180,image.height//2)))).tobytes(),digest_size=16).digest()
        options=(fuzzy, model,google)
        if force:self.stability.reset()
        # Identical screenshot still counts as a valid second/third capture;
        # reuse OCR only for identical frame fingerprints.
        if digest==self.stability.raw_digest:
            raw=self.stability.raw_lines
        else:
            raw=filter_lines(self.engine().recognize(image))
            self.stability.raw_digest=digest;self.stability.raw_lines=raw
        if foreground_title().casefold().startswith(APP_NAME.casefold()):
            return {"paused":True,"observed":[],"reason":"Окно переводчика активно; захват остановлен."}
        if game_only and not game_in_focus():
            return {"paused":True,"observed":[],"reason":"Ожидание активной игры."}
        decision,lines=self.stability.observe(raw)
        if decision=="hide":
            return {"lines":raw,"matches":[],"model_error":"","overlay_action":"hide","observed":raw}
        if decision!="translate":
            if decision=="hold" and self.stability.quick_local(raw):
                # If local base already gives a complete high-confidence body,
                # do not make the user wait for a second OCR. No network here.
                candidate=translate_body(self.index,raw,fuzzy)
                if candidate and all(m.kind=="exact" or (m.kind=="fuzzy" and m.score>=.92) for m in candidate):
                    self.stability.accept(raw,candidate)
                    return {"lines":raw,"matches":candidate,"model_error":"","overlay_action":"show","observed":raw}
            return {"same":True,"observed":raw}
        matches=translate_body(self.index,lines,fuzzy)
        self.last_model_error=""
        if model and game_in_focus() and google_allowed() and any(m.kind=="unknown" for m in matches):
            # One request per newly encountered screen, not continuous requests.
            unknown=[m.original for m in matches if m.kind=="unknown" and eligible(m.original)]
            joined="\n".join(unknown)
            if joined and len(joined)<=900:
                key=(model,joined)
                if key not in self.local_results:
                    try:
                        self.local_results[key]=local_model_translate(joined,model)
                    except (OSError,ValueError,RuntimeError) as error:
                        self.last_model_error=str(error)[:160]
                        self.local_results[key]=None
                    if len(self.local_results)>256:
                        self.local_results.pop(next(iter(self.local_results)))
                answer=self.local_results[key]
                if answer:
                    if len(unknown)==1:
                        matches=[Match(m.original,answer,"model") if m.kind=="unknown" and eligible(m.original) else m for m in matches]
                    else:
                        # Keep exact results in their original order; append the explicitly
                        # marked local translation as one block rather than guess alignment.
                        matches=[m for m in matches if m.kind!="unknown" or not eligible(m.original)]+[Match(joined,answer,"model")]
        if google and google_allowed() and game_in_focus() and any(m.kind=="unknown" for m in matches):
            matches=self.google.apply(matches,lambda:google_allowed() and game_in_focus())
            if self.google.why:self.last_model_error=self.google.why
        self.last_digest=digest
        self.last_lines=lines
        self.last_matches=matches
        self.last_options=options
        full=self.stability.accept(lines,matches,self.last_model_error)
        return {"lines":lines,"matches":matches,"model_error":self.last_model_error,"overlay_action":"show" if full else "hold","observed":raw}

class Hotkeys:
    """OS-registered shortcuts only, no input hooks or injected keystrokes."""
    def __init__(self,events):
        self.events=events
        self.stop_event=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True)
        self.thread.start()
    def run(self):
        api=ctypes.windll.user32
        api.RegisterHotKey.argtypes=[wintypes.HWND,ctypes.c_int,wintypes.UINT,wintypes.UINT]
        api.UnregisterHotKey.argtypes=[wintypes.HWND,ctypes.c_int]
        api.PeekMessageW.argtypes=[ctypes.POINTER(wintypes.MSG),wintypes.HWND,wintypes.UINT,wintypes.UINT,wintypes.UINT]
        registered=[]
        msg=wintypes.MSG()
        api.PeekMessageW(ctypes.byref(msg),None,0,0,0)
        for id_,key in [(1,0x5A),(2,0x58)]:
            if api.RegisterHotKey(None,id_,0x4000|0x0004|0x0002,key):
                registered.append(id_)
        if len(registered)!=2:
            self.events.put(("hotkey_error","Горячая клавиша занята. Кнопки в окне работают."))
        try:
            while not self.stop_event.wait(.05):
                while api.PeekMessageW(ctypes.byref(msg),None,0x0312,0x0312,1):
                    self.events.put(("hotkey",int(msg.wParam)))
        finally:
            for id_ in registered:api.UnregisterHotKey(None,id_)
    def close(self):
        self.stop_event.set()

class App:
    def __init__(self,root):
        self.root=root
        self.config=load_settings()
        self.events=queue.Queue()
        self.executor=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix="wuwa-local")
        self.worker=Worker(self.events)
        self.future=None;self.future_kind=None;self.future_gen=0
        self.test_started=None
        self.generation=0;self.running=False;self.selecting=False;self.closed=False
        self.next_scan=0.0;self.cached_matches=[];self.last_result=None;self.force=True
        self.region=self.config.get("region")
        if not valid_region(self.region):self.region=None
        path=self.config.get("db","")
        if not path or not Path(path).is_file():
            path=""
        self.db_path=tk.StringVar(value=path)
        self.game_only=tk.BooleanVar(value=self.config.get("game_only",True))
        self.fuzzy=tk.BooleanVar(value=self.config.get("fuzzy",True))
        self.use_google=tk.BooleanVar(value=False) # explicit online opt-in each session
        self.use_model=tk.BooleanVar(value=False) # require deliberate opt-in each run
        self.model=tk.StringVar(value=str(self.config.get("model","qwen2.5:7b")))
        self.font_size=tk.IntVar(value=min(34,max(14,int(self.config.get("font_size",22)))))
        self.interval=tk.DoubleVar(value=min(5,max(.65,float(self.config.get("interval",1.0)))))
        self.status=tk.StringVar(value="Выберите источник перевода и область субтитров.")
        self.region_text=tk.StringVar(value=self._region_desc())
        self.capture_info=tk.StringVar(value="OCR: пауза.")
        self.db_info=tk.StringVar(value="Локальная база необязательна. При её отсутствии включите Google или Ollama.")
        self.root.title(APP_NAME+"  •  v1.3.0")
        self.root.configure(bg=BG);self.root.geometry("760x730")
        self.root.minsize(650,650); self.root.protocol("WM_DELETE_WINDOW",self.close)
        self.setup_ui()
        self.setup_overlay()
        self.hotkeys=Hotkeys(self.events)
        if self.db_path.get():self.root.after(150,self.load_database)
        self.root.after(80,self.tick)

    def label(self,parent,text,size=10,color=FG,**kwargs):
        return tk.Label(parent,text=text,font=("Segoe UI",size),bg=BG,fg=color,**kwargs)

    def setup_ui(self):
        outer=tk.Frame(self.root,bg=BG,padx=22,pady=18);outer.pack(fill="both",expand=True)
        self.label(outer,"WUWA  /  ЭКРАННЫЙ ПЕРЕВОДЧИК",17,ACC,anchor="w").pack(fill="x")
        self.label(outer,"Обычный захват области экрана · перевод из локального кэша · без модов",10,SUB,anchor="w",wraplength=665,justify="left").pack(fill="x",pady=(4,16))
        self.label(outer,"1  ЛОКАЛЬНАЯ БАЗА (НЕОБЯЗАТЕЛЬНО)",11,ACC,anchor="w").pack(fill="x")
        row=ttk.Frame(outer);row.pack(fill="x",pady=(7,4))
        ttk.Entry(row,textvariable=self.db_path).pack(side="left",fill="x",expand=True)
        ttk.Button(row,text="Обзор…",command=self.browse).pack(side="left",padx=(8,0))
        ttk.Button(row,text="Загрузить",command=self.load_database).pack(side="left",padx=(8,0))
        tk.Label(outer,textvariable=self.db_info,bg=BG,fg=SUB,font=("Segoe UI",10),anchor="w").pack(fill="x",pady=(0,12))
        self.label(outer,"2  ОБЛАСТЬ И УПРАВЛЕНИЕ",11,ACC,anchor="w").pack(fill="x")
        row=tk.Frame(outer,bg=BG);row.pack(fill="x",pady=6)
        ttk.Button(row,text="Выбрать область",command=self.select_region).pack(side="left")
        ttk.Button(row,text="Старт / пауза",command=self.toggle).pack(side="left",padx=8)
        self.test_button=ttk.Button(row,text="Тест OCR",command=self.test)
        self.test_button.pack(side="left")
        tk.Label(outer,textvariable=self.region_text,bg=BG,fg=SUB,font=("Segoe UI",10),anchor="w").pack(fill="x")
        tk.Label(outer,textvariable=self.capture_info,bg=BG,fg=SUB,font=("Segoe UI",9),anchor="w",wraplength=665,justify="left").pack(fill="x")
        self.label(outer,"Ctrl+Shift+Z — старт/пауза   •   Ctrl+Shift+X — новая область",9,SUB,anchor="w").pack(fill="x",pady=(2,8))
        row=tk.Frame(outer,bg=BG);row.pack(fill="x")
        ttk.Checkbutton(row,text="Только когда WuWa активна",variable=self.game_only,command=self.change_options).pack(side="left")
        ttk.Checkbutton(row,text="Учитывать небольшие ошибки OCR",variable=self.fuzzy,command=self.change_options).pack(side="left",padx=14)
        row=tk.Frame(outer,bg=BG);row.pack(fill="x",pady=7)
        self.label(row,"Размер текста:",10,SUB).pack(side="left")
        ttk.Spinbox(row,from_=14,to=34,textvariable=self.font_size,width=5,command=self.change_options).pack(side="left",padx=(4,12))
        self.label(row,"Интервал (сек.):",10,SUB).pack(side="left")
        ttk.Spinbox(row,from_=.65,to=5.0,increment=.15,textvariable=self.interval,width=6,command=self.change_options).pack(side="left",padx=5)
        self.label(outer,"3  НЕИЗВЕСТНЫЕ СТРОКИ",11,ACC,anchor="w").pack(fill="x",pady=(9,4))
        row=tk.Frame(outer,bg=BG);row.pack(fill="x",pady=(2,6))
        ttk.Checkbutton(row,text="Локальный Ollama (необязательно)",variable=self.use_model,command=self.confirm_model).pack(side="left")
        ttk.Entry(row,textvariable=self.model).pack(side="left",fill="x",expand=True,padx=(12,0))
        ttk.Checkbutton(outer,text="Google для пропусков (интернет, неофициальный)",variable=self.use_google,command=self.confirm_google).pack(anchor="w")
        self.label(outer,"Google получает только неизвестный OCR-текст активной игры. Не выделяйте чат/профиль.",9,SUB,wraplength=665,justify="left",anchor="w").pack(fill="x",pady=(0,6))
        self.label(outer,"Последний распознанный текст / перевод",10,ACC,anchor="w").pack(fill="x")
        self.preview=tk.Text(outer,height=8,bg=CARD,fg=FG,relief="flat",wrap="word",font=("Segoe UI",10),padx=12,pady=8,state="disabled")
        self.preview.pack(fill="both",expand=True,pady=(4,8))
        tk.Label(outer,textvariable=self.status,bg=BG,fg=ACC,wraplength=660,anchor="w",justify="left",font=("Segoe UI",10)).pack(fill="x")
        

    def setup_overlay(self):
        self.overlay=tk.Toplevel(self.root)
        self.overlay.withdraw();self.overlay.overrideredirect(True);self.overlay.configure(bg="#111d28")
        self.overlay.attributes("-topmost",True);self.overlay.attributes("-alpha",.94)
        self.overlay_label=tk.Label(self.overlay,bg="#111d28",fg="#f4f8ff",font=("Segoe UI",22,"bold"),justify="center",wraplength=700,padx=18,pady=12)
        self.overlay_label.pack(fill="both",expand=True)
        self.overlay.update_idletasks()
        window_style(self.overlay,True)

    def _region_desc(self):
        if not self.region:return "Область не выбрана."
        a,b,c,d=self.region
        return f"Область: {c-a} × {d-b} пикселей (позиция {a}, {b}). Сохранится."

    def write_config(self):
        try:
            interval=min(5,max(.65,float(self.interval.get())))
            size=min(34,max(14,int(self.font_size.get())))
            save_settings({"db":self.db_path.get(),"region":self.region,"game_only":self.game_only.get(),
                "fuzzy":self.fuzzy.get(),"font_size":size,"interval":interval,"model":self.model.get(),"google":False})
        except (OSError,ValueError,tk.TclError):
            pass

    def change_options(self):
        self.generation+=1;self.force=True;self.cached_matches=[]
        self.overlay.withdraw();self.write_config()

    def confirm_google(self):
        if self.use_google.get() and not messagebox.askyesno(APP_NAME,NOTICE+"\n\nВключить?",parent=self.root):
            self.use_google.set(False)
        self.change_options()

    def confirm_model(self):
        if self.use_model.get():
            if not messagebox.askyesno(APP_NAME,"Программа будет отправлять только неизвестный распознанный текст в локальный Ollama (127.0.0.1). Убедитесь, что выбрана локальная, не облачная модель. Включить?"):
                self.use_model.set(False)
        self.change_options()

    def browse(self):
        selected=filedialog.askopenfilename(title="Выберите data/cache.sqlite3 (или CSV / TSV / JSON)",
            filetypes=[("База переводов","*.sqlite3 *.sqlite *.db *.json *.csv *.tsv"),("Все файлы","*.*")])
        if selected:
            self.db_path.set(selected); self.load_database()

    def submit(self,kind,func,*args):
        if self.future is not None:return False
        self.future_kind=kind;self.future_gen=self.generation
        self.future=self.executor.submit(func,*args)
        return True

    def load_database(self):
        path=Path(self.db_path.get().strip())
        if not path.is_file():
            self.status.set("Выберите существующий data/cache.sqlite3, который создал WuWaRu.")
            return
        if self.future is not None:
            self.status.set("Сначала дождитесь окончания текущей операции.")
            return
        self.pause("Загружаю кэш. На большой базе это займёт несколько секунд.")
        self.db_info.set("Индексирую строки…")
        self.submit("load",self.worker.load,str(path))
        self.write_config()

    def test(self):
        if self.test_started is not None:return
        self.pause("Проверяю английский Windows OCR; база и игровая область не нужны.")
        self.test_started=time.monotonic()
        self.test_button.configure(text="OCR: 0 с…",state="disabled")
        # Independent supervised process: never wait for the indexer or game capture.
        def diagnose():
            self.events.put(("ocr_test_result",run_test()))
        threading.Thread(target=diagnose,daemon=True,name="ocr-diagnostic-supervisor").start()

    def finish_test(self,ok,details):
        self.test_started=None
        self.test_button.configure(text="Тест OCR",state="normal")
        label="OCR работает. Тест пройден." if ok else "OCR не прошёл тест. См. подробности."
        self.status.set(label)
        self.preview.configure(state="normal");self.preview.delete("1.0","end")
        self.preview.insert("1.0",label+"\n\n"+details)
        self.preview.configure(state="disabled")
        self.root.deiconify();self.root.lift()
        # A visible result even if the status line was off-screen.
        show=messagebox.showinfo if ok else messagebox.showerror
        show("Результат теста OCR",label+"\n\n"+details[:1500],parent=self.root)

    def pause(self,text="Приостановлено."):
        self.running=False;self.generation+=1;self.force=True
        self.cached_matches=[];self.overlay.withdraw();self.status.set(text)
        self.capture_info.set("OCR: пауза.")

    def toggle(self):
        if self.selecting:return
        if self.running:
            self.pause()
            return
        if not self.region or not valid_region(self.region):
            self.select_region();return
        if self.future is not None and self.future_kind=="load":
            self.status.set("Подождите загрузки базы.");return
        if not self.worker.index.linked and not (self.use_model.get() or self.use_google.get()):
            self.status.set("Выберите свою базу или включите Google / локальный Ollama.");return
        self.running=True;self.generation+=1;self.force=True;self.next_scan=0
        self.cached_matches=[];self.write_config()
        self.status.set("Работаю. Вернитесь в WuWa. Ctrl+Shift+Z — пауза.")
        self.capture_info.set("OCR: захват включён.")
        self.root.iconify()

    def select_region(self):
        if self.selecting:return
        self.pause("Выберите только область английских субтитров.")
        self.selecting=True;self.overlay.withdraw();self.root.lower()
        # Let game regain visual focus before selector appears.
        self.root.after(300,self._selector)

    def _selector(self):
        x,y,r,s=bounds()
        selector=tk.Toplevel(self.root)
        selector.overrideredirect(True);selector.attributes("-topmost",True);selector.attributes("-alpha",.40)
        selector.configure(bg="#0b1720")
        selector.geometry(f"{r-x}x{s-y}+0+0")
        selector.update_idletasks();position(selector,x,y,r-x,s-y)
        canvas=tk.Canvas(selector,background="#172b3b",highlightthickness=0,cursor="crosshair")
        canvas.pack(fill="both",expand=True)
        canvas.create_text((r-x)//2,40,text="Выделите прямоугольник с английскими субтитрами  •  Esc — отмена",fill="white",font=("Segoe UI",21,"bold"))
        holder={"start":None,"box":None}
        def begin(event):
            holder["start"]=(event.x_root,event.y_root)
            holder["box"]=canvas.create_rectangle(event.x,event.y,event.x,event.y,outline="#43ffce",width=4)
        def move(event):
            if holder["start"] is not None:
                ax,ay=holder["start"];canvas.coords(holder["box"],ax-x,ay-y,event.x_root-x,event.y_root-y)
        def finish(event=None):
            if event is not None and holder["start"] is not None:
                ax,ay=holder["start"];bx,by=event.x_root,event.y_root
                candidate=[min(ax,bx),min(ay,by),max(ax,bx),max(ay,by)]
                if valid_region(candidate):
                    # An overlay must have room outside its OCR region.
                    mx,my,mr,mb=monitor_bounds(candidate)
                    if candidate[1]-my<75 and mb-candidate[3]<75:
                        self.status.set("Область слишком высокая: оставьте хотя бы 75 px сверху или снизу.")
                    else:
                        self.region=candidate;self.region_text.set(self._region_desc())
                        self.status.set("Область сохранена. Нажмите Старт или Ctrl+Shift+Z.")
                        self.write_config()
                else:self.status.set("Область слишком маленькая, попробуйте ещё раз.")
            self.selecting=False
            selector.destroy()
            self.root.deiconify()
            self.root.lift()
        canvas.bind("<ButtonPress-1>",begin);canvas.bind("<B1-Motion>",move);canvas.bind("<ButtonRelease-1>",finish)
        selector.bind("<Escape>",lambda event:finish())
        selector.focus_force()

    def show(self,matches):
        if not matches or not self.region:
            self.overlay.withdraw();return
        # Only clean, completely translated text. Never publish unknown text,
        # provider names or intermediate status in the overlay.
        if any(m.kind not in ("exact","fuzzy","google","model") for m in matches):
            return
        lines=[m.russian for m in matches if m.russian.strip()]
        text="\n".join(lines)
        if len(text)>1350:text=text[:1340]+"…"
        a,b,c,d=self.region
        mx,my,mr,mb=monitor_bounds(self.region)
        top_offset=20
        room_above=b-my-top_offset-10;room_below=mb-d-20
        side_above=room_above>=180 or room_above>=room_below
        available=room_above if side_above else room_below
        if available<65:
            self.overlay.withdraw();self.status.set("Нет места для перевода вне области. Выберите более узкую область.");return
        width=min(max(c-a,400),mr-mx-20)
        size=min(34,max(14,int(self.font_size.get())))
        self.overlay_label.config(text=text,wraplength=width-36,font=("Segoe UI",size,"bold"))
        self.overlay.update_idletasks()
        height=self.overlay_label.winfo_reqheight()
        # Fit outside the capture area, never read our own overlay.
        while height>available and size>14:
            size-=1;self.overlay_label.config(font=("Segoe UI",size,"bold"));self.overlay.update_idletasks()
            height=self.overlay_label.winfo_reqheight()
        if height>available:
            # Show only as much as fits, preserve full result in the main window.
            excerpt=text
            while height>available and len(excerpt)>40:
                excerpt=excerpt[:int(len(excerpt)*.76)]
                self.overlay_label.config(text=excerpt+"…");self.overlay.update_idletasks()
                height=self.overlay_label.winfo_reqheight()
        if height>available:
            self.overlay.withdraw();return
        xx=max(mx+10,min(a+(c-a-width)//2,mr-width-10))
        yy=my+top_offset if side_above else mb-height-10
        self.overlay.geometry(f"{width}x{height}")
        self.overlay.update_idletasks()
        window_style(self.overlay,True)
        position(self.overlay,xx,yy,width,height)
        if not self.overlay.winfo_viewable():
            self.overlay.deiconify()
            window_style(self.overlay,True)
            position(self.overlay,xx,yy,width,height)

    def render_preview(self,matches,lines):
        names={"exact":"база","fuzzy":"примерно","unknown":"нет в базе","model":"локальная модель","google":"Google (онлайн)"}
        text="OCR: "+" / ".join(lines)+"\n\n"
        for m in matches:
            label=names[m.kind]+(f" {m.score*100:.0f}%" if m.kind=="fuzzy" else "")
            text+=f"[{label}] {m.russian}\n"
        self.preview.configure(state="normal");self.preview.delete("1.0","end");self.preview.insert("1.0",text);self.preview.configure(state="disabled")

    def tick(self):
        if self.closed:return
        while True:
            try:kind,data=self.events.get_nowait()
            except queue.Empty:break
            if kind=="progress":self.db_info.set(f"Обработано {data:,} строк…".replace(","," "))
            elif kind=="hotkey":self.toggle() if data==1 else self.select_region()
            elif kind=="hotkey_error":self.status.set(data)
            elif kind=="ocr_test_result":self.finish_test(*data)
        if self.test_started is not None:
            elapsed=int(time.monotonic()-self.test_started)
            self.test_button.configure(text=f"OCR: {elapsed} с…")
        if self.future and self.future.done():
            future=self.future;kind=self.future_kind;gen=self.future_gen
            self.future=None
            try:
                payload=future.result()
                if kind=="load":
                    count,rows,skipped=payload
                    self.db_info.set(f"Готово: {count:,} ключей из {rows:,} строк (без неоднозначных / переменных).".replace(","," "))
                    self.status.set("База готова. Выберите область и нажмите Старт.")
                    self.force=True
                elif kind=="scan" and gen==self.generation and self.running:
                    observed=" / ".join(payload.get("observed",[]))
                    self.capture_info.set("OCR: "+(payload.get("reason") or observed[:150] or "текст не обнаружен"))
                    if payload.get("paused"):
                        self.overlay.withdraw();self.force=True
                    elif not payload.get("same"):
                        self.render_preview(payload["matches"],payload["lines"])
                        action=payload.get("overlay_action")
                        if action=="hide":
                            self.cached_matches=[];self.overlay.withdraw()
                        elif action=="show":
                            self.cached_matches=payload["matches"]
                            if not self.game_only.get() or game_in_focus():self.show(self.cached_matches)
                        counts= {k:sum(m.kind==k for m in self.cached_matches) for k in ("exact","fuzzy","unknown","model","google")}
                        self.status.set(f"База {counts['exact']} · ≈ {counts['fuzzy']} · AI {counts['model']} · Google {counts['google']} · неизвестно {counts['unknown']}"+(" | "+payload["model_error"] if payload.get("model_error") else ""))
            except Exception as error:
                if kind=="load":self.db_info.set("Не удалось загрузить базу.")
                if kind=="scan":
                    self.pause()
                    self.root.deiconify()
                self.status.set("Ошибка: "+str(error)[:270])
        if self.running and not self.selecting:
            permitted=not self.game_only.get() or game_in_focus()
            if not permitted:
                self.overlay.withdraw();self.force=True
                self.capture_info.set("OCR: ожидание активной игры.")
            elif self.future is None and time.monotonic()>=self.next_scan:
                try:
                    interval=min(5,max(.65,float(self.interval.get())))
                    self.next_scan=time.monotonic()+interval
                    model=self.model.get().strip() if self.use_model.get() else None
                    if self.submit("scan",self.worker.scan,tuple(self.region),self.game_only.get(),self.fuzzy.get(),model,self.force,self.use_google.get(),lambda gen=self.generation:self.running and not self.closed and self.generation==gen):
                        self.force=False
                except (ValueError,tk.TclError):
                    self.pause("Неверное значение интервала.")
        self.root.after(80,self.tick)

    def close(self):
        self.closed=True;self.running=False;self.write_config()
        try:self.hotkeys.close()
        except AttributeError:pass
        self.executor.shutdown(wait=False,cancel_futures=True)
        self.root.destroy()

def main():
    parser=argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--db",type=Path,help="Локальный SQLite/CSV/TSV/JSON для CLI поиска")
    parser.add_argument("--lookup",help="Проверить строку в базе без GUI")
    parser.add_argument("--self-test",action="store_true",help="Запустить тесты поиска")
    parser.add_argument("--ocr-test",action="store_true",help="Проверка Windows OCR без игры")
    parser.add_argument("--ocr-test-worker",action="store_true",help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.self_test:
        import unittest
        suite=unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parent))
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    if args.lookup is not None:
        path=args.db
        if not path:parser.error("--db обязателен.")
        idx=CacheIndex.from_file(path)
        matches=idx.translate_lines(args.lookup.splitlines())
        print(json.dumps([m.__dict__ for m in matches],ensure_ascii=False,indent=2))
        return 0
    if args.ocr_test:
        print("OCR diagnostic: up to 25 seconds. No game or dictionary needed.",flush=True)
        ok,details=run_test()
        print(details,flush=True)
        return 0 if ok else 1
    if args.ocr_test_worker:
        import traceback
        try:
            print(f"Python {sys.version.split()[0]} / {sys.platform}",flush=True)
            worker=Worker(queue.Queue())
            lines=worker.test_ocr(lambda message:print(message,flush=True))
            print("OCR:", " / ".join(lines) or "(текст не найден)",flush=True)
            ok="quiet workshop" in " ".join(lines).lower()
            print("Тест пройден." if ok else "Тест не пройден: контрольная фраза не распознана.",flush=True)
            return 0 if ok else 1
        except Exception as error:
            print(f"Ошибка OCR: {type(error).__name__}: {error}",flush=True)
            traceback.print_exc()
            return 1
    if sys.platform!="win32":
        print("GUI требует Windows 10/11. В Linux доступны --lookup и --self-test.")
        return 1
    enable_dpi_awareness()
    root=tk.Tk();App(root);root.mainloop()
    return 0

if __name__=="__main__":
    raise SystemExit(main())
