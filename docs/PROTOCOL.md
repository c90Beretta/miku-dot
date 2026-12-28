# Protocolo WebSocket `miku-dot` (v1)

Comunicación dúplex de baja latencia entre cualquier satélite (`miku-satellite` en Alpine Linux, simulador de escritorio, interfaz web o puente ESP32 `LocalDot`) y `miku-brain` (Laptop / PC de escritorio).

## Endpoint
`ws://<BRAIN_HOST>:8765/ws/satellite/{satellite_id}`

## Frames Binarios (Audio PCM Crudo)
Para latencia mínima y cero overhead de JSON/Base64:
- **Satélite → Cerebro**: PCM 16-bit signed little-endian (`int16`), **16,000 Hz**, **mono** (chunks de 1280 muestras = 80 ms = 2560 bytes, o 512 muestras = 32 ms = 1024 bytes).
- **Cerebro → Satélite**: PCM 16-bit signed little-endian (`int16`), **16,000 Hz** (o sample rate indicado en `tts_start`), **mono**, transmitido en chunks de ~4096 bytes mientras Kokoro sintetiza frase por frase.

## Mensajes JSON (Control y Telemetría)

### Satélite → Cerebro
```json
{
  "type": "hello",
  "satellite_id": "echo-dot-escritorio",
  "hardware": "echo-dot-gen3-donut",
  "os": "alpine-linux",
  "sample_rate": 16000,
  "channels": 1,
  "led_count": 12,
  "capabilities": ["led_ring", "buttons", "speaker", "local_vad"]
}
```
```json
{ "type": "button", "button": "action" | "mute" | "vol_up" | "vol_down", "pressed": true }
```
```json
{ "type": "wake_local", "keyword": "miku", "score": 0.94 }
```
```json
{ "type": "text_prompt", "text": "Hola Miku, ¿qué hora es?" }
```
```json
{ "type": "interrupt" }
```
```json
{ "type": "ping", "ts": 1735400000.0 }
```

### Cerebro → Satélite
```json
{
  "type": "state",
  "state": "idle" | "wake" | "listening" | "thinking" | "speaking" | "muted" | "error",
  "detail": "Escuchando...",
  "color": "#39C5BB"
}
```
```json
{
  "type": "transcript",
  "role": "user" | "assistant",
  "text": "Hola Miku, ¿cómo está el servidor?",
  "final": true
}
```
```json
{
  "type": "tts_start",
  "sample_rate": 24000,
  "channels": 1,
  "format": "pcm_s16le",
  "voice": "ef_dora",
  "sentence": "¡Hola! Todo funciona al cien."
}
```
```json
{ "type": "tts_end", "interrupted": false }
```
```json
{ "type": "volume", "level": 75 }
```
```json
{ "type": "pong", "ts": 1735400000.0 }
```
