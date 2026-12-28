# Investigación Técnica: Brain-Swap en Amazon Echo Dot 3ra Generación

> Estado del arte verificado para liberar un **Amazon Echo Dot 3rd Gen** del ecosistema Amazon/Fire OS y convertirlo en una interfaz de voz dedicada (**"Miku"** + **Kokoro TTS** + **servidor IA local en laptop o PC de escritorio**).

---

## 1. Identificación de Hardware (¡Paso Crítico Antes de Abrir!)

Amazon fabricó **dos revisiones internas distintas** bajo el mismo nombre comercial *Echo Dot (3rd Generation)*. El número de modelo está impreso en la base de goma:

| Característica | Revisión 2018 (`donut`) | Revisión 2019/2020 (`crumpet`) |
|---|---|---|
| **Modelo en la base** | **`D9N29T`** | **`C78MP8`** |
| **SoC** | MediaTek **MT8516** (Quad-core ARM Cortex-A35 64-bit, 1.3 GHz) | MediaTek MT8516 (variante revisada) |
| **RAM** | 512 MB LPDDR3 | 512 MB |
| **Almacenamiento** | 4 GB **eMMC** | **Raw NAND Flash** |
| **Wi-Fi / Bluetooth** | MediaTek MT7658CSN / MT7668 | MediaTek MT7658 / MT7668 |
| **Arreglo de Micrófonos** | 4 micrófonos analógicos + 2x **TI TLV320ADC3101** (ADC estéreo con mini-DSP, I²C + I²S) | 4 micrófonos analógicos + TI TLV320ADC3101 |
| **Amplificador de Altavoz** | **TI TAS5770** / Clase-D (I²C + I²S) + jack 3.5mm | Clase-D TI + jack 3.5mm |
| **Anillo LED (12 RGB)** | **ISSI IS31FL3236A** (driver I²C de 36 canales de corriente constante) | ISSI IS31FL3236A |
| **Exploit de BootROM (`kamakiri`)** | **SÍ FUNCIONA** (desbloqueo total sin cambiar placa) | **NO FUNCIONA** (BootROM parcheado + NAND) |
| **Ruta Brain-Swap Recomendada** | **Software Brain-Swap: Alpine Linux + Kernel Linux MT8516 (Slot B)** | **Hardware Brain-Swap: PCB drop-in `LocalDot` (ESP32-P4 + ESP32-S3)** |

---

## 2. Proyectos Open-Source Existentes Analizados

### A. Desbloqueo de Bootloader (Hardware Stock `D9N29T` / `donut`)
1. **`kamakiri-donut`** (R0rt1z2 / k4y0z / xyz, XDA Developers):
   - Explota una vulnerabilidad en la BootROM del MediaTek MT8516 a través de los pads internos USB debajo de la base de goma (`TM1`/blindaje = GND, `TM4` = USB D-, `TM5` = USB D+).
   - Permite volcar la memoria eMMC completa, instalar un bootloader Little Kernel (`lk`) desbloqueado (`amonet`) y arrancar TWRP / imágenes `boot.img` sin firmar.
2. **`bboe/firebreak`** (`https://github.com/bboe/firebreak`):
   - Herramienta CLI moderna en Python (`uvx firebreak@latest unlock`) que automatiza `kamakiri-donut`, respaldos y desbloqueo de forma segura y repetible.
   - **Regla de oro anti-brick**: Nunca sobrescribir `preloader`, `lk` o `tz` manualmente fuera del flujo verificado.

### B. Sistemas Operativos Linux Libres de Amazon (Kernel + Rootfs)
1. **`HuskerMinion/techo5-dot`** (`https://github.com/HuskerMinion/techo5-dot`):
   - Demuestra de forma madura el **brain-swap completo sin Fire OS** en Echo Dot 3 (`donut`): ejecuta **Alpine Linux** con un kernel Linux adaptado para MT8516 en el **Slot B** (dejando intacta la partición de recuperación si se desea), eliminando 100% los binarios y la telemetría de Amazon Alexa.
   - Usa ALSA directo para el arreglo de 4 micrófonos y el altavoz, drivers Linux nativos para el anillo LED y `evdev` para los botones físicos.
2. **`aslater3/LibreEcho`** (`https://github.com/aslater3/LibreEcho`):
   - Iniciativa de SO Linux independiente con interfaz web; trackea `donut` (MT8516, Issue #348) con investigación detallada de device trees, audio TI y anillo LED.
3. **`Pinna`** (`https://getpinna.dev`):
   - Distribución alternativa enfocada en privacidad para transformar dispositivos Echo en satélites locales de voz y agentes IA con actualizaciones firmadas.
4. **`Gamer92000/echo-dot-assist`** (`https://github.com/Gamer92000/echo-dot-assist`):
   - Ruta alternativa que mantiene Fire OS rooteado únicamente para reutilizar `libpryon.so` / `libmixerAPI.so`. **Descartada como ruta principal** porque el usuario solicitó explícitamente abandonar el sistema de Amazon y usar un kernel Linux propio.

### C. Reemplazo Físico de Placa Madre (Para `C78MP8` / `crumpet` o mod físico)
1. **`ale1800/LocalDot`** (`https://github.com/ale1800/LocalDot`, licencia CERN-OHL-S-2.0):
   - PCB *drop-in* open-hardware que sustituye la placa inferior del Echo Dot 3 (compatible con `donut` **y** `crumpet`) sin soldadura ni cortar la carcasa.
   - Arquitectura dual: **ESP32-P4** (DSP dedicado para los 4 micrófonos, beamforming y cancelación de eco) + **ESP32-S3** (Wi-Fi, botones, anillo LED y red).

---

## 3. Decisión de Kernel y Arquitectura de `miku-dot`

Para cumplir todos los requisitos — **cero sistema de Amazon**, **escuchar "miku"**, **responder con Kokoro**, y **conectarse a la IA alojada en laptop o PC de escritorio** — `miku-dot` adopta una arquitectura **Satélite Ligero + Cerebro IA Local**:

### Decisión de Kernel y SO en el Echo Dot Gen-3
- **Sistema Operativo**: **Alpine Linux (musl libc + OpenRC)** — ocupa ~60 MB en RAM en reposo (crítico en los 512 MB del MT8516), arranca en < 8 segundos, sistema de archivos limpio sin capas de Android/Fire OS ni demonios de Amazon.
- **Kernel Linux**: **Kernel Linux ARM para MT8516** (compatibilidad con el árbol de dispositivos `donut` de TECHO5 / Linux 4.4-mt8516 o port mainline 6.x según disponibilidad de módulos Wi-Fi MT7668) con:
  - `leds-is31fl32xx` (driver oficial del kernel Linux para el anillo LED ISSI IS31FL3236A bajo `/sys/class/leds/` + fallback directo por `/dev/i2c-*` usando el mapa de registros del datasheet).
  - `ALSA SoC` (`snd-soc-mt8516`, `tlv320adc3101`, `tas5770`) para captura a 16 kHz mono/4-canales y reproducción por el altavoz integrado.
  - `evdev` (`/dev/input/event*`) para los 4 botones físicos (Acción, Mute, Vol+, Vol-).
  - Instalado en **Slot B** (A/B seguro).
- **Respaldo para hardware `crumpet` (`C78MP8`)**: Se incluye configuración lista para **`LocalDot` (ESP32-S3 + ESP32-P4)** hablando el mismo protocolo con `miku-brain`.

### División Inteligente de Cómputo (Por qué el Dot no corre el LLM ni Kokoro)
El MT8516 del Echo Dot tiene 4 núcleos Cortex-A35 y solo 512 MB de RAM. Intentar correr Whisper + Kokoro-82M + LLM dentro del Dot es inviable. Por eso:

```
┌──────────────────────────────────────────────┐          WebSocket LAN (PCM 16kHz + JSON)         ┌────────────────────────────────────────────────────────┐
│   ECHO DOT GEN-3 (Alpine Linux / LocalDot)   │ ◄───────────────────────────────────────────────► │      MIKU BRAIN (Laptop o PC de Escritorio)            │
│                                              │                                                   │                                                        │
│ • Mic array (4x) -> ALSA 16kHz PCM           │   Audio stream (con puerta VAD local opcional)    │ • Wake Word "miku": Sherpa-ONNX KWS (sin entrenar!)    │
│ • Botones físicos (evdev: Acción/Mute/Vol)   │ ────────────────────────────────────────────────► │   + soporte opcional para modelos .onnx OpenWakeWord   │
│ • Anillo 12 LEDs RGB (IS31FL3236A / sysfs)   │                                                   │ • VAD Endpointing adaptativo (detecta fin de frase)    │
│ • Altavoz interno -> ALSA playback + chimes  │ ◄──────────────────────────────────────────────── │ • STT Local: faster-whisper (int8 CPU / GPU)           │
│ • Failover automático: Laptop <-> PC Escrit. │   Audio Kokoro TTS (streaming por oración) + LED  │ • LLM Streaming: API OpenAI-compatible (Ollama,        │
│                                              │                                                   │   llama.cpp, vLLM, LM Studio, servidor IA propio)      │
│   *También corre en modo Simulador en tu PC* │                                                   │ • TTS: Kokoro-82M ONNX (ef_dora / em_alex / af_heart)  │
└──────────────────────────────────────────────┘                                                   └────────────────────────────────────────────────────────┘
```

### Por qué esta pila de IA es ideal
1. **Wake Word `"miku"` inmediato sin horas de entrenamiento**:
   - Motor principal: **`sherpa-onnx` Open-Vocabulary Keyword Spotter** (`sherpa-onnx-kws-zipformer-gigaspeech-3.3M`, solo ~15 MB). Permite definir `"miku"` (y variantes fonéticas como `MEE KOO`, `MI KU`) en `keywords.txt` y detectarlo offline en tiempo real en CPU sin entrenar redes neuronales.
   - Motor secundario opcional: **`openWakeWord`** (`.onnx` dedicado) si más adelante deseas entrenar un clasificador específico para tu voz con `scripts/train-miku-wakeword.py`.
2. **TTS Kokoro-82M en streaming por oración**:
   - Usa **`kokoro-onnx` v1.0 (`int8`, ~114 MB)** + **`espeak-ng` / `misaki`**, con soporte nativo para voces en **español** (`ef_dora` femenina, `em_alex` masculina), inglés (`af_heart`, `af_bella`) y japonés (`jf_alpha`).
   - Mientras el LLM genera tokens en streaming, `miku-brain` divide la respuesta por oraciones y sintetiza/transmite la primera frase al Dot en < 1 segundo (latencia percibida ultra baja).
   - También soporta conectarse a un servidor externo **`Kokoro-FastAPI`** si ya lo corres en tu PC de escritorio.
3. **Failover transparente entre Laptop y PC de Escritorio**:
   - `miku-satellite` acepta una lista ordenada de servidores `brain_servers` (por ejemplo: 1° PC de escritorio con GPU, 2° Laptop actual) y reconecta automáticamente si uno se apaga o entra en suspensión.
   - Desde el panel web de `miku-brain` puedes alternar perfiles de servidor IA (Ollama, llama.cpp, vLLM, LM Studio, remoto) en un clic sin reiniciar el Dot.
