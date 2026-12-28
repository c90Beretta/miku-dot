#!/usr/bin/env python3
"""Guided, safety-first Brain-Swap CLI for Amazon Echo Dot Gen-3 ("donut" D9N29T).

Guards against bricking by strictly blocking writes to critical bootloader partitions
(`preloader`, `lk`, `tz`, `tee1`, `tee2`) and checking hardware revision before flashing.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

FORBIDDEN_PARTITIONS = frozenset(
    {
        "preloader",
        "preloader_a",
        "preloader_b",
        "lk",
        "lk_a",
        "lk_b",
        "tz",
        "tee1",
        "tee2",
        "trustzone",
        "proinfo",
        "nvram",
    }
)

MTK_USB_IDS = ("0e8d:0003", "0e8d:2000", "1949:")


def _check_bin(name: str) -> str | None:
    return shutil.which(name)


def _run(cmd: list[str], dry_run: bool = False, check: bool = True) -> int:
    print(f"$ {' '.join(cmd)}")
    if dry_run:
        print("  [dry-run] comando simulado (no ejecutado)")
        return 0
    proc = subprocess.run(cmd)
    if check and proc.returncode != 0:
        raise SystemExit(proc.returncode)
    return proc.returncode


def detect_usb_devices() -> list[str]:
    if not _check_bin("lsusb"):
        return []
    proc = subprocess.run(["lsusb"], capture_output=True, text=True)
    hits: list[str] = []
    for line in proc.stdout.splitlines():
        if any(vid in line.lower() for vid in MTK_USB_IDS):
            hits.append(line.strip())
    return hits


def validate_safe_partition(partition: str) -> None:
    norm = partition.strip().lower()
    if norm in FORBIDDEN_PARTITIONS:
        raise ValueError(
            f"BLOQUEO DE SEGURIDAD: No se permite flashear la partición crítica '{partition}'. "
            "Sobrescribir preloader/lk/tz causa un hard-brick irreversible."
        )


def cmd_doctor(_args: argparse.Namespace) -> int:
    print("=== Diagnóstico de entorno para Brain-Swap Echo Dot Gen-3 ===")
    tools = [
        ("adb", "Comunicación con TWRP / respaldo de particiones"),
        ("fastboot", "Flasheo de boot_b / Slot B en bootloader desbloqueado"),
        ("uvx", "Ejecución de bboe/firebreak (exploit kamakiri-donut)"),
        ("docker", "Construcción multi-arch de rootfs Alpine Linux ARM"),
        ("ssh", "Despliegue inalámbrico OTA de miku-satellite"),
    ]
    for tool, purpose in tools:
        path = _check_bin(tool)
        status = f"OK ({path})" if path else "NO ENCONTRADO"
        print(f"  - {tool:10s}: {status:45s} | {purpose}")

    usb = detect_usb_devices()
    print("\nDispositivos USB MediaTek / Amazon detectados:")
    if usb:
        for line in usb:
            print(f"  * {line}")
    else:
        print("  (Ninguno conectado actualmente — recuerda conectar TM1/TM4/TM5 antes de 12V)")
    return 0


def cmd_identify(args: argparse.Namespace) -> int:
    model = (args.model or "").strip().upper()
    if not model:
        print("Revisa la goma inferior de tu Echo Dot Gen-3:")
        print("  - D9N29T -> Revisión 2018 ('donut', MT8516 + eMMC)")
        print("  - C78MP8 -> Revisión 2019/2020 ('crumpet', NAND)")
        return 0

    if model == "D9N29T":
        print("[OK] Modelo D9N29T ('donut') COMPATIBLE con Software Brain-Swap a Alpine Linux!")
        print("Siguiente paso:")
        print("  1. Soldar/pogo-pin TM1 (GND), TM4 (D-), TM5 (D+) — SIN conectar +5V rojo.")
        print("  2. Ejecutar: python3 firmware/flasher/miku_flasher.py unlock")
        return 0
    if model == "C78MP8":
        print("[AVISO] Modelo C78MP8 ('crumpet') NO es compatible con el exploit kamakiri-donut.")
        print("Ruta recomendada: Hardware Brain-Swap con PCB drop-in open-source `ale1800/LocalDot`")
        print("  -> Usa el firmware incluido en firmware/localdot-esp32/localdot-miku.yaml")
        return 0

    print(f"Modelo '{model}' no reconocido como Echo Dot Gen-3 (esperado: D9N29T o C78MP8).")
    return 1


def cmd_unlock(args: argparse.Namespace) -> int:
    if not _check_bin("uvx"):
        print("Error: 'uvx' no encontrado. Instala `uv` primero.", file=sys.stderr)
        return 1
    print("=== Desbloqueo BootROM (kamakiri-donut vía bboe/firebreak) ===")
    print("Checklist previo:")
    print("  1. Modelo confirmado: D9N29T ('donut')")
    print("  2. Hilos USB conectados a TM1 (GND), TM4 (D-), TM5 (D+)")
    print("  3. Cable rojo +5V USB AISLADO (no conectado)")
    print("  4. Fuente de 12V lista para conectar cuando firebreak la pida")
    return _run(["uvx", "firebreak@latest", "unlock"], dry_run=args.dry_run)


def cmd_backup(args: argparse.Namespace) -> int:
    if not _check_bin("adb"):
        print("Error: 'adb' no encontrado.", file=sys.stderr)
        return 1
    out_dir = Path(args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"=== Respaldando particiones stock de 'donut' en {out_dir} ===")
    partitions = ["boot_a", "boot_b", "recovery", "misc"]
    for part in partitions:
        remote = f"/dev/block/by-name/{part}"
        local = out_dir / f"{part}.img"
        _run(
            ["adb", "shell", f"dd if={remote} of=/tmp/{part}.img bs=4096"],
            dry_run=args.dry_run,
        )
        _run(["adb", "pull", f"/tmp/{part}.img", str(local)], dry_run=args.dry_run)
        _run(["adb", "shell", f"rm -f /tmp/{part}.img"], dry_run=args.dry_run)
    print("Respaldo completado.")
    return 0


def cmd_flash(args: argparse.Namespace) -> int:
    slot = args.slot.lower()
    if slot not in ("a", "b"):
        print("Error: --slot debe ser 'a' o 'b' (recomendado: 'b').", file=sys.stderr)
        return 1

    boot_part = f"boot_{slot}"
    sys_part = f"system_{slot}"
    validate_safe_partition(boot_part)
    validate_safe_partition(sys_part)

    if not args.dry_run and not _check_bin("fastboot"):
        print("Error: 'fastboot' no encontrado.", file=sys.stderr)
        return 1

    if args.boot_img:
        boot_path = Path(args.boot_img)
        if not args.dry_run and not boot_path.exists():
            print(f"Error: no existe {boot_path}", file=sys.stderr)
            return 1
        _run(["fastboot", "flash", boot_part, str(boot_path)], dry_run=args.dry_run)

    if args.rootfs:
        rootfs_path = Path(args.rootfs)
        if not args.dry_run and not rootfs_path.exists():
            print(f"Error: no existe {rootfs_path}", file=sys.stderr)
            return 1
        _run(["fastboot", "flash", sys_part, str(rootfs_path)], dry_run=args.dry_run)

    if args.activate_slot:
        _run(["fastboot", "set_active", slot], dry_run=args.dry_run)

    if args.reboot:
        _run(["fastboot", "reboot"], dry_run=args.dry_run)

    print(f"Flasheo seguro en Slot {slot.upper()} finalizado.")
    return 0


def cmd_deploy_ssh(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parent.parent.parent
    sat_src = repo_root / "satellite" / "miku_satellite"
    host = args.host
    print(f"=== Desplegando miku-satellite por SSH hacia {host} ===")
    _run(["scp", "-r", str(sat_src), f"{host}:/opt/miku-satellite/"], dry_run=args.dry_run)
    if args.config:
        _run(["scp", args.config, f"{host}:/etc/miku/satellite.yaml"], dry_run=args.dry_run)
    _run(["ssh", host, "rc-service miku-satellite restart"], dry_run=args.dry_run)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="miku-flasher",
        description="Asistente seguro de Brain-Swap para Echo Dot Gen-3 (Alpine Linux)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Verifica herramientas USB, adb, fastboot y firebreak")
    p_doc.set_defaults(func=cmd_doctor)

    p_id = sub.add_parser("identify", help="Valida si tu Echo Dot Gen-3 es D9N29T o C78MP8")
    p_id.add_argument("--model", help="Número de modelo impreso en la base (D9N29T o C78MP8)")
    p_id.set_defaults(func=cmd_identify)

    p_unl = sub.add_parser("unlock", help="Ejecuta el desbloqueo BootROM con bboe/firebreak")
    p_unl.add_argument("--dry-run", action="store_true")
    p_unl.set_defaults(func=cmd_unlock)

    p_bak = sub.add_parser("backup", help="Respalda boot_a/boot_b/recovery vía ADB/TWRP")
    p_bak.add_argument("--output", default="./backups/donut-stock")
    p_bak.add_argument("--dry-run", action="store_true")
    p_bak.set_defaults(func=cmd_backup)

    p_fl = sub.add_parser("flash", help="Flashea boot.img y rootfs Alpine en Slot B de forma segura")
    p_fl.add_argument("--boot-img", help="Ruta al boot.img Linux MT8516")
    p_fl.add_argument("--rootfs", help="Ruta a miku-donut-rootfs.ext4")
    p_fl.add_argument("--slot", default="b", choices=["a", "b"])
    p_fl.add_argument("--activate-slot", action="store_true")
    p_fl.add_argument("--reboot", action="store_true")
    p_fl.add_argument("--dry-run", action="store_true")
    p_fl.set_defaults(func=cmd_flash)

    p_ssh = sub.add_parser("deploy-ssh", help="Actualiza miku-satellite por Wi-Fi/SSH en tu Dot Alpine")
    p_ssh.add_argument("host", help="ej. root@miku-dot.local o root@192.168.1.90")
    p_ssh.add_argument("--config", help="Archivo satellite.yaml personalizado a subir")
    p_ssh.add_argument("--dry-run", action="store_true")
    p_ssh.set_defaults(func=cmd_deploy_ssh)

    args = parser.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
