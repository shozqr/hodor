"""STM32 kartını web uygulaması olmadan, doğrudan seri porttan test eder.

Örnekler (venv içinde):
    python scripts/seri_test.py                     # ST-LINK'i bul, PING + STATUS gönder
    python scripts/seri_test.py OPEN 2000 STATUS    # röleyi 2 sn çek
    python scripts/seri_test.py --listen 15         # 15 sn boyunca olayları dinle (mavi butona basın)
    python scripts/seri_test.py --port sim PING     # kart olmadan benzetimle dene

Not: Web uygulaması (Docker) çalışıyorsa portu o kullanır; önce "docker compose stop app" yapın.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import devices  # noqa: E402
from app.serial_link import SerialLink  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="auto", help="auto | /dev/ttyACM0 | sim")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--listen", type=float, default=1.0, help="komutlardan sonra olay dinleme süresi (sn)")
    ap.add_argument("commands", nargs="*", help="gönderilecek komutlar (varsayılan: PING STATUS)")
    args = ap.parse_args()

    # "OPEN 2000" gibi argümanlı komutları birleştir
    cmds: list[str] = []
    for tok in args.commands or ["PING", "STATUS"]:
        if tok.isdigit() and cmds:
            cmds[-1] += f" {tok}"
        else:
            cmds.append(tok.upper())

    if args.port == "auto":
        found = devices.find_stlink_port()
        print("Bulunan portlar:")
        for p in devices.list_serial_ports():
            print(f"  {p['device']:14} {p['product'] or p['description'] or ''} {'<- ST-LINK' if p['is_stlink'] else ''}")
        if not found:
            print("ST-LINK bulunamadı. Kart takılı mı? (Linux'ta kullanıcı 'uucp'/'dialout' grubunda olmalı)")
            return 1

    link = SerialLink(on_event=lambda line: print(f"  ⚡ OLAY  ← {line}"))
    link.configure(args.port, args.baud)
    link.start()
    for _ in range(30):
        if link.connected:
            break
        time.sleep(0.1)
    if not link.connected:
        print(f"Bağlanılamadı: {link.status.get('error')}")
        return 1
    print(f"Bağlandı: {link.status['port']} @ {args.baud}")
    time.sleep(0.3)  # bağlanınca gönderilen otomatik PING/STATUS cevapları gelsin

    ok = True
    for cmd in cmds:
        try:
            t0 = time.perf_counter()
            resp = link.command(cmd)
            print(f"  → {cmd:12} ← {resp}   ({(time.perf_counter() - t0) * 1000:.1f} ms)")
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"  → {cmd:12} ✗ {exc}")
    if args.listen > 0:
        print(f"{args.listen:.0f} sn olay dinleniyor... (Ctrl+C ile çık)")
        try:
            time.sleep(args.listen)
        except KeyboardInterrupt:
            pass
    link.stop()
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
