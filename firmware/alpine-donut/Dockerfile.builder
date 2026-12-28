# Reproducible cross-architecture Alpine Linux rootfs builder for Echo Dot Gen-3 (MT8516)
# Build with: docker build --platform linux/arm/v7 -f firmware/alpine-donut/Dockerfile.builder -t miku-donut-rootfs .
FROM alpine:3.21

RUN apk add --no-cache \
    openrc \
    alsa-utils \
    alsaconf \
    wpa_supplicant \
    dhcpcd \
    openssh \
    i2c-tools \
    python3 \
    py3-yaml \
    py3-websockets \
    ca-certificates

COPY firmware/alpine-donut/overlay/ /
COPY satellite/miku_satellite /opt/miku-satellite/miku_satellite

RUN chmod +x /etc/init.d/miku-satellite \
    && PY_SITE=$(python3 -c 'import site; print(site.getsitepackages()[0])') \
    && ln -sf /opt/miku-satellite/miku_satellite "${PY_SITE}/miku_satellite" \
    && echo "miku-dot" > /etc/hostname \
    && rc-update add devfs sysinit \
    && rc-update add dmesg sysinit \
    && rc-update add mdev sysinit \
    && rc-update add hwdrivers sysinit \
    && rc-update add modules boot \
    && rc-update add hostname boot \
    && rc-update add networking boot \
    && rc-update add wpa_supplicant boot \
    && rc-update add alsa default \
    && rc-update add sshd default \
    && rc-update add miku-satellite default
