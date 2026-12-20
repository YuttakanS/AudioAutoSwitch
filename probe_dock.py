"""
probe_dock.py -- หาสัญญาณตอนวางหูฟังลงแท่นชาร์จ (dongle ยังเสียบอยู่)
ติดตั้ง: pip install hidapi pycaw comtypes
รัน:     python probe_dock.py
แล้ว: ใส่หูฟัง รอ 5 วิ -> วางลงแท่น รอ 10 วิ -> หยิบขึ้นมา รอ 10 วิ -> Ctrl+C
ส่งผลลัพธ์ทั้งหมดกลับมา
"""
import sys, time
sys.coinit_flags = 0
import hid
from pycaw.utils import AudioUtilities

KEY = "mchose"

# ---- 1) สถานะ audio endpoint (render + capture) ----
def endpoint_states():
    out = {}
    for d in AudioUtilities.GetAllDevices():
        if d.FriendlyName and KEY in d.FriendlyName.lower():
            out[d.FriendlyName] = str(d.state)
    return out

# ---- 2) HID interface ของ dongle ----
devs = [d for d in hid.enumerate()
        if KEY in (d.get("product_string") or "").lower()
        or KEY in (d.get("manufacturer_string") or "").lower()]
if not devs:
    print("ไม่เจอ HID ชื่อ MCHOSE -- รายการ HID ทั้งหมด:")
    for d in hid.enumerate():
        print(f"  {d['vendor_id']:04x}:{d['product_id']:04x}  {d.get('manufacturer_string')} | {d.get('product_string')}")
    sys.exit()

vid, pid = devs[0]["vendor_id"], devs[0]["product_id"]
handles = []
for d in hid.enumerate(vid, pid):
    tag = f"if{d['interface_number']} up=0x{d['usage_page']:04x} u=0x{d['usage']:04x}"
    try:
        h = hid.device(); h.open_path(d["path"]); h.set_nonblocking(1)
        handles.append((tag, h)); print("เปิดได้ :", tag)
    except Exception as e:
        print("เปิดไม่ได้:", tag, "-", e)

print(f"\nVID:PID = {vid:04x}:{pid:04x}\nเริ่มฟัง... (Ctrl+C เพื่อจบ)\n")
last_ep = endpoint_states(); print("endpoints:", last_ep)
last_rep = {}
try:
    while True:
        for tag, h in handles:
            try:
                r = h.read(64)
            except Exception:
                r = None
            if r and last_rep.get(tag) != r:
                last_rep[tag] = r
                print(f"[{time.strftime('%H:%M:%S')}] HID {tag}: {' '.join(f'{b:02x}' for b in r)}")
        ep = endpoint_states()
        if ep != last_ep:
            print(f"[{time.strftime('%H:%M:%S')}] endpoints เปลี่ยน: {ep}"); last_ep = ep
        time.sleep(0.05)
except KeyboardInterrupt:
    pass
