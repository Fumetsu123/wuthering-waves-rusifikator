"""Windows-only OCR. Capture is a normal desktop screenshot; no hooks/process access."""
from __future__ import annotations
import asyncio
import sys
import ctypes
from ctypes import wintypes
from PIL import Image, ImageGrab, ImageOps

def enable_dpi_awareness():
    if sys.platform=="win32":
        try:
            fn=ctypes.windll.user32.SetProcessDpiAwarenessContext
            fn.argtypes=[ctypes.c_void_p];fn.restype=wintypes.BOOL
            fn(ctypes.c_void_p(-4))
        except (AttributeError,OSError):
            try: ctypes.windll.user32.SetProcessDPIAware()
            except Exception: pass

def bounds():
    if sys.platform!="win32":
        raise RuntimeError("Экранный режим работает только в Windows 10/11.")
    api=ctypes.windll.user32
    x,y,w,h=[api.GetSystemMetrics(k) for k in (76,77,78,79)]
    return x,y,x+w,y+h

def foreground_title():
    api=ctypes.windll.user32
    api.GetForegroundWindow.restype=wintypes.HWND
    hwnd=api.GetForegroundWindow()
    api.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    output=ctypes.create_unicode_buffer(512)
    api.GetWindowTextW(hwnd,output,len(output))
    return output.value

def game_in_focus():
    title=foreground_title().casefold()
    return "wuthering waves" in title or "鸣潮" in title or "wutheringwaves" in title

def window_style(widget, overlay=False):
    """Style only our own Tk window. No game window handles touched."""
    api=ctypes.windll.user32
    api.GetAncestor.argtypes=[wintypes.HWND,wintypes.UINT];api.GetAncestor.restype=wintypes.HWND
    hwnd=api.GetAncestor(widget.winfo_id(),2) or widget.winfo_id()
    if overlay:
        api.GetWindowLongW.argtypes=[wintypes.HWND,ctypes.c_int]
        api.GetWindowLongW.restype=ctypes.c_long
        api.SetWindowLongW.argtypes=[wintypes.HWND,ctypes.c_int,ctypes.c_long]
        api.SetWindowLongW.restype=ctypes.c_long
        ext=api.GetWindowLongW(hwnd,-20)
        api.SetWindowLongW(hwnd,-20,ext|0x20|0x80000|0x08000000|0x80)
    return hwnd

def position(widget,x,y,w,h,topmost=True):
    """Absolute per-monitor screen placement, including negative coords."""
    api=ctypes.windll.user32
    hwnd=window_style(widget,False)
    api.SetWindowPos.argtypes=[wintypes.HWND,wintypes.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wintypes.UINT]
    api.SetWindowPos.restype=wintypes.BOOL
    api.SetWindowPos(hwnd,ctypes.c_void_p(-1 if topmost else 0),x,y,w,h,0x10)

class WinOcr:
    def __init__(self):
        # Must be instantiated and used on the same worker thread.
        if sys.platform!="win32":
            raise RuntimeError("Нужна Windows 10/11.")
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.globalization import Language
        language=Language("en-US")
        self.engine=OcrEngine.try_create_from_language(language)
        if self.engine is None:
            raise RuntimeError("Не установлен английский компонент Windows OCR. Откройте настройки языка Windows, добавьте English (United States) с распознаванием текста.")
        from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
        from winrt.windows.storage.streams import DataWriter
        self.SoftwareBitmap=SoftwareBitmap
        self.BitmapPixelFormat=BitmapPixelFormat
        self.DataWriter=DataWriter
        try:
            self.max_dim=int(OcrEngine.max_image_dimension)
        except (TypeError,AttributeError):
            try:self.max_dim=int(OcrEngine.get_max_image_dimension())
            except (TypeError,AttributeError):self.max_dim=2000

    async def _recognize(self,image):
        # Upsampling helps small subtitle fonts. Cap size to Windows OCR's max dimension.
        image=image.convert("RGBA")
        scale=min(1.7,self.max_dim/max(image.size))
        if abs(scale-1.0)>.05:
            image=image.resize((max(1,int(image.width*scale)),max(1,int(image.height*scale))),Image.Resampling.LANCZOS)
        writer=self.DataWriter()
        writer.write_bytes(image.tobytes("raw","BGRA"))
        bitmap=self.SoftwareBitmap(self.BitmapPixelFormat.BGRA8,image.width,image.height)
        bitmap.copy_from_buffer(writer.detach_buffer())
        try:
            result=await asyncio.wait_for(self.engine.recognize_async(bitmap),timeout=10)
            return [line.text for line in result.lines if line.text.strip()]
        finally:
            try:bitmap.close()
            except (AttributeError,OSError):pass
            try:writer.close()
            except (AttributeError,OSError):pass

    def recognize(self,image):
        lines=asyncio.run(self._recognize(image))
        if not any(len(''.join(c for c in line if c.isalpha()))>=2 for line in lines):
            # One local high-contrast retry if normal OCR found no useful text.
            contrast=ImageOps.autocontrast(ImageOps.grayscale(image))
            lines=asyncio.run(self._recognize(contrast))
        return lines

    def capture(self,region):
        return ImageGrab.grab(bbox=tuple(region),all_screens=True)
