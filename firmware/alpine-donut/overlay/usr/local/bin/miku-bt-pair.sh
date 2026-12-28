#!/bin/sh
# Enables Bluetooth discoverable + NoInputNoOutput auto-accept pairing mode on Echo Dot Gen-3.
set -e

echo "[miku-bt] Activando modo emparejamiento Bluetooth A2DP ('Miku Dot')..."
bluetoothctl <<'EOF'
power on
system-alias Miku Dot
discoverable on
pairable on
agent NoInputNoOutput
default-agent
EOF

echo "[miku-bt] Listo. Busca 'Miku Dot' en el Bluetooth de tu laptop, PC de escritorio o celular."
