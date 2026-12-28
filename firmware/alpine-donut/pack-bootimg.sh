#!/usr/bin/env bash
# Packs an MT8516 Linux kernel + optional DTB + initramfs into a Fastboot-compatible boot.img
# for Echo Dot Gen-3 ("donut", D9N29T) unlocked with firebreak / kamakiri-donut.
set -euo pipefail

KERNEL=""
RAMDISK=""
DTB=""
OUT_IMG="firmware/out/miku-donut-boot.img"
ROOT_DEV="/dev/mmcblk0p14"
EXTRA_CMDLINE=""

usage() {
    cat <<EOF
Uso: $0 --kernel <zImage|Image.gz> --ramdisk <initramfs.cpio.gz> [opciones]
  --dtb <mt8516-donut.dtb>   Device Tree Blob a anexar al kernel (opcional si ya va incluido)
  --root-dev <dev>           Partición raíz en Slot B (default: /dev/mmcblk0p14)
  --out <path>               Ruta del boot.img resultante
  --cmdline <args>           Argumentos extra de kernel
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --kernel) KERNEL="$2"; shift 2 ;;
        --ramdisk) RAMDISK="$2"; shift 2 ;;
        --dtb) DTB="$2"; shift 2 ;;
        --root-dev) ROOT_DEV="$2"; shift 2 ;;
        --out) OUT_IMG="$2"; shift 2 ;;
        --cmdline) EXTRA_CMDLINE="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Opción desconocida: $1" >&2; usage; exit 1 ;;
    esac
done

if [[ -z "${KERNEL}" || -z "${RAMDISK}" ]]; then
    echo "Error: --kernel y --ramdisk son obligatorios." >&2
    usage
    exit 1
fi

if ! command -v mkbootimg >/dev/null 2>&1; then
    echo "Error: 'mkbootimg' no está instalado. Instálalo con: pip install mkbootimg" >&2
    exit 1
fi

mkdir -p "$(dirname "${OUT_IMG}")"
KERNEL_PAYLOAD="${KERNEL}"

if [[ -n "${DTB}" ]]; then
    KERNEL_PAYLOAD="$(mktemp /tmp/miku-kernel-dtb.XXXXXX)"
    trap 'rm -f "${KERNEL_PAYLOAD}"' EXIT
    cat "${KERNEL}" "${DTB}" > "${KERNEL_PAYLOAD}"
fi

CMDLINE="console=ttyS0,921600n1 root=${ROOT_DEV} rw rootwait init=/sbin/init ${EXTRA_CMDLINE}"

mkbootimg \
    --kernel "${KERNEL_PAYLOAD}" \
    --ramdisk "${RAMDISK}" \
    --base 0x40078000 \
    --pagesize 2048 \
    --kernel_offset 0x00008000 \
    --ramdisk_offset 0x05000000 \
    --tags_offset 0x04000000 \
    --cmdline "${CMDLINE}" \
    -o "${OUT_IMG}"

echo "[pack-bootimg] boot.img generado correctamente: ${OUT_IMG}"
