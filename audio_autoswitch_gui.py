"""
Audio AutoSwitch (GUI) -- Windows 10/11
วางหูฟังลงแท่นชาร์จ -> ลำโพง, หยิบขึ้น -> หูฟัง
ปิดหน้าต่าง = ซ่อนลง tray (โปรแกรมยังทำงาน) / ออกจริงจากเมนู tray

รันจากซอร์ส: pip install customtkinter hidapi pycaw comtypes pystray pillow
             pythonw audio_autoswitch_gui.py
"""
import sys, os, json, threading, queue, ctypes, winreg
from pathlib import Path

APP = "Audio AutoSwitch"
CFG_DIR = Path(os.environ.get("APPDATA", ".")) / "AudioAutoSwitch"
CFG_DIR.mkdir(parents=True, exist_ok=True)
CFG_PATH = CFG_DIR / "config.json"
ICO_PATH = CFG_DIR / "icon.ico"

from PIL import Image, ImageDraw


def make_icon(color="#4F8CFF", size=256):
    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, s - 1, s - 1), radius=int(s * 0.22), fill=color)
    w = max(2, s // 12)
    d.arc((s * 0.22, s * 0.20, s * 0.78, s * 0.76), 180, 360, fill="white", width=w)
    d.rounded_rectangle((s * 0.17, s * 0.46, s * 0.35, s * 0.80), radius=s // 18, fill="white")
    d.rounded_rectangle((s * 0.65, s * 0.46, s * 0.83, s * 0.80), radius=s // 18, fill="white")
    return img


def write_ico(path):
    make_icon(size=256).save(path, sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)])


if "--make-ico" in sys.argv:            # ใช้ตอน build
    write_ico("icon.ico"); sys.exit()

# ---------- เปิดได้ทีละหน้าต่าง ----------
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_mutex = _k32.CreateMutexW(None, False, "AudioAutoSwitch_SingleInstance")
if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
    ctypes.windll.user32.MessageBoxW(0, "โปรแกรมเปิดอยู่แล้ว ดูที่ไอคอนใน tray", APP, 0x40)
    sys.exit()

sys.coinit_flags = 0                    # MTA: ต้องตั้งก่อน import comtypes
from ctypes import c_uint32, c_wchar_p, HRESULT
import comtypes, hid, pystray
from comtypes import GUID, COMMETHOD, IUnknown, CLSCTX_ALL
from pycaw.utils import AudioUtilities
import customtkinter as ctk

# ---------- ค่าคงที่ของ dongle MCHOSE ----------
VID, PID, USAGE_PAGE = 0x3837, 0x600A, 0xFF90
DEFAULTS = {"enabled": True, "headphone_id": "", "speaker_id": "",
            "headphone_hint": "mchose", "speaker_hint": "nx-s2"}

C_HEAD, C_SPK, C_OFF = "#4F8CFF", "#2FBF71", "#6B7280"


def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CFG_PATH.read_text(encoding="utf-8")))
    except Exception:
        pass
    return cfg


def save_cfg(cfg):
    CFG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


# ---------- เปิดพร้อม Windows (HKCU\...\Run) ----------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def startup_cmd():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pyw}" "{Path(__file__).resolve()}" --minimized'


def get_startup():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
            return True
    except OSError:
        return False


def set_startup(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, startup_cmd())
        else:
            try:
                winreg.DeleteValue(k, APP)
            except OSError:
                pass


# ---------- Audio (IPolicyConfig, undocumented) ----------
_SLOTS = ["GetMixFormat", "GetDeviceFormat", "ResetDeviceFormat", "SetDeviceFormat",
          "GetProcessingPeriod", "SetProcessingPeriod", "GetShareMode", "SetShareMode",
          "GetPropertyValue", "SetPropertyValue"]


class IPolicyConfig(IUnknown):
    _iid_ = GUID("{F8679F50-850A-41CF-9C72-430F290290C8}")
    _methods_ = tuple(COMMETHOD([], HRESULT, n) for n in _SLOTS) + (
        COMMETHOD([], HRESULT, "SetDefaultEndpoint",
                  (["in"], c_wchar_p, "deviceId"), (["in"], c_uint32, "role")),
        COMMETHOD([], HRESULT, "SetEndpointVisibility",
                  (["in"], c_wchar_p, "deviceId"), (["in"], ctypes.c_int, "visible")),
    )


CLSID_PolicyConfigClient = GUID("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}")


def set_default(dev_id):
    pc = comtypes.CoCreateInstance(CLSID_PolicyConfigClient, IPolicyConfig, CLSCTX_ALL)
    for role in (0, 1, 2):
        pc.SetDefaultEndpoint(dev_id, role)


def list_outputs():
    out = {}
    for d in AudioUtilities.GetAllDevices():
        if d.id and d.id.startswith("{0.0.0.") and d.FriendlyName and str(d.state).endswith("Active"):
            out[d.id] = d.FriendlyName
    return out


def default_output_id():
    try:
        d = AudioUtilities.GetSpeakers()
        return d.GetId() if hasattr(d, "GetId") else getattr(d, "id", None)
    except Exception:
        return None


# ---------- HID thread: blocking read, ส่งผลผ่าน queue ----------
def hid_worker(q, stop):
    while not stop.is_set():
        h = None
        try:
            for d in hid.enumerate(VID, PID):
                if d["usage_page"] == USAGE_PAGE:
                    h = hid.device(); h.open_path(d["path"]); break
        except Exception:
            h = None
        if not h:
            q.put(("dongle", False)); stop.wait(2); continue
        q.put(("dongle", True))
        try:
            while not stop.is_set():
                r = h.read(64, 1000)
                if r and len(r) >= 4 and r[0] == 0x55 and r[1] == 0x65 and r[3] in (2, 3):
                    q.put(("state", r[3] == 3, r[2]))
        except Exception:
            pass
        finally:
            try:
                h.close()
            except Exception:
                pass


# ---------- GUI ----------
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")
TH = "Leelawadee UI"


def F(size, bold=False):
    return ctk.CTkFont(family=TH, size=size, weight="bold" if bold else "normal")


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.cfg = load_cfg()
        self.q, self.stop = queue.Queue(), threading.Event()
        self.docked = None
        self.dongle = None
        self.outputs = {}
        self.tray_hint_shown = False

        if not ICO_PATH.exists():
            write_ico(ICO_PATH)
        self.title(APP)
        self.geometry("440x640")
        self.resizable(False, False)
        self.after(300, lambda: self.iconbitmap(str(ICO_PATH)))
        self.protocol("WM_DELETE_WINDOW", self.hide)

        self._build()
        self.refresh_devices()
        self._make_tray()

        threading.Thread(target=hid_worker, args=(self.q, self.stop), daemon=True).start()
        self.after(150, self._poll)
        self.after(500, self._tick)
        if "--minimized" in sys.argv:
            self.withdraw()

    # ----- layout -----
    def _card(self, **kw):
        f = ctk.CTkFrame(self, corner_radius=16, **kw)
        f.pack(fill="x", padx=18, pady=(0, 14))
        return f

    def _build(self):
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(18, 14))
        ctk.CTkLabel(head, text=APP, font=F(22, True)).pack(anchor="w")
        ctk.CTkLabel(head, text="สลับเสียงอัตโนมัติตามแท่นชาร์จหูฟัง",
                     font=F(13), text_color="gray70").pack(anchor="w")
        self.enabled_var = ctk.BooleanVar(value=self.cfg["enabled"])
        ctk.CTkSwitch(head, text="อัตโนมัติ", font=F(13), variable=self.enabled_var,
                      command=self.toggle_enabled).place(relx=1.0, rely=0.15, anchor="ne")

        # สถานะ
        st = self._card()
        self.big = ctk.CTkLabel(st, text="⏳", font=ctk.CTkFont(family="Segoe UI Emoji", size=52))
        self.big.pack(pady=(18, 0))
        self.status = ctk.CTkLabel(st, text="รอสัญญาณจากหูฟัง…", font=F(19, True))
        self.status.pack()
        self.current = ctk.CTkLabel(st, text="เสียงออก: -", font=F(13), text_color="gray70",
                                    wraplength=380)
        self.current.pack(pady=(2, 10))

        row = ctk.CTkFrame(st, fg_color="transparent")
        row.pack(fill="x", padx=20)
        ctk.CTkLabel(row, text="แบตเตอรี่", font=F(13)).pack(side="left")
        self.batt_txt = ctk.CTkLabel(row, text="--%", font=F(13, True), width=48)
        self.batt_txt.pack(side="right")
        self.batt = ctk.CTkProgressBar(row, height=10, corner_radius=5)
        self.batt.set(0)
        self.batt.pack(side="right", fill="x", expand=True, padx=10)

        self.dongle_lbl = ctk.CTkLabel(st, text="● กำลังค้นหา dongle…", font=F(12),
                                       text_color="gray60")
        self.dongle_lbl.pack(pady=(6, 16))

        # ปุ่มสลับเอง
        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=(0, 14))
        btns.columnconfigure((0, 1), weight=1)
        ctk.CTkButton(btns, text="🎧  หูฟัง", font=F(15, True), height=42, corner_radius=12,
                      fg_color=C_HEAD, command=lambda: self.switch("headphone")
                      ).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ctk.CTkButton(btns, text="🔊  ลำโพง", font=F(15, True), height=42, corner_radius=12,
                      fg_color=C_SPK, hover_color="#26995B", command=lambda: self.switch("speaker")
                      ).grid(row=0, column=1, sticky="ew", padx=(6, 0))

        # ตั้งค่า
        se = self._card()
        se.columnconfigure(1, weight=1)
        ctk.CTkLabel(se, text="ตั้งค่า", font=F(15, True)).grid(row=0, column=0, columnspan=3,
                                                              sticky="w", padx=16, pady=(12, 6))
        ctk.CTkLabel(se, text="หูฟัง", font=F(13)).grid(row=1, column=0, sticky="w", padx=16)
        self.head_menu = ctk.CTkOptionMenu(se, values=["-"], font=F(12), dropdown_font=F(12),
                                           command=lambda v: self.pick("headphone", v))
        self.head_menu.grid(row=1, column=1, sticky="ew", padx=(8, 6), pady=4)
        ctk.CTkLabel(se, text="ลำโพง", font=F(13)).grid(row=2, column=0, sticky="w", padx=16)
        self.spk_menu = ctk.CTkOptionMenu(se, values=["-"], font=F(12), dropdown_font=F(12),
                                          command=lambda v: self.pick("speaker", v))
        self.spk_menu.grid(row=2, column=1, sticky="ew", padx=(8, 6), pady=4)
        ctk.CTkButton(se, text="↻", width=36, font=F(16), command=self.refresh_devices
                      ).grid(row=1, column=2, rowspan=2, padx=(0, 16))
        self.startup_var = ctk.BooleanVar(value=get_startup())
        ctk.CTkCheckBox(se, text="เปิดพร้อม Windows", font=F(13), variable=self.startup_var,
                        command=self.toggle_startup).grid(row=3, column=0, columnspan=3,
                                                          sticky="w", padx=16, pady=(8, 14))

        # log
        self.logbox = ctk.CTkTextbox(self, height=90, font=F(12), corner_radius=12,
                                     state="disabled")
        self.logbox.pack(fill="x", padx=18, pady=(0, 8))
        ctk.CTkLabel(self, text="ปิดหน้าต่างแล้วโปรแกรมยังทำงานอยู่ใน tray",
                     font=F(11), text_color="gray55").pack()

    # ----- tray -----
    def _make_tray(self):
        menu = pystray.Menu(
            pystray.MenuItem("เปิดหน้าต่าง", lambda i, _: self.q.put(("ui", "show")), default=True),
            pystray.MenuItem("สลับอัตโนมัติ", lambda i, _: self.q.put(("ui", "toggle")),
                             checked=lambda _: self.cfg["enabled"]),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("ออกจากโปรแกรม", lambda i, _: self.q.put(("ui", "quit"))),
        )
        self.tray = pystray.Icon("AudioAutoSwitch", make_icon(C_OFF, 64), APP, menu)
        self.tray.run_detached()

    def _tray_color(self, color):
        if getattr(self, "_last_color", None) == color:
            return                      # ไม่ต้องวาดไอคอนใหม่ถ้าสีเดิม
        self._last_color = color
        try:
            self.tray.icon = make_icon(color, 64)
        except Exception:
            pass

    # ----- actions -----
    def log(self, msg):
        import time
        self.logbox.configure(state="normal")
        self.logbox.insert("end", f"{time.strftime('%H:%M:%S')}  {msg}\n")
        if int(self.logbox.index("end-1c").split(".")[0]) > 200:
            self.logbox.delete("1.0", "50.0")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def refresh_devices(self):
        self.outputs = list_outputs()
        names = list(self.outputs.values()) or ["(ไม่พบอุปกรณ์)"]
        for kind, menu in (("headphone", self.head_menu), ("speaker", self.spk_menu)):
            cur = self.cfg[f"{kind}_id"]
            if cur not in self.outputs:     # หาใหม่จากชื่อ (id เปลี่ยนเมื่อเสียบคนละพอร์ต)
                hint = self.cfg[f"{kind}_hint"]
                cur = next((i for i, n in self.outputs.items() if hint in n.lower()), "")
                if cur:
                    self.cfg[f"{kind}_id"] = cur
            menu.configure(values=names)
            menu.set(self.outputs.get(cur, "เลือกอุปกรณ์…"))
        save_cfg(self.cfg)

    def pick(self, kind, name):
        for i, n in self.outputs.items():
            if n == name:
                self.cfg[f"{kind}_id"] = i
                self.cfg[f"{kind}_hint"] = name.lower()
                save_cfg(self.cfg)
                self.log(f"ตั้ง{'หูฟัง' if kind == 'headphone' else 'ลำโพง'}: {name}")

    def switch(self, kind):
        dev = self.cfg[f"{kind}_id"]
        if dev not in self.outputs:
            self.refresh_devices(); dev = self.cfg[f"{kind}_id"]
        if dev not in self.outputs:
            self.log("ไม่พบอุปกรณ์ที่ตั้งไว้ กด ↻ แล้วเลือกใหม่"); return
        try:
            set_default(dev)
            self.log("→ " + self.outputs[dev])
        except Exception as e:
            self.log(f"สลับไม่สำเร็จ: {e}")
        self._tick(reschedule=False)

    def toggle_enabled(self):
        self.cfg["enabled"] = bool(self.enabled_var.get())
        save_cfg(self.cfg)
        self.log("เปิดสลับอัตโนมัติ" if self.cfg["enabled"] else "ปิดสลับอัตโนมัติ")
        self.tray.update_menu()
        self._tick(reschedule=False)

    def toggle_startup(self):
        try:
            set_startup(bool(self.startup_var.get()))
            self.log("เปิดพร้อม Windows: " + ("เปิด" if self.startup_var.get() else "ปิด"))
        except Exception as e:
            self.log(f"ตั้ง startup ไม่สำเร็จ: {e}")

    def hide(self):
        self.withdraw()
        if not self.tray_hint_shown:
            self.tray_hint_shown = True
            try:
                self.tray.notify("ยังทำงานอยู่ใน tray", APP)
            except Exception:
                pass

    def show(self):
        self.deiconify(); self.lift(); self.focus_force()

    def quit_app(self):
        self.stop.set()
        try:
            self.tray.stop()
        except Exception:
            pass
        self.destroy()

    # ----- event loop -----
    def _poll(self):
        try:
            while True:
                ev = self.q.get_nowait()
                if ev[0] == "dongle":
                    if ev[1] != self.dongle:
                        self.dongle = ev[1]
                        self.dongle_lbl.configure(
                            text="● dongle เชื่อมต่อแล้ว" if ev[1] else "● ไม่พบ dongle",
                            text_color="#2FBF71" if ev[1] else "#EF4444")
                        if not ev[1]:
                            self.docked = None
                            self.status.configure(text="ไม่พบ dongle"); self.big.configure(text="⚠️")
                elif ev[0] == "state":
                    _, docked, batt = ev
                    self.batt.set(min(batt, 100) / 100)
                    self.batt_txt.configure(text=f"{batt}%")
                    if docked != self.docked:
                        self.docked = docked
                        self.big.configure(text="🔌" if docked else "🎧")
                        self.status.configure(text="หูฟังอยู่บนแท่นชาร์จ" if docked else "กำลังใช้หูฟัง")
                        self.log("วางลงแท่น" if docked else "หยิบหูฟังขึ้น")
                        if self.cfg["enabled"]:
                            self.switch("speaker" if docked else "headphone")
                elif ev[0] == "ui":
                    {"show": self.show, "toggle": self._toggle_from_tray,
                     "quit": self.quit_app}[ev[1]]()
                    if ev[1] == "quit":
                        return
        except queue.Empty:
            pass
        self.after(150, self._poll)

    def _toggle_from_tray(self):
        self.enabled_var.set(not self.cfg["enabled"])
        self.toggle_enabled()

    def _tick(self, reschedule=True):
        cur = default_output_id()
        name = self.outputs.get(cur)
        if name is None and cur:
            self.outputs = list_outputs(); name = self.outputs.get(cur, "ไม่ทราบ")
        self.current.configure(text=f"เสียงออก: {name or '-'}")
        if not self.cfg["enabled"]:
            self._tray_color(C_OFF)
        elif cur == self.cfg["headphone_id"]:
            self._tray_color(C_HEAD)
        else:
            self._tray_color(C_SPK)
        if reschedule:
            self.after(2000, self._tick)


if __name__ == "__main__":
    App().mainloop()
