"""CLI for Miku-Brain: serve, download-models, test-tts, test-llm, doctor."""

from __future__ import annotations

import argparse
import asyncio
import logging
import shutil
import tarfile
from pathlib import Path

import httpx
import uvicorn
from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TransferSpeedColumn,
)
from rich.table import Table

from .config import load_config
from .llm import LLMClient
from .server import create_app
from .tts_kokoro import KokoroTTSEngine, pcm16_to_wav
from .wakeword import WakeWordManager

console = Console()

MODEL_ARTIFACTS = {
    "kokoro_model": {
        "url": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.int8.onnx",
        "filename": "kokoro-v1.0.int8.onnx",
        "desc": "Kokoro-82M v1.0 int8 ONNX (~114 MB)",
    },
    "kokoro_voices": {
        "url": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin",
        "filename": "voices-v1.0.bin",
        "desc": "Kokoro v1.0 Voices Pack (~28 MB)",
    },
    "sherpa_kws": {
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2",
        "filename": "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2",
        "extract_dir": "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01",
        "desc": "Sherpa-ONNX Open-Vocab KWS for 'miku' (~15 MB)",
    },
}


def _download_file(url: str, dest: Path, label: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with httpx.stream("GET", url, follow_redirects=True, timeout=180.0) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length", 0))
        with Progress(
            TextColumn("[cyan]{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            console=console,
        ) as progress:
            task = progress.add_task(label, total=total or None)
            with tmp.open("wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=65536):
                    fh.write(chunk)
                    progress.update(task, advance=len(chunk))
    tmp.replace(dest)


def cmd_download_models(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    models_dir = cfg.resolve_path(cfg.models_dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    console.print(f"[bold cyan]Descargando modelos a:[/] {models_dir}")

    for key, meta in MODEL_ARTIFACTS.items():
        if args.only and key not in args.only:
            continue
        target = models_dir / meta["filename"]
        extract_dir = meta.get("extract_dir")
        if extract_dir and (models_dir / extract_dir).exists() and not args.force:
            console.print(f"  [green]OK[/] {meta['desc']} ya extraído en {extract_dir}")
            continue
        if target.exists() and not extract_dir and not args.force:
            console.print(f"  [green]OK[/] {meta['desc']} ya existe ({target.name})")
            continue

        _download_file(meta["url"], target, meta["desc"])
        if extract_dir:
            console.print(f"  Extrayendo {target.name}...")
            with tarfile.open(target, "r:bz2") as tf:
                tf.extractall(path=models_dir, filter="data")
            target.unlink(missing_ok=True)
            console.print(f"  [green]Listo[/] {extract_dir}")

    console.print("[bold green]Todos los modelos descargados y listos.[/]")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    cfg = load_config(args.config)
    host = args.host or cfg.server.host
    port = args.port or cfg.server.port
    app = create_app(cfg)
    console.print(
        f"[bold cyan]Miku-Brain[/] escuchando en [bold]http://{host}:{port}[/] "
        f"(WebSocket: ws://{host}:{port}/ws/satellite/<id>)"
    )
    uvicorn.run(app, host=host, port=port, log_level="debug" if args.debug else "info")
    return 0


def cmd_test_tts(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    tts = KokoroTTSEngine(cfg)
    console.print(f"Motor TTS activo: [cyan]{tts.active_engine}[/] ({tts.status_detail})")
    synth = asyncio.run(
        tts.synthesize(args.text, voice=args.voice, speed=args.speed, lang=args.lang)
    )
    wav_bytes = pcm16_to_wav(synth.pcm16, synth.sample_rate)
    out = Path(args.output)
    out.write_bytes(wav_bytes)
    duration = (len(synth.pcm16) / 2) / synth.sample_rate
    console.print(
        f"[green]Audio generado:[/] {out} ({duration:.2f}s @ {synth.sample_rate}Hz, "
        f"engine={synth.engine}, voice={synth.voice})"
    )
    return 0


def cmd_test_llm(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    client = LLMClient(cfg.llm)
    prof = cfg.llm.get_active_profile()
    console.print(f"Probando servidor IA: [cyan]{prof.label}[/] ({prof.base_url}, model={prof.model})")
    res = asyncio.run(client.test_connection(prof))
    if not res["ok"]:
        console.print(f"[red]Error de conexión:[/] {res['error']}")
        return 1
    console.print(f"[green]Conectado![/] Modelos disponibles: {res['available_models'][:10]}")
    if args.prompt:
        async def _stream():
            async for tok in client.stream_reply("cli-test", args.prompt):
                print(tok, end="", flush=True)
            print()

        asyncio.run(_stream())
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    wake = WakeWordManager(cfg)
    tts = KokoroTTSEngine(cfg)
    llm = LLMClient(cfg.llm)
    llm_check = asyncio.run(llm.test_connection())

    table = Table(title="Diagnóstico Miku-Brain")
    table.add_column("Componente", style="bold")
    table.add_column("Estado")
    table.add_column("Detalle")

    table.add_row(
        "Wake Word ('miku')",
        "[green]OK[/]" if wake.active_engine != "disabled" else "[yellow]FALTA MODELO[/]",
        f"{wake.active_engine} — {wake.status_detail}",
    )
    table.add_row(
        "Kokoro TTS",
        "[green]OK[/]" if tts.active_engine == "kokoro_onnx" else "[yellow]FALLBACK[/]",
        f"{tts.active_engine} — {tts.status_detail}",
    )
    table.add_row(
        "espeak-ng",
        "[green]OK[/]" if shutil.which("espeak-ng") else "[red]NO INSTALADO[/]",
        shutil.which("espeak-ng") or "Instala espeak-ng para fonemización de español",
    )
    table.add_row(
        "STT (Whisper)",
        "[green]CONFIGURADO[/]",
        f"{cfg.stt.engine} ({cfg.stt.model}, lang={cfg.stt.language})",
    )
    table.add_row(
        "Servidor IA (LLM)",
        "[green]CONECTADO[/]" if llm_check["ok"] else "[yellow]SIN RESPUESTA[/]",
        f"{llm_check['base_url']} ({llm_check.get('error') or 'OK'})",
    )
    console.print(table)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="miku-brain", description="Servidor IA de voz para Miku-Dot")
    parser.add_argument("-c", "--config", help="Ruta a config.yaml", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Inicia el servidor FastAPI + WebSocket + Control Center")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument("--debug", action="store_true")
    p_serve.set_defaults(func=cmd_serve)

    p_dl = sub.add_parser("download-models", help="Descarga Kokoro ONNX v1.0 y Sherpa-ONNX KWS")
    p_dl.add_argument("--only", nargs="*", choices=list(MODEL_ARTIFACTS.keys()))
    p_dl.add_argument("--force", action="store_true")
    p_dl.set_defaults(func=cmd_download_models)

    p_tts = sub.add_parser("test-tts", help="Genera un WAV de prueba con Kokoro TTS")
    p_tts.add_argument("text")
    p_tts.add_argument("-o", "--output", default="test_miku.wav")
    p_tts.add_argument("--voice", default=None)
    p_tts.add_argument("--lang", default=None)
    p_tts.add_argument("--speed", type=float, default=None)
    p_tts.set_defaults(func=cmd_test_tts)

    p_llm = sub.add_parser("test-llm", help="Prueba la conexión al servidor IA (laptop o PC)")
    p_llm.add_argument("prompt", nargs="?", default=None)
    p_llm.set_defaults(func=cmd_test_llm)

    p_doc = sub.add_parser("doctor", help="Verifica modelos, dependencias y conexión al servidor IA")
    p_doc.set_defaults(func=cmd_doctor)

    args = parser.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
