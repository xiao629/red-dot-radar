# -*- coding: utf-8 -*-
"""
小地圖紅點雷達偵測器
Python 3.11
僅擷取使用者自行框選的螢幕區域，以 HSV 顏色遮罩偵測紅色標記。
"""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
import os
import sys
from pathlib import Path
from datetime import datetime
from tkinter import ttk, messagebox

import cv2
import mss
import numpy as np

try:
    import winsound
except ImportError:
    winsound = None


APP_TITLE = "小地圖紅點雷達偵測器"


def app_folder() -> Path:
    """EXE 模式存放在 EXE 同層；原始碼模式存放在 main.py 同層。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / name



class RegionSelector:
    """使用單一虛擬桌面遮罩，覆蓋所有螢幕（含位於左側/上方的負座標螢幕）。"""
    def __init__(self, parent: tk.Tk, callback):
        import ctypes
        self.parent = parent
        self.callback = callback
        self.done = False
        self.start_x = self.start_y = 0
        self.rect = None

        # 明確宣告 Win32 API 型別，避免 64 位元 Windows 的 HWND 被截斷。
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        user32.IsWindow.argtypes = (wintypes.HWND,)
        user32.IsWindow.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = (
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.UINT
        )
        user32.SetWindowPos.restype = wintypes.BOOL

        # Windows 虛擬桌面範圍（可包含位於主螢幕左側/上方的副螢幕）。
        self.left = user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
        self.top = user32.GetSystemMetrics(77)    # SM_YVIRTUALSCREEN
        self.width = user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
        self.height = user32.GetSystemMetrics(79) # SM_CYVIRTUALSCREEN
        if self.width <= 0 or self.height <= 0:
            raise RuntimeError(
                f"Windows 回報的虛擬桌面尺寸無效：{self.width} x {self.height}。"
            )

        self.win = tk.Toplevel(parent)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.28)
        # 先用一般尺寸建立 Tk 視窗，再透過 Win32 移到虛擬桌面座標。
        self.win.geometry(f"{self.width}x{self.height}+0+0")
        self.canvas = tk.Canvas(self.win, bg="#202020", cursor="crosshair",
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(
            24, 24, anchor="nw",
            text="請在主螢幕或副螢幕按住左鍵拖曳框選小地圖；放開完成，Esc 取消",
            fill="white", font=("Microsoft JhengHei", 16, "bold")
        )
        self.canvas.bind("<ButtonPress-1>", self.on_down)
        self.canvas.bind("<B1-Motion>", self.on_move)
        self.canvas.bind("<ButtonRelease-1>", self.on_up)
        self.win.bind("<Escape>", lambda _e: self.cancel())
        self.win.bind_all("<Escape>", lambda _e: self.cancel())
        self.win.update_idletasks()

        # winfo_id() 是 Tk 視窗 HWND；GA_ROOT 取得可定位的頂層 HWND。
        client_hwnd = wintypes.HWND(self.win.winfo_id())
        hwnd = user32.GetAncestor(client_hwnd, 2)  # GA_ROOT
        if not hwnd:
            hwnd = client_hwnd
        if not user32.IsWindow(hwnd):
            self.win.destroy()
            raise RuntimeError(
                f"Tk 回傳的視窗代號不是有效的 Windows 視窗（HWND={int(client_hwnd or 0)}）。"
            )

        # 視窗已由 Tk 設為 topmost；此處不再傳 HWND_TOPMOST，避免不同 ctypes
        # 環境對 -1 的 HWND 轉型問題。SWP_NOZORDER 保留 topmost 屬性。
        flags = 0x0004 | 0x0010 | 0x0040  # NOZORDER | NOACTIVATE | SHOWWINDOW
        ctypes.set_last_error(0)
        ok = user32.SetWindowPos(
            hwnd, wintypes.HWND(), int(self.left), int(self.top),
            int(self.width), int(self.height), flags
        )
        if not ok:
            error_code = ctypes.get_last_error()
            self.win.destroy()
            detail = ctypes.FormatError(error_code).strip() if error_code else "Windows 未提供錯誤描述"
            raise RuntimeError(
                "Windows 無法定位跨螢幕框選視窗。\n"
                f"HWND={int(hwnd or 0)}, 虛擬桌面={self.left},{self.top} "
                f"{self.width}x{self.height}。\n"
                f"錯誤碼：{error_code}（{detail}）"
            )
        self.win.deiconify()
        self.win.update_idletasks()
        self.win.lift()
        self.win.focus_force()

    def _canvas_xy(self, x, y):
        return x - self.left, y - self.top

    def on_down(self, event):
        self.start_x, self.start_y = event.x_root, event.y_root
        if self.rect is not None:
            self.canvas.delete(self.rect)
        x, y = self._canvas_xy(self.start_x, self.start_y)
        self.rect = self.canvas.create_rectangle(
            x, y, x, y, outline="#00ff88", width=3, fill=""
        )

    def on_move(self, event):
        if self.rect is None:
            return
        x1, y1 = self._canvas_xy(self.start_x, self.start_y)
        x2, y2 = self._canvas_xy(event.x_root, event.y_root)
        self.canvas.coords(self.rect, x1, y1, x2, y2)

    def on_up(self, event):
        if self.done:
            return
        x1, y1 = self.start_x, self.start_y
        x2, y2 = event.x_root, event.y_root
        left, top = min(x1, x2), min(y1, y2)
        width, height = abs(x2 - x1), abs(y2 - y1)
        self.done = True
        self.win.destroy()
        if width < 20 or height < 20:
            self.parent.deiconify()
            self.parent.lift()
            messagebox.showwarning("選取範圍太小", "請重新框選完整的小地圖區域。")
            return
        self.callback({"left": left, "top": top, "width": width, "height": height})

    def cancel(self):
        if self.done:
            return
        self.done = True
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        self.parent.deiconify()
        self.parent.lift()


class RadarApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("560x700")
        self.root.minsize(520, 650)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.regions = [None, None]  # 最多兩個小地圖，可只設定一個
        self.running = False
        self.stop_event = threading.Event()
        self.worker = None
        self.events = queue.Queue()
        self.last_alarm = 0.0
        self.was_detected = False
        self.total_alerts = 0
        self.current_count = 0
        self.captcha_enabled = tk.BooleanVar(value=True)
        self.captcha_thread = None
        self.captcha_was_detected = False
        self.last_captcha_capture = 0.0
        self.captcha_total = 0
        self.captcha_threshold = 0.66
        self.captcha_output = app_folder() / "screenshots" / "lie_detection"
        self.captcha_output.mkdir(parents=True, exist_ok=True)

        self.min_area = tk.IntVar(value=5)
        self.max_area = tk.IntVar(value=220)
        self.repeat_alarm = tk.BooleanVar(value=False)
        self.sound_enabled = tk.BooleanVar(value=True)
        self.cooldown = tk.DoubleVar(value=2.0)

        self._build_ui()
        self.root.after(100, self._process_events)

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=16)
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="小地圖紅點雷達", font=("Microsoft JhengHei", 19, "bold")).pack(anchor="w")
        ttk.Label(
            outer, text="可分別框選最多兩個小地圖，同時偵測紅色玩家標記並播放警報。",
            font=("Microsoft JhengHei", 9)
        ).pack(anchor="w", pady=(2, 12))

        region_box = ttk.LabelFrame(outer, text=" 1. 偵測範圍 ", padding=10)
        region_box.pack(fill="x", pady=5)
        self.region_labels = []
        for slot in range(2):
            row = ttk.Frame(region_box)
            row.pack(fill="x", pady=3)
            label = ttk.Label(
                row, text=f"小地圖 {slot + 1}：尚未選取",
                foreground="#a33", width=34
            )
            label.pack(side="left", anchor="w")
            self.region_labels.append(label)
            ttk.Button(
                row, text=f"框選小地圖 {slot + 1}",
                command=lambda i=slot: self.select_region(i)
            ).pack(side="left", padx=4)
            ttk.Button(
                row, text="重新選取",
                command=lambda i=slot: self.select_region(i)
            ).pack(side="left", padx=2)

        detect_box = ttk.LabelFrame(outer, text=" 2. 偵測設定 ", padding=10)
        detect_box.pack(fill="x", pady=5)

        ttk.Label(detect_box, text="最小紅點面積（排除小型紅色雜訊）").pack(anchor="w")
        ttk.Scale(detect_box, from_=1, to=35, variable=self.min_area,
                  orient="horizontal").pack(fill="x")
        self.min_area_label = ttk.Label(detect_box, text="5 px")
        self.min_area_label.pack(anchor="e")
        self.min_area.trace_add("write", lambda *_: self.min_area_label.config(
            text=f"{self.min_area.get()} px²"))

        ttk.Label(detect_box, text="最大紅點面積（排除較大的紅色物件）").pack(anchor="w", pady=(5, 0))
        self.max_area_var = tk.IntVar(value=220)
        ttk.Scale(detect_box, from_=20, to=800, variable=self.max_area_var,
                  orient="horizontal").pack(fill="x")
        self.max_area_label = ttk.Label(detect_box, text="220 px²")
        self.max_area_label.pack(anchor="e")
        self.max_area_var.trace_add("write", lambda *_: self.max_area_label.config(
            text=f"{self.max_area_var.get()} px²"))

        ttk.Checkbutton(detect_box, text="偵測到紅點時播放警報音",
                        variable=self.sound_enabled).pack(anchor="w", pady=(6, 2))
        ttk.Checkbutton(detect_box, text="紅點持續存在時，間隔播放警報",
                        variable=self.repeat_alarm).pack(anchor="w", pady=2)
        ttk.Separator(detect_box, orient="horizontal").pack(fill="x", pady=7)
        ttk.Checkbutton(detect_box, text="測謊視窗偵測＋自動截圖（只保存視窗區域）",
                        variable=self.captcha_enabled).pack(anchor="w", pady=2)

        cooldown_row = ttk.Frame(detect_box)
        cooldown_row.pack(fill="x", pady=(5, 0))
        ttk.Label(cooldown_row, text="重複警報間隔").pack(side="left")
        ttk.Spinbox(cooldown_row, from_=1, to=30, increment=1,
                    textvariable=self.cooldown, width=5).pack(side="left", padx=6)
        ttk.Label(cooldown_row, text="秒").pack(side="left")

        status_box = ttk.LabelFrame(outer, text=" 3. 即時狀態 ", padding=10)
        status_box.pack(fill="x", pady=5)
        self.status_label = ttk.Label(status_box, text="尚未開始監控", font=("Microsoft JhengHei", 11, "bold"))
        self.status_label.pack(anchor="w")
        self.count_label = ttk.Label(status_box, text="目前紅點數量：0")
        self.count_label.pack(anchor="w", pady=(5, 0))
        self.alert_label = ttk.Label(status_box, text="累計警報：0")
        self.alert_label.pack(anchor="w")
        self.captcha_label = ttk.Label(status_box, text="測謊截圖：0 張")
        self.captcha_label.pack(anchor="w")

        controls = ttk.Frame(outer)
        controls.pack(fill="x", pady=12)
        self.start_button = ttk.Button(controls, text="開始監控", command=self.start_monitoring)
        self.start_button.pack(side="left", fill="x", expand=True)
        self.stop_button = ttk.Button(controls, text="停止監控", command=self.stop_monitoring,
                                      state="disabled")
        self.stop_button.pack(side="left", fill="x", expand=True, padx=(8, 0))
        ttk.Button(outer, text="測試警報音", command=self.play_alarm).pack(fill="x")

        note = (
            "使用提示：可分別框選小地圖 1、2（至少選一個）；請框選小地圖本體，盡量不要包含外框及其他 UI。\n"
            "若誤報，先提高最小面積或降低最大面積；若漏報則反向微調。紅點面積會隨遊戲解析度、縮放比例改變，沒有通用固定值。\n"
            "本程式只讀取螢幕影像，不會操作遊戲或讀取遊戲記憶體。"
        )
        ttk.Label(outer, text=note, wraplength=460, foreground="#555",
                  font=("Microsoft JhengHei", 8)).pack(anchor="w", pady=(8, 0))

    def select_region(self, slot):
        """選取指定的小地圖槽位（0 或 1），不影響另一個已選取區域。"""
        if self.running:
            messagebox.showinfo("請先停止", "請先停止監控，再重新選取小地圖。")
            return
        self.root.withdraw()

        def on_selected(region):
            self._region_selected(slot, region)

        def open_selector():
            try:
                self.selector = RegionSelector(self.root, on_selected)
            except Exception as exc:
                try:
                    self.root.deiconify()
                    self.root.lift()
                except tk.TclError:
                    pass
                messagebox.showerror(
                    "無法開啟螢幕框選",
                    f"建立跨螢幕框選視窗時發生錯誤：\\n{exc}\\n\\n"
                    "請確認 Windows 顯示設定中的螢幕排列，然後再試一次。"
                )
        self.root.after(250, open_selector)

    def _region_selected(self, slot, region):
        self.regions[slot] = dict(region)
        self.region_labels[slot].config(
            text=f"小地圖 {slot + 1}：X={region['left']} Y={region['top']} "
                 f"W={region['width']} H={region['height']}",
            foreground="green"
        )
        self.root.deiconify()
        self.root.lift()

    def start_monitoring(self):
        selected_regions = [dict(region) for region in self.regions if region is not None]
        if not selected_regions:
            messagebox.showwarning(
                "尚未選取",
                "請至少框選一個小地圖；若同時遊玩兩個角色，請分別框選小地圖 1 和小地圖 2。"
            )
            return
        if self.running:
            return
        self.running = True
        self.stop_event.clear()
        self.was_detected = False
        self.last_alarm = 0.0
        self.status_label.config(text="監控中：等待紅點出現…", foreground="green")
        self.start_button.config(state="disabled")
        self.stop_button.config(state="normal")
        # 在 UI 執行緒讀取 Tk 變數，再將純 Python 值交給背景執行緒。
        self.monitor_min_area = int(self.min_area.get())
        self.monitor_max_area = int(self.max_area_var.get())
        self.monitor_repeat_alarm = bool(self.repeat_alarm.get())
        self.monitor_cooldown = max(1.0, float(self.cooldown.get()))
        self.monitor_sound_enabled = bool(self.sound_enabled.get())
        self.monitor_regions = selected_regions
        self.worker = threading.Thread(target=self._monitor_loop, daemon=True)
        self.worker.start()
        if self.captcha_enabled.get():
            self.captcha_thread = threading.Thread(target=self._captcha_monitor_loop, daemon=True)
            self.captcha_thread.start()

    def stop_monitoring(self):
        self.running = False
        self.stop_event.set()
        self.status_label.config(text="已停止監控", foreground="black")
        self.start_button.config(state="normal")
        self.stop_button.config(state="disabled")

    @staticmethod
    def detect_red_points(frame, min_area, max_area):
        """HSV 雙區間紅色偵測；黃色角色、藍色圖示不會進入紅色遮罩。"""
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        lower_red_1 = np.array([0, 100, 100], dtype=np.uint8)
        upper_red_1 = np.array([12, 255, 255], dtype=np.uint8)
        lower_red_2 = np.array([168, 100, 100], dtype=np.uint8)
        upper_red_2 = np.array([180, 255, 255], dtype=np.uint8)
        mask1 = cv2.inRange(hsv, lower_red_1, upper_red_1)
        mask2 = cv2.inRange(hsv, lower_red_2, upper_red_2)
        mask = cv2.bitwise_or(mask1, mask2)
        kernel = np.ones((3, 3), np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        points = []
        for contour in contours:
            area = cv2.contourArea(contour)
            if min_area <= area <= max_area:
                perimeter = cv2.arcLength(contour, True)
                if perimeter <= 0:
                    continue
                circularity = 4.0 * np.pi * area / (perimeter * perimeter)
                # 紅點通常近似圓形；稍微放寬以容許縮放與抗鋸齒。
                if circularity >= 0.28:
                    moments = cv2.moments(contour)
                    if moments["m00"]:
                        cx = int(moments["m10"] / moments["m00"])
                        cy = int(moments["m01"] / moments["m00"])
                        points.append((cx, cy))
        return points

    def _load_captcha_template(self):
        """優先載入 EXE 內嵌範本；相容舊版外部 PNG 打包方式。"""
        # captcha_template_data.py 是一般 Python 模組，PyInstaller 會隨程式自動打包，
        # 不再依賴 _MEIPASS 目錄中是否成功放入外部 PNG。
        try:
            from captcha_template_data import CAPTCHA_TEMPLATE_PNG
            encoded = np.frombuffer(CAPTCHA_TEMPLATE_PNG, dtype=np.uint8)
            template = cv2.imdecode(encoded, cv2.IMREAD_GRAYSCALE)
            if template is not None:
                return template
        except Exception:
            pass

        # 備援：若內嵌模組不可用，仍嘗試舊版外部 PNG。
        candidates = [
            resource_path("captcha_template.png"),
            app_folder() / "captcha_template.png",
        ]
        for path in candidates:
            try:
                template = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
                if template is not None:
                    return template
            except Exception:
                continue

        raise FileNotFoundError(
            "測謊範本無法載入。已嘗試 EXE 內嵌範本、PyInstaller 暫存目錄及 EXE 同層。"
        )

    @staticmethod
    def _match_captcha(screen_bgr, template_gray):
        """多尺度範本比對；回傳最可能的視窗矩形與分數。"""
        gray = cv2.cvtColor(screen_bgr, cv2.COLOR_BGR2GRAY)
        best = (None, 0.0)
        # 支援不同遊戲視窗大小與 Windows 顯示縮放。
        for scale in (0.60, 0.70, 0.80, 0.90, 1.00, 1.10, 1.20, 1.30, 1.40, 1.50):
            tw = int(template_gray.shape[1] * scale)
            th = int(template_gray.shape[0] * scale)
            if tw < 80 or th < 60 or tw > gray.shape[1] or th > gray.shape[0]:
                continue
            tmpl = cv2.resize(template_gray, (tw, th), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
            result = cv2.matchTemplate(gray, tmpl, cv2.TM_CCOEFF_NORMED)
            _, score, _, location = cv2.minMaxLoc(result)
            if score > best[1]:
                x, y = location
                best = ((x, y, tw, th), float(score))
        return best

    def _captcha_monitor_loop(self):
        """掃描所有實體螢幕；確認測謊視窗後只保存裁切視窗，不連續重複存檔。"""
        try:
            template = self._load_captcha_template()
            with mss.mss() as sct:
                while not self.stop_event.is_set():
                    found = None
                    # monitors[0] 是虛擬桌面合併區；用實體螢幕逐一掃描可避開跨螢幕拼接問題。
                    for mon in sct.monitors[1:]:
                        shot = np.array(sct.grab(mon))
                        frame = cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)
                        rect, score = self._match_captcha(frame, template)
                        if rect and score >= self.captcha_threshold:
                            x, y, w, h = rect
                            found = frame[max(0,y):min(frame.shape[0],y+h), max(0,x):min(frame.shape[1],x+w)].copy()
                            break
                    now = time.monotonic()
                    if found is not None:
                        # 同一個測謊視窗只在首次出現時截圖一次；消失後再次出現才會再存。
                        if not self.captcha_was_detected:
                            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                            out = self.captcha_output / f"lie_detection_{stamp}.png"
                            cv2.imwrite(str(out), found)
                            self.captcha_total += 1
                            self.events.put(("captcha", str(out)))
                        self.captcha_was_detected = True
                    else:
                        self.captcha_was_detected = False
                    self.stop_event.wait(0.8)
        except Exception as exc:
            self.events.put(("captcha_error", str(exc)))

    def _monitor_loop(self):
        try:
            with mss.mss() as sct:
                while not self.stop_event.is_set():
                    per_map_counts = []
                    for region in self.monitor_regions:
                        shot = np.array(sct.grab(region))
                        frame = cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)
                        points = self.detect_red_points(
                            frame, self.monitor_min_area, self.monitor_max_area
                        )
                        per_map_counts.append(len(points))

                    count = sum(per_map_counts)
                    now = time.monotonic()

                    if count > 0:
                        should_alert = (not self.was_detected) or (
                            self.monitor_repeat_alarm and now - self.last_alarm >= self.monitor_cooldown
                        )
                        if should_alert:
                            self.last_alarm = now
                            self.events.put(("alert", count))
                        self.was_detected = True
                    else:
                        self.was_detected = False

                    self.events.put(("count", tuple(per_map_counts)))
                    # 兩個區域依序擷取，維持原本每輪約 0.08 秒的等待。
                    self.stop_event.wait(0.08)
        except Exception as exc:
            self.events.put(("error", str(exc)))
        finally:
            self.events.put(("stopped", None))

    def _process_events(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "count":
                    counts = list(value)
                    total = sum(counts)
                    self.current_count = total
                    if len(counts) == 2:
                        detail = f"小地圖 1：{counts[0]} 個；小地圖 2：{counts[1]} 個"
                    else:
                        detail = f"小地圖 1：{counts[0]} 個"
                    self.count_label.config(
                        text=f"目前紅點總數：{total}（{detail}）"
                    )
                    if self.running and total == 0:
                        self.status_label.config(text="監控中：目前沒有紅點", foreground="green")
                elif kind == "alert":
                    self.total_alerts += 1
                    self.alert_label.config(text=f"累計警報：{self.total_alerts}")
                    self.status_label.config(text=f"⚠ 偵測到 {value} 個紅點！", foreground="red")
                    if self.monitor_sound_enabled:
                        self.play_alarm()
                elif kind == "captcha":
                    self.captcha_label.config(text=f"測謊截圖：{self.captcha_total} 張（已自動保存）")
                    self.status_label.config(text="⚠ 偵測到疑似測謊視窗！已截圖", foreground="red")
                    self.play_captcha_alarm()
                elif kind == "captcha_error":
                    self.status_label.config(text="測謊偵測初始化失敗", foreground="orange")
                    messagebox.showwarning("測謊偵測提醒", value)
                elif kind == "error":
                    self.stop_event.set()
                    self.running = False
                    self.start_button.config(state="normal")
                    self.stop_button.config(state="disabled")
                    self.status_label.config(text="偵測發生錯誤", foreground="red")
                    messagebox.showerror("偵測錯誤", value)
                elif kind == "stopped":
                    if self.running and self.stop_event.is_set():
                        self.running = False
                        self.start_button.config(state="normal")
                        self.stop_button.config(state="disabled")
        except queue.Empty:
            pass
        self.root.after(100, self._process_events)

    @staticmethod
    def play_alarm():
        def _beep():
            try:
                if winsound:
                    winsound.Beep(1500, 180)
                    time.sleep(0.06)
                    winsound.Beep(1900, 220)
                else:
                    print("\a", end="", flush=True)
            except RuntimeError:
                pass
        threading.Thread(target=_beep, daemon=True).start()

    @staticmethod
    def play_captcha_alarm():
        """測謊專屬音效：三聲短促高音，與紅點警報區分。"""
        def _beep():
            try:
                if winsound:
                    for _ in range(3):
                        winsound.Beep(2200, 140)
                        time.sleep(0.10)
                else:
                    print("\a", end="", flush=True)
            except RuntimeError:
                pass
        threading.Thread(target=_beep, daemon=True).start()

    def on_close(self):
        self.stop_event.set()
        self.running = False
        self.root.destroy()


def enable_windows_dpi_awareness():
    """讓 Tk、滑鼠事件與 MSS 使用一致的實體像素座標（Windows 10/11）。"""
    if __import__("sys").platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                import ctypes
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def main():
    enable_windows_dpi_awareness()
    root = tk.Tk()
    try:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
    except Exception:
        pass
    RadarApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
