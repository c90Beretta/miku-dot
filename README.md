# Miku-Dot

**Brain-Swap completo para Amazon Echo Dot (3ra Generación)** — sin Amazon, sin Alexa, sin Fire OS.
Corre **Alpine Linux + Kernel Linux MT8516** en el Echo Dot (o placa open-hardware `LocalDot` ESP32-P4/S3 para revisiones `C78MP8`), escucha la palabra de activación **"Miku"**, conecta con tu servidor IA en tu **laptop o PC de escritorio** (Ollama, llama.cpp, vLLM, LM Studio o cualquier API OpenAI-compatible) y responde en tiempo real usando **Kokoro TTS**.

---

## Arquitectura

```
  Echo Dot Gen-3 (Alpine Linux)               Laptop / PC de Escritorio (Miku-Brain)
 ┌──────────────────────────────┐             ┌──────────────────────────────────────┐
 │ • Kernel Linux MT8516        │  WebSocket  │ • Wake Word "Miku" (Sherpa-ONNX KWS) │
 │ • Rootfs Alpine + OpenRC     │ ◄═════════► │ • VAD Endpointing adaptativo         │
 │ • ALSA 4-Mic + Altavoz TI    │ PCM 16kHz + │ • STT Local (faster-whisper int8)    │
 │ • Anillo 12 LEDs IS31FL3236A │ JSON estado │ • LLM Streaming (Laptop / PC GPU)    │
 │ • Botones físicos (evdev)    │             │ • TTS Kokoro-82M ONNX (ef_dora/es)   │
 │ • Failover Laptop <-> PC     │             │ • Consola Web + Simulador en vivo    │
 └──────────────────────────────┘             └──────────────────────────────────────┘
```

### Documentación Técnica
- [docs/RESEARCH-BRAIN-SWAP.md](docs/RESEARCH-BRAIN-SWAP.md) — Investigación completa (`donut` D9N29T vs `crumpet` C78MP8, `firebreak`/`kamakiri-donut`, `techo5-dot`, `LibreEcho`, `Pinna`, `LocalDot` y decisión de kernel Linux).
- [docs/HARDWARE-FLASH-GUIDE.md](docs/HARDWARE-FLASH-GUIDE.md) — Guía paso a paso de apertura, pads USB (`TM1`/`TM4`/`TM5`), desbloqueo seguro con `firebreak`, construcción de Alpine Linux y flasheo a **Slot B**.
- [docs/PROTOCOL.md](docs/PROTOCOL.md) — Especificación del protocolo WebSocket binario de audio y control.

---

## Comandos de Voz Integrados (Sin Amazon)

Miku responde al instante (<5 ms) a funciones de bocina inteligente con **pausa automática (ducking)** de música cuando la llamas, y envía el resto de preguntas a tu servidor IA local o de escritorio:

- **Hora y fecha**: *"Miku, ¿qué hora es?"*, *"¿qué día es hoy?"*
- **Clima en vivo (Open-Meteo, gratis sin API key)**: *"¿cómo está el clima?"*, *"¿qué clima hace en Monterrey?"*
- **Ahora sonando**: *"¿qué canción está sonando?"* (lee tanto el reproductor integrado como Spotify/MPRIS en tu PC)
- **Control de reproducción y volumen**: *"pausa la música"*, *"continúa"*, *"detén la música"*, *"siguiente canción"*, *"canción anterior"*, *"sube el volumen"*, *"volumen al 50%"*
- **Canciones, artistas y álbumes completos**: *"pon World is Mine"*, *"reproduce el álbum Random Access Memories"*
- **Playlists persistentes**: *"crea una playlist llamada Gimnasio"*, *"agrega esta canción a la playlist Gimnasio"*, *"agrega Instant Crush a la playlist Gimnasio"*, *"pon mi playlist Gimnasio en aleatorio"*, *"¿qué playlists tengo?"*
- **Jam Colaborativa (con AI DJ y sala web en `/jam`)**: *"organiza una jam de rock en español"*, *"agrega Música Ligera a la jam"*, *"termina la jam"*. Tus invitados en el mismo Wi-Fi abren `http://<IP_DE_TU_PC>:8765/jam` desde su celular para agregar y votar canciones en la cola en vivo.

---

## Integración Spotify (Sin Spotify Web API Key)

El Echo Dot Gen-3 con Alpine Linux ya incluye **dos vías** para sonar música de Spotify compartiendo el altavoz con Kokoro TTS vía ALSA `dmix`:

1. **Spotify Connect por Wi-Fi (`librespot`)** *(recomendado)*: al arrancar Alpine Linux, tu Echo Dot aparece nativamente en la app de Spotify (laptop, PC de escritorio y celular) como **"Miku Dot"** a 320 kbps sin depender de Bluetooth.
2. **Bluetooth A2DP Sink (`bluez` + `bluez-alsa`)**: ejecuta `miku-bt-pair.sh` por SSH en el Echo Dot y emparéjalo como bocina Bluetooth **"Miku Dot"**. El micrófono sigue viajando por Wi-Fi a `miku-brain`, así que el audio de música nunca baja a calidad telefónica.

### Control Total de Spotify Desktop desde Miku-Brain (Cero Credenciales)
- **Automático vía MPRIS (`playerctl`)**: con Spotify abierto en Linux, Miku ya lee la canción actual, pausa/reanuda (con ducking automático al decir *"Miku"*), cambia pista y ajusta volumen.
- **Búsqueda de canciones, álbumes completos, cola y playlists de Spotify vía Spicetify** *(1 comando, cero API key)*:
  ```bash
  bash integrations/spicetify/install-spicetify-bridge.sh
  ```
  Esto instala `miku-bridge.js` en tu Spicetify, conectándolo por WebSocket local (`ws://127.0.0.1:8765/ws/spotify-bridge`) a `miku-brain`. Así, cuando le digas *"Miku, pon el álbum Random Access Memories"* o *"pon mi playlist de Spotify"*, Miku lo busca y reproduce directamente en tu Spotify sonando en el Echo Dot.

---

## Inicio Rápido (Prueba hoy mismo en tu Laptop antes de abrir el Echo Dot)

### 1. Instalar entorno local (Python 3.12 + `uv`)
```bash
bash scripts/setup-dev.sh
```

### 2. Descargar modelos locales (Kokoro-82M ONNX + Sherpa-ONNX KWS para "Miku")
```bash
.venv/bin/miku-brain download-models
```

### 3. Configurar tu servidor IA (Laptop o PC de escritorio)
Edita `brain/config.yaml` (o cámbialo en vivo desde la consola web):
- **Laptop local (Ollama)**: `http://127.0.0.1:11434/v1`
- **PC de escritorio (Ollama / vLLM / llama.cpp / LM Studio)**: `http://<IP_PC>:11434/v1`

### 4. Iniciar `miku-brain` y abrir la Consola Web
```bash
.venv/bin/miku-brain serve
```
Abre **http://127.0.0.1:8765** en tu navegador:
- Verás el **anillo virtual de 12 LEDs** del Echo Dot reaccionando en tiempo real.
- Pulsa **"Conectar micrófono de esta PC"** (o inicia `.venv/bin/miku-satellite run`) y di **"Miku"** para probar todo el flujo con **Kokoro**.
- Desde la pestaña **Servidor IA** puedes alternar al vuelo entre tu laptop y tu PC de escritorio.

---

## Brain-Swap Físico al Echo Dot Gen-3 (`D9N29T`)

1. Verifica tu modelo y herramientas:
   ```bash
   python3 firmware/flasher/miku_flasher.py doctor
   python3 firmware/flasher/miku_flasher.py identify --model D9N29T
   ```
2. Desbloquea el bootloader con `bboe/firebreak` (pads `TM1` GND, `TM4` D-, `TM5` D+, **sin +5V rojo**):
   ```bash
   python3 firmware/flasher/miku_flasher.py unlock
   python3 firmware/flasher/miku_flasher.py backup --output ./backups/donut-stock
   ```
3. Construye el rootfs **Alpine Linux** libre de Amazon:
   ```bash
   bash firmware/alpine-donut/build-rootfs.sh --arch armv7 --out firmware/out/miku-donut-rootfs.ext4
   ```
4. Flashea a **Slot B** (el asistente bloquea automáticamente escrituras a `preloader`/`lk`/`tz` para evitar bricks):
   ```bash
   python3 firmware/flasher/miku_flasher.py flash \
     --boot-img firmware/out/miku-donut-boot.img \
     --rootfs firmware/out/miku-donut-rootfs.ext4 \
     --slot b --activate-slot --reboot
   ```
5. Actualizaciones inalámbricas posteriores por Wi-Fi/SSH:
   ```bash
   python3 firmware/flasher/miku_flasher.py deploy-ssh root@miku-dot.local
   ```

*(Si tu Echo Dot Gen-3 es revisión `C78MP8` / `crumpet`, consulta la Ruta B con la placa drop-in `ale1800/LocalDot` en `firmware/localdot-esp32/localdot-miku.yaml`.)*

---

## Comandos Útiles y Pruebas

```bash
# Diagnóstico completo de motores, modelos y servidor IA
.venv/bin/miku-brain doctor

# Generar audio de prueba en español con Kokoro-82M ONNX
.venv/bin/miku-brain test-tts "Hola, soy Miku corriendo en Linux." -o prueba.wav

# Calibrar y verificar detección offline de la palabra "miku"
.venv/bin/python scripts/train-miku-wakeword.py

# Ejecutar toda la suite de pruebas (brain + satellite + flasher)
.venv/bin/pytest brain/tests satellite/tests
```
