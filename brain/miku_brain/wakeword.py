"""Wake-word detection engine for 'miku' (Sherpa-ONNX zero-training KWS + OpenWakeWord)."""

from __future__ import annotations

import logging
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import BrainConfig

logger = logging.getLogger("miku_brain.wakeword")

SPIECE_UNDERLINE = "\u2581"  # ▁ used by SentencePiece BPE models


def load_bpe_vocab(tokens_path: Path) -> set[str]:
    """Read token strings from a sherpa-onnx tokens.txt file."""
    vocab: set[str] = set()
    with tokens_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            parts = line.strip().split()
            if parts:
                vocab.add(parts[0])
    return vocab


def encode_phrase_to_bpe_tokens(phrase: str, vocab: set[str]) -> list[str]:
    """Greedily segment an uppercase/ascii phrase into valid SentencePiece tokens."""
    cleaned = re.sub(r"[^A-Za-z0-9\s]", "", phrase).strip().upper()
    if not cleaned:
        return []

    tokens: list[str] = []
    for word in cleaned.split():
        candidate = f"{SPIECE_UNDERLINE}{word}"
        idx = 0
        while idx < len(candidate):
            matched: str | None = None
            # Try longest matching subword first
            for end in range(len(candidate), idx, -1):
                piece = candidate[idx:end]
                if piece in vocab:
                    matched = piece
                    idx = end
                    break
            if matched is None:
                # Skip unknown symbol gracefully (e.g. if ▁ alone isn't in vocab)
                ch = candidate[idx]
                if ch in vocab:
                    tokens.append(ch)
                idx += 1
            else:
                tokens.append(matched)
    return tokens


def build_sherpa_keywords_file(
    phrases: list[str],
    tokens_path: Path,
    out_path: Path,
    boosting_score: float = 1.8,
    threshold: float = 0.22,
    canonical_label: str = "MIKU",
) -> Path:
    """Generate a valid sherpa-onnx keywords.txt for custom wake words like 'miku'."""
    vocab = load_bpe_vocab(tokens_path)
    lines: list[str] = []
    seen: set[str] = set()

    for phrase in phrases:
        bpe = encode_phrase_to_bpe_tokens(phrase, vocab)
        if not bpe:
            continue
        token_str = " ".join(bpe)
        if token_str in seen:
            continue
        seen.add(token_str)
        # Format: <tokens> :<boosting> #<threshold> @<label>
        lines.append(
            f"{token_str} :{boosting_score:.2f} #{threshold:.2f} @{canonical_label}"
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    logger.info("Generated Sherpa KWS keywords file at %s with %d variants", out_path, len(lines))
    return out_path


@dataclass
class WakeEvent:
    detected: bool
    keyword: str = ""
    score: float = 0.0
    engine: str = "none"


class WakeStreamSession:
    """Per-satellite streaming wake-word state."""

    def __init__(self, manager: WakeWordManager) -> None:
        self._manager = manager
        self._stream = manager.create_stream()
        self._last_trigger: float = 0.0

    def reset(self) -> None:
        self._stream = self._manager.create_stream()

    def process_pcm16(self, pcm_bytes: bytes, sample_rate: int = 16000) -> WakeEvent:
        if not pcm_bytes or self._manager.active_engine == "disabled":
            return WakeEvent(False, engine=self._manager.active_engine)

        now = time.monotonic()
        if (now - self._last_trigger) < self._manager.cooldown_seconds:
            return WakeEvent(False, engine=self._manager.active_engine)

        event = self._manager.feed_stream(self._stream, pcm_bytes, sample_rate)
        if event.detected:
            self._last_trigger = now
            self.reset()
        return event


class WakeWordManager:
    """Manages 'miku' wake-word engine (Sherpa-ONNX KWS or OpenWakeWord)."""

    def __init__(self, config: BrainConfig) -> None:
        self.cfg = config
        self.active_engine: str = "disabled"
        self.status_detail: str = "Not initialized"
        self._sherpa_kws = None
        self._oww_model_path: Path | None = None
        self._keywords_file: Path | None = None
        self.threshold: float = config.wakeword.threshold
        self.cooldown_seconds: float = config.wakeword.cooldown_seconds
        self._load()

    def _find_sherpa_files(self, model_dir: Path) -> dict[str, Path] | None:
        if not model_dir.exists():
            return None
        tokens = model_dir / "tokens.txt"
        if not tokens.exists():
            return None

        def pick(pattern: str) -> Path | None:
            # Prefer int8 for CPU speed, fall back to fp32
            matches = sorted(model_dir.glob(pattern))
            int8 = [m for m in matches if "int8" in m.name]
            return int8[0] if int8 else (matches[0] if matches else None)

        enc = pick("encoder-*.onnx")
        dec = pick("decoder-*.onnx")
        join = pick("joiner-*.onnx")
        if enc and dec and join:
            return {"tokens": tokens, "encoder": enc, "decoder": dec, "joiner": join}
        return None

    def _load(self) -> None:
        want = self.cfg.wakeword.engine
        if want == "disabled":
            self.active_engine = "disabled"
            self.status_detail = "Wake word disabled by config"
            return

        if want in ("auto", "sherpa_onnx"):
            if self._try_load_sherpa():
                return

        if want in ("auto", "openwakeword"):
            if self._try_load_openwakeword():
                return

        self.active_engine = "disabled"
        self.status_detail = (
            "No wake-word model found. Run `miku-brain download-models` to enable 'miku' detection."
        )
        logger.warning(self.status_detail)

    def _try_load_sherpa(self) -> bool:
        try:
            import sherpa_onnx
        except ImportError:
            logger.info("sherpa-onnx not installed; skipping Sherpa KWS")
            return False

        model_dir = self.cfg.resolve_path(self.cfg.wakeword.sherpa_model_dir)
        files = self._find_sherpa_files(model_dir)
        if not files:
            logger.info("Sherpa KWS model directory not found at %s", model_dir)
            return False

        kw_file = Path(tempfile.gettempdir()) / "miku_dot_keywords.txt"
        build_sherpa_keywords_file(
            phrases=self.cfg.wakeword.phrases,
            tokens_path=files["tokens"],
            out_path=kw_file,
            boosting_score=self.cfg.wakeword.boosting_score,
            threshold=self.threshold,
            canonical_label=self.cfg.wakeword.keyword.upper(),
        )
        self._keywords_file = kw_file

        self._sherpa_kws = sherpa_onnx.KeywordSpotter(
            tokens=str(files["tokens"]),
            encoder=str(files["encoder"]),
            decoder=str(files["decoder"]),
            joiner=str(files["joiner"]),
            num_threads=2,
            keywords_file=str(kw_file),
            keywords_score=self.cfg.wakeword.boosting_score,
            keywords_threshold=self.threshold,
            provider="cpu",
        )
        self.active_engine = "sherpa_onnx"
        self.status_detail = (
            f"Sherpa-ONNX KWS active for '{self.cfg.wakeword.keyword}' "
            f"({len(self.cfg.wakeword.phrases)} phonetic variants)"
        )
        logger.info(self.status_detail)
        return True

    def _try_load_openwakeword(self) -> bool:
        oww_path = self.cfg.resolve_path(self.cfg.wakeword.openwakeword_model_path)
        if not oww_path.exists():
            return False
        try:
            import openwakeword  # noqa: F401
        except ImportError:
            return False
        self._oww_model_path = oww_path
        self.active_engine = "openwakeword"
        self.status_detail = f"OpenWakeWord ONNX active ({oww_path.name})"
        logger.info(self.status_detail)
        return True

    def update_threshold(self, new_threshold: float) -> None:
        self.threshold = float(new_threshold)
        self.cfg.wakeword.threshold = self.threshold
        if self.active_engine == "sherpa_onnx":
            self._try_load_sherpa()

    def create_session(self) -> WakeStreamSession:
        return WakeStreamSession(self)

    def create_stream(self):
        if self.active_engine == "sherpa_onnx" and self._sherpa_kws is not None:
            return self._sherpa_kws.create_stream()
        if self.active_engine == "openwakeword" and self._oww_model_path is not None:
            import openwakeword

            return openwakeword.Model(
                wakeword_models=[str(self._oww_model_path)],
                inference_framework="onnx",
            )
        return None

    def feed_stream(self, stream, pcm_bytes: bytes, sample_rate: int = 16000) -> WakeEvent:
        if stream is None:
            return WakeEvent(False, engine=self.active_engine)

        if self.active_engine == "sherpa_onnx" and self._sherpa_kws is not None:
            samples_int16 = np.frombuffer(pcm_bytes, dtype=np.int16)
            samples_f32 = samples_int16.astype(np.float32) / 32768.0
            stream.accept_waveform(sample_rate, samples_f32)
            while self._sherpa_kws.is_ready(stream):
                self._sherpa_kws.decode_stream(stream)
                result = self._sherpa_kws.get_result(stream)
                if result:
                    self._sherpa_kws.reset_stream(stream)
                    return WakeEvent(
                        detected=True,
                        keyword=result.strip().lower() or self.cfg.wakeword.keyword,
                        score=1.0,
                        engine="sherpa_onnx",
                    )
            return WakeEvent(False, engine="sherpa_onnx")

        if self.active_engine == "openwakeword":
            samples_int16 = np.frombuffer(pcm_bytes, dtype=np.int16)
            preds = stream.predict(samples_int16)
            for name, score in preds.items():
                if float(score) >= self.threshold:
                    stream.reset()
                    return WakeEvent(
                        detected=True,
                        keyword=name,
                        score=float(score),
                        engine="openwakeword",
                    )
            return WakeEvent(False, engine="openwakeword")

        return WakeEvent(False, engine=self.active_engine)
