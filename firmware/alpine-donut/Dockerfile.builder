# Reproducible cross-architecture Alpine Linux rootfs builder for Echo Dot Gen-3 (MT8516)
# Includes: OpenRC, ALSA dmix, miku-satellite, Spotify Connect (librespot), and Bluetooth A2DP Sink (bluez-alsa)
# Build with: docker build --platform linux/arm/v7 -f firmware/alpine-donut/Dockerfile.builder -t miku-donut-rootfs .
FROM alpine:3.21

RUN echo "https://dl-cdn.alpinelinux.org/alpine/v3.21/community" >> /etc/apk/repositories \
    && apk add --no-cache \
    openrc \
    dbus \
    avahi \
    alsa-utils \
    alsaconf \
    bluez \
    bluez-openrc \
    bluez-alsa \
    bluez-alsa-openrc \
    bluez-alsa-utils \
    wpa_supplicant \
    dhcpcd \
    openssh \
    i2c-tools \
    python3 \
    py3-yaml \
    py3-websockets \
    ca-certificates \
    && (apk add --no-cache --repository=https://dl-cdn.alpinelinux.org/alpine/edge/testing librespot || true)

COPY firmware/alpine-donut/overlay/ /
COPY satellite/miku_satellite /opt/miku-satellite/miku_satellite

RUN chmod +x /etc/init.d/miku-satellite \
             /etc/init.d/librespot \
             /etc/init.d/bluealsa-aplay \
             /usr/local/bin/miku-librespot-hook.sh \
             /usr/local/bin/miku-bt-pair.sh \
    && PY_SITE=$(python3 -c 'import site; print(site.getsitepackages()[0])') \
    && ln -sf /opt/miku-satellite/miku_satellite "${PY_SITE}/miku_satellite" \
    && adduser root lp 2>/dev/null || true \
    && echo "miku-dot" > /etc/hostname \
    && rc-update add devfs sysinit \
    && rc-update add dmesg sysinit \
    && rc-update add mdev sysinit \
    && rc-update add hwdrivers sysinit \
    && rc-update add modules boot \
    && rc-update add hostname boot \
    && rc-update add networking boot \
    && rc-update add wpa_supplicant boot \
    && rc-update add dbus default \
    && rc-update add avahi-daemon default \
    && rc-update add alsa default \
    && rc-update add bluetooth default \
    && rc-update add bluealsad default \
    && rc-update add bluealsa-aplay default \
    && rc-update add librespot default \
    && rc-update add sshd default \
    && rc-update add miku-satellite default
