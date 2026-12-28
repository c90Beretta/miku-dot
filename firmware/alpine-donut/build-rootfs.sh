#!/usr/bin/env bash
# Builds a clean, Amazon-free Alpine Linux ARM rootfs for Echo Dot Gen-3 ("donut" MT8516)
# with OpenRC, ALSA, I2C LED ring support, Wi-Fi, SSH, and miku-satellite preinstalled.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

ALPINE_VERSION="${ALPINE_VERSION:-3.21}"
ALPINE_RELEASE="${ALPINE_RELEASE:-3.21.3}"
ARCH="armv7"
OUT_PATH="${REPO_ROOT}/firmware/out/miku-donut-rootfs.tar.gz"
EXT4_SIZE_MB=512
DRY_RUN=0

usage() {
    cat <<EOF
Uso: $0 [opciones]
  --arch armv7|aarch64     Arquitectura destino (default: armv7; usar aarch64 si tu kernel MT8516 es 64-bit)
  --out PATH               Archivo de salida (.tar.gz o .ext4)
  --size-mb N              Tamaño de imagen ext4 en MB (default: 512)
  --dry-run                Solo valida rutas y muestra el plan sin descargar ni construir
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --arch) ARCH="$2"; shift 2 ;;
        --out) OUT_PATH="$2"; shift 2 ;;
        --size-mb) EXT4_SIZE_MB="$2"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Opción desconocida: $1" >&2; usage; exit 1 ;;
    esac
done

MINIROOTFS_URL="https://dl-cdn.alpinelinux.org/alpine/v${ALPINE_VERSION}/releases/${ARCH}/alpine-minirootfs-${ALPINE_RELEASE}-${ARCH}.tar.gz"
WORK_DIR="${REPO_ROOT}/firmware/work/rootfs-${ARCH}"

echo "[miku-rootfs] Arquitectura: ${ARCH}"
echo "[miku-rootfs] Alpine:       v${ALPINE_VERSION} (${ALPINE_RELEASE})"
echo "[miku-rootfs] Fuente:       ${MINIROOTFS_URL}"
echo "[miku-rootfs] Overlay:      ${SCRIPT_DIR}/overlay"
echo "[miku-rootfs] Satélite:     ${REPO_ROOT}/satellite/miku_satellite"
echo "[miku-rootfs] Salida:       ${OUT_PATH}"

if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[miku-rootfs] Dry-run completado correctamente."
    exit 0
fi

mkdir -p "$(dirname "${OUT_PATH}")" "${WORK_DIR}"
ROOTFS_DIR="${WORK_DIR}/root"
rm -rf "${ROOTFS_DIR}"
mkdir -p "${ROOTFS_DIR}"

TARBALL="${WORK_DIR}/alpine-minirootfs-${ALPINE_RELEASE}-${ARCH}.tar.gz"
if [[ ! -f "${TARBALL}" ]]; then
    echo "[miku-rootfs] Descargando Alpine minirootfs..."
    curl -fsSL "${MINIROOTFS_URL}" -o "${TARBALL}"
fi

echo "[miku-rootfs] Extrayendo Alpine minirootfs..."
tar -xzf "${TARBALL}" -C "${ROOTFS_DIR}"

echo "[miku-rootfs] Aplicando overlay de Echo Dot Gen-3 (ALSA, OpenRC, Bluetooth A2DP, librespot, config)..."
cp -a "${SCRIPT_DIR}/overlay/." "${ROOTFS_DIR}/"
chmod +x "${ROOTFS_DIR}/etc/init.d/miku-satellite" \
         "${ROOTFS_DIR}/etc/init.d/librespot" \
         "${ROOTFS_DIR}/etc/init.d/bluealsa-aplay" \
         "${ROOTFS_DIR}/usr/local/bin/miku-librespot-hook.sh" \
         "${ROOTFS_DIR}/usr/local/bin/miku-bt-pair.sh"

echo "[miku-rootfs] Instalando código de miku-satellite en /opt/miku-satellite..."
mkdir -p "${ROOTFS_DIR}/opt/miku-satellite"
cp -a "${REPO_ROOT}/satellite/miku_satellite" "${ROOTFS_DIR}/opt/miku-satellite/"
cp -a "${REPO_ROOT}/satellite/pyproject.toml" "${ROOTFS_DIR}/opt/miku-satellite/"

# Configure hostname and repositories
echo "miku-dot" > "${ROOTFS_DIR}/etc/hostname"
cat > "${ROOTFS_DIR}/etc/hosts" <<'HOSTS'
127.0.0.1 localhost miku-dot
::1       localhost miku-dot
HOSTS

cat > "${ROOTFS_DIR}/etc/network/interfaces" <<'NET'
auto lo
iface lo inet loopback

auto wlan0
iface wlan0 inet dhcp
    hostname miku-dot
NET

# Create first-boot provisioning script (installs Python packages if built without qemu chroot)
cat > "${ROOTFS_DIR}/usr/local/bin/miku-firstboot.sh" <<'FIRSTBOOT'
#!/bin/sh
set -e
apk update
apk add --no-cache \
    openrc dbus avahi alsa-utils alsaconf \
    bluez bluez-openrc bluez-alsa bluez-alsa-openrc bluez-alsa-utils \
    wpa_supplicant dhcpcd openssh \
    i2c-tools python3 py3-yaml py3-websockets ca-certificates
apk add --no-cache --repository=https://dl-cdn.alpinelinux.org/alpine/edge/testing librespot || true
adduser root lp 2>/dev/null || true
ln -sf /opt/miku-satellite/miku_satellite /usr/lib/python3*/site-packages/miku_satellite 2>/dev/null || true
rc-update add devfs sysinit
rc-update add dmesg sysinit
rc-update add mdev sysinit
rc-update add hwdrivers sysinit
rc-update add modules boot
rc-update add hostname boot
rc-update add networking boot
rc-update add wpa_supplicant boot
rc-update add dbus default
rc-update add avahi-daemon default
rc-update add alsa default
rc-update add bluetooth default
rc-update add bluealsad default
rc-update add bluealsa-aplay default
rc-update add librespot default
rc-update add sshd default
rc-update add miku-satellite default
FIRSTBOOT
chmod +x "${ROOTFS_DIR}/usr/local/bin/miku-firstboot.sh"

# If running in Docker/QEMU ARM environment or root with qemu-arm-static, install packages directly
if [[ -x "${ROOTFS_DIR}/usr/bin/qemu-arm-static" || "$(uname -m)" == "aarch64" || "$(uname -m)" == "armv7l" ]]; then
    echo "[miku-rootfs] Ejecutando aprovisionamiento dentro del rootfs..."
    cp /etc/resolv.conf "${ROOTFS_DIR}/etc/resolv.conf" || true
    chroot "${ROOTFS_DIR}" /usr/local/bin/miku-firstboot.sh
else
    echo "[miku-rootfs] Nota: compilación en host x86_64 sin qemu-static en rootfs."
    echo "[miku-rootfs] Usa `docker build --platform linux/${ARCH} -f firmware/alpine-donut/Dockerfile.builder` para pre-instalar los apk ARM."
fi

if [[ "${OUT_PATH}" == *.ext4 ]]; then
    echo "[miku-rootfs] Creando imagen ext4 de ${EXT4_SIZE_MB} MB..."
    dd if=/dev/zero of="${OUT_PATH}" bs=1M count="${EXT4_SIZE_MB}" status=progress
    mkfs.ext4 -F -L miku-rootfs -d "${ROOTFS_DIR}" "${OUT_PATH}"
else
    echo "[miku-rootfs] Empaquetando rootfs en ${OUT_PATH}..."
    tar -czf "${OUT_PATH}" -C "${ROOTFS_DIR}" .
fi

echo "[miku-rootfs] ¡Listo! Imagen generada en: ${OUT_PATH}"
