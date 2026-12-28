# Guía Física y de Flasheo: Brain-Swap Echo Dot Gen-3 (`donut` → Alpine Linux)

> ⚠️ **ADVERTENCIA DE HARDWARE**: Abrir tu Echo Dot anula la garantía de Amazon. Si manipulas particiones críticas (`preloader`, `lk`, `tz`) fuera del flujo automatizado puedes dejar el equipo inservible (*hard brick*). Sigue los pasos en orden y **siempre respalda antes de escribir**.

---

## Paso 0: Verifica el Modelo Exacto (Antes de Desarmar)

Voltea tu Echo Dot 3ra Generación y busca el número de modelo en la goma inferior:
- **`D9N29T` (`donut`, 2018)** → Continúa con la **Ruta A (Software Brain-Swap a Alpine Linux)** usando los pasos 1 a 5 de esta guía.
- **`C78MP8` (`crumpet`, 2019/2020)** → El exploit BootROM no funciona en esta placa. Usa la **Ruta B (Hardware Brain-Swap con PCB `LocalDot`)** en `firmware/localdot-esp32/localdot-miku.yaml`.

> 💡 **Consejo**: Mantén el Echo Dot desconectado del Wi-Fi antes de hacer el proceso para evitar actualizaciones OTA de Amazon.

---

## Ruta A: Software Brain-Swap (`D9N29T` → Alpine Linux + `miku-satellite`)

### Paso 1: Preparar la Laptop Linux (Pre-flight)

Ejecuta el asistente de diagnóstico incluido:
```bash
python3 firmware/flasher/miku_flasher.py doctor
```
Herramientas requeridas en tu laptop Linux:
- `adb` y `fastboot` (Android platform-tools)
- `uv` (para ejecutar `uvx firebreak@latest`)
- `docker` o herramientas `chroot`/`qemu-user-static` (para construir el rootfs Alpine ARM)
- Cable USB-A macho cortado/expuesto (solo necesitas 3 hilos: **GND**, **D-**, **D+**) o adaptador pogo-pin 3D. **NO conectes el cable rojo (+5V) del USB** — el Echo Dot se alimenta con su propio cargador original de 12V.

### Paso 2: Acceso a los Pads USB Internos

1. Retira la base de goma inferior del Echo Dot (está pegada con adhesivo suave; un poco de calor facilita despegarla limpia).
2. Retira los 4 tornillos Torx T6 para acceder a la cara inferior de la placa lógica.
3. Localiza los pads de prueba cerca del borde de la PCB:

| Pad en PCB (`donut`) | Señal USB | Color típico cable USB | Notas |
|---|---|---|---|
| **TM1** (o blindaje metálico) | **GND** | Negro | Masa común |
| **TM4** | **USB D−** | Blanco | Datos negativo |
| **TM5** | **USB D+** | Verde | Datos positivo |
| *(No conectar)* | *VBUS +5V* | *Rojo (aislar!)* | El Dot usa su fuente DC de 12V |

4. Suelda hilos finos (30 AWG) o usa un jig de pogo-pins en `TM1`, `TM4` y `TM5`.

### Paso 3: Desbloqueo del Bootloader con `firebreak` (`kamakiri-donut`)

1. Conecta el USB (TM1/TM4/TM5) a tu laptop **sin** conectar todavía el cargador de 12V del Dot.
2. Ejecuta el asistente seguro:
   ```bash
   python3 firmware/flasher/miku_flasher.py unlock
   ```
   Internamente este paso invoca `uvx firebreak@latest unlock` y vigila la aparición del dispositivo MediaTek BootROM (`0e8d:0003` o `0e8d:2000`) cuando conectas la alimentación de 12V.
3. Al finalizar, el Echo Dot tendrá bootloader desbloqueado (`amonet`/`lk`) y acceso a **Fastboot** y **TWRP**:
   - **Volumen −** al encender → Modo Fastboot
   - **Volumen +** al encender → Modo Recovery (TWRP)
4. **Respaldo obligatorio**:
   ```bash
   python3 firmware/flasher/miku_flasher.py backup --output ./backups/donut-stock
   ```

### Paso 4: Construir la Imagen Alpine Linux + `miku-satellite`

Configura tu Wi-Fi y la IP de tu laptop / PC de escritorio:
```bash
cp firmware/alpine-donut/overlay/etc/wpa_supplicant/wpa_supplicant.conf.example \
   firmware/alpine-donut/overlay/etc/wpa_supplicant/wpa_supplicant.conf
# Edita SSID y contraseña

# Edita las IPs de tu laptop y PC de escritorio en:
# firmware/alpine-donut/overlay/etc/miku/satellite.yaml
```

Construye el sistema de archivos raíz Alpine Linux ARM (sin ningún archivo de Amazon):
```bash
bash firmware/alpine-donut/build-rootfs.sh --arch armv7 --out firmware/out/miku-donut-rootfs.ext4
```
*(Si dispones del kernel compilado para MT8516 `zImage` + `mt8516-donut.dtb` extraído de tu respaldo o del árbol TECHO5, empaquétalo con `firmware/alpine-donut/pack-bootimg.sh`.)*

### Paso 5: Flashear a Slot B (Sin Tocar Bootloader Crítico)

Con el Echo Dot en modo Fastboot / TWRP conectado por USB:
```bash
python3 firmware/flasher/miku_flasher.py flash \
  --boot-img firmware/out/miku-donut-boot.img \
  --rootfs firmware/out/miku-donut-rootfs.ext4 \
  --slot b
```

Al reiniciar en Slot B:
1. El anillo LED hará una animación de arranque **Miku Teal (`#39C5BB`)**.
2. Alpine Linux levanta Wi-Fi, **ALSA `dmix`** (compartido entre voz Kokoro y música), **Spotify Connect (`librespot`)**, **Bluetooth A2DP (`bluez-alsa`)** y el servicio OpenRC `/etc/init.d/miku-satellite`.
3. `miku-satellite` se conecta por WebSocket a `miku-brain` en tu laptop o PC de escritorio.
4. En tu app de Spotify verás el dispositivo **"Miku Dot"** por Wi-Fi (o emparéjalo por Bluetooth ejecutando `ssh root@miku-dot.local miku-bt-pair.sh`).
5. Di **"Miku"** → la música se pausa suavemente → el anillo brilla en turquesa → habla → **Kokoro** te responde por el altavoz del Dot y la música se reanuda sola.

---

## Ruta B: Hardware Brain-Swap (`C78MP8` / `crumpet` con `LocalDot`)

Si tu Echo Dot Gen-3 es modelo `C78MP8` (`crumpet`):
1. Consigue o manda fabricar la placa open-hardware **[ale1800/LocalDot](https://github.com/ale1800/LocalDot)** (ESP32-P4 + ESP32-S3, archivos KiCad + BOM públicos bajo licencia CERN-OHL-S-2.0).
2. Desatornilla la placa inferior original del Echo Dot, desconecta el flex de micrófonos/LEDs y el cable del altavoz, y conéctalos a la placa `LocalDot` (cero soldadura).
3. Flashea el firmware puente de `firmware/localdot-esp32/localdot-miku.yaml` apuntando a la IP de `miku-brain` en tu laptop o PC.
