"""Natural Spanish/English voice intent router for Miku-Dot smart-speaker skills.

Handles instant local commands (time, date, live weather, now playing, playback,
volume, albums, playlists, collaborative Jam) in <5ms, falling back seamlessly
to the user's local/desktop LLM server for general conversation.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from ..config import BrainConfig
from ..llm import LLMClient
from ..media.manager import MediaManager
from .time_weather import fetch_weather, get_current_time_info


@dataclass
class SkillResult:
    handled: bool
    intent: str
    spoken: str
    data: dict[str, Any] | None = None
    keep_music_paused: bool = False


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _normalize(text: str) -> str:
    cleaned = _strip_accents(text.lower()).strip()
    # Strip leading wake word / polite prefixes
    cleaned = re.sub(
        r"^(?:(?:oye|hey|hola|ok)\s+)?miku[\s,:.!?-]*",
        "",
        cleaned,
    )
    cleaned = re.sub(r"^(?:por favor|porfa)\s+", "", cleaned)
    cleaned = re.sub(r"[¿?¡!]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _clean_entity(raw: str) -> str:
    s = raw.strip(" .,!?\"'«»")
    s = re.sub(r"\s+(?:por favor|porfa|en el dot|en alexa|en miku)$", "", s, flags=re.IGNORECASE)
    return s.strip(" .,!?\"'«»")


class SkillRouter:
    """Routes voice transcripts to smart-speaker capabilities before invoking the LLM."""

    def __init__(
        self,
        config: BrainConfig,
        media: MediaManager,
        llm: LLMClient,
    ) -> None:
        self.cfg = config
        self.media = media
        self.llm = llm

    async def try_handle(self, transcript: str, satellite_id: str = "dot") -> SkillResult | None:
        norm = _normalize(transcript)
        if not norm:
            return None

        # ---- 1. TIME & DATE ----
        if re.search(r"\b(que hora es|dime la hora|la hora|hora actual|what time is it)\b", norm):
            info = get_current_time_info(self.cfg.weather.timezone)
            return SkillResult(True, "time", info["spoken_time"], info)

        if re.search(r"\b(que dia es|que fecha es|fecha de hoy|dia de hoy|what date|what day)\b", norm):
            info = get_current_time_info(self.cfg.weather.timezone)
            return SkillResult(True, "date", info["spoken_date"], info)

        # ---- 2. WEATHER ----
        if re.search(r"\b(clima|tiempo hace|temperatura|va a llover|pronostico|weather)\b", norm):
            city: str | None = None
            m_city = re.search(r"\b(?:en|de|para|in)\s+([a-z0-9\s]{2,40})$", norm)
            if m_city:
                candidate = _clean_entity(m_city.group(1))
                if candidate and candidate not in ("hoy", "ahora", "afuera", "aqui", "mi ciudad"):
                    city = candidate
            wx = await fetch_weather(city, self.cfg.weather)
            return SkillResult(True, "weather", wx["spoken"], wx)

        # ---- 3. NOW PLAYING ----
        if re.search(
            r"\b(que cancion (esta )?sonando|que esta sonando|que suena|que cancion es|como se llama esta cancion|now playing|what song)\b",
            norm,
        ):
            np = await self.media.now_playing()
            return SkillResult(True, "now_playing", np["spoken"], np)

        # ---- 4. VOLUME CONTROL ----
        m_vol_pct = re.search(
            r"\b(?:volumen|pon(?:lo| el volumen)?)\s*(?:al|a|en)?\s*(\d{1,3})\s*(?:%|por ciento)?\b",
            norm,
        )
        if m_vol_pct:
            lvl = int(m_vol_pct.group(1))
            res = await self.media.set_volume(level=lvl)
            return SkillResult(True, "volume_set", res["spoken"], res)

        if re.search(r"\b(volumen al maximo|todo el volumen|volumen maximo)\b", norm):
            res = await self.media.set_volume(level=100)
            return SkillResult(True, "volume_max", res["spoken"], res)

        if re.search(r"\b(volumen al minimo|volumen minimo|silencia el volumen)\b", norm):
            res = await self.media.set_volume(level=10)
            return SkillResult(True, "volume_min", res["spoken"], res)

        if re.search(r"\b(sube(?:le)?(?: el)? volumen|mas volumen|subele|volume up)\b", norm):
            res = await self.media.set_volume(delta=15)
            return SkillResult(True, "volume_up", res["spoken"], res)

        if re.search(r"\b(baja(?:le)?(?: el)? volumen|menos volumen|bajale|volume down)\b", norm):
            res = await self.media.set_volume(delta=-15)
            return SkillResult(True, "volume_down", res["spoken"], res)

        # ---- 5. COLLABORATIVE JAM SESSIONS ----
        if re.search(r"\b(termina|cierra|deten|acaba|para)\s+(?:la\s+)?jam\b", norm):
            res = await self.media.stop_jam()
            return SkillResult(True, "jam_stop", res["spoken"], res)

        m_jam_add = re.search(
            r"\b(?:agrega|anade|pon|mete)\s+(.+?)\s+(?:a|en)\s+(?:la\s+)?jam\b",
            norm,
        )
        if m_jam_add:
            song_q = _clean_entity(m_jam_add.group(1))
            res = await self.media.jam_add_track(song_q, added_by=satellite_id)
            return SkillResult(True, "jam_add", res["spoken"], res)

        m_jam_start = re.search(
            r"\b(?:organiza|inicia|crea|arma|empieza|haz|abre)\s+(?:una\s+)?jam(?:\s+(?:de|con|sobre|tipo)\s+(.+))?\b",
            norm,
        )
        if m_jam_start:
            theme = _clean_entity(m_jam_start.group(1) or "")
            res = await self.media.start_jam(theme=theme, host=satellite_id, llm_client=self.llm)
            return SkillResult(True, "jam_start", res["spoken"], res)

        # ---- 6. PLAYLIST MANAGEMENT ----
        if re.search(r"\b(que playlists tengo|lista(?:me)? (?:mis )?playlists|mis playlists|cuales son mis playlists)\b", norm):
            pls = self.media.list_playlists()
            if not pls:
                return SkillResult(
                    True,
                    "playlist_list",
                    "Todavía no tienes playlists guardadas. Puedes decirme: crea una playlist llamada Favoritas.",
                    {"playlists": []},
                )
            names = ", ".join(f"{p['name']} ({len(p['tracks'])})" for p in pls[:8])
            label = "playlist" if len(pls) == 1 else "playlists"
            return SkillResult(
                True,
                "playlist_list",
                f"Tienes {len(pls)} {label}: {names}.",
                {"playlists": pls},
            )

        m_pl_create = re.search(
            r"\b(?:crea|haz|nueva|organiza)\s+(?:una\s+)?(?:playlist|lista(?: de reproduccion)?)\s*(?:llamada|de|con nombre|para)?\s+(.+)$",
            norm,
        )
        if m_pl_create:
            pl_name = _clean_entity(m_pl_create.group(1))
            res = await self.media.create_playlist(pl_name)
            return SkillResult(True, "playlist_create", res["spoken"], res)

        m_pl_del = re.search(
            r"\b(?:elimina|borra)\s+(?:la\s+|mi\s+)?(?:playlist|lista)\s+(.+)$",
            norm,
        )
        if m_pl_del:
            pl_name = _clean_entity(m_pl_del.group(1))
            res = await self.media.delete_playlist(pl_name)
            return SkillResult(True, "playlist_delete", res["spoken"], res)

        m_pl_add_current = re.search(
            r"\b(?:agrega|anade|guarda|mete)\s+(?:esta cancion|lo que suena|esto)\s+(?:a|en)\s+(?:la\s+|mi\s+)?(?:playlist|lista)\s+(.+)$",
            norm,
        )
        if m_pl_add_current:
            pl_name = _clean_entity(m_pl_add_current.group(1))
            res = await self.media.add_to_playlist(pl_name, track_query=None)
            return SkillResult(True, "playlist_add_current", res["spoken"], res)

        m_pl_add_song = re.search(
            r"\b(?:agrega|anade|guarda|mete)\s+(.+?)\s+(?:a|en)\s+(?:la\s+|mi\s+)?(?:playlist|lista)\s+(.+)$",
            norm,
        )
        if m_pl_add_song:
            song_q = _clean_entity(m_pl_add_song.group(1))
            pl_name = _clean_entity(m_pl_add_song.group(2))
            res = await self.media.add_to_playlist(pl_name, track_query=song_q)
            return SkillResult(True, "playlist_add_song", res["spoken"], res)

        m_pl_remove = re.search(
            r"\b(?:quita|elimina|saca|borra)\s+(.+?)\s+de\s+(?:la\s+|mi\s+)?(?:playlist|lista)\s+(.+)$",
            norm,
        )
        if m_pl_remove:
            song_q = _clean_entity(m_pl_remove.group(1))
            pl_name = _clean_entity(m_pl_remove.group(2))
            res = await self.media.remove_from_playlist(pl_name, song_q)
            return SkillResult(True, "playlist_remove", res["spoken"], res)

        m_pl_play = re.search(
            r"\b(?:pon|reproduce|toca|escucha)\s+(?:la\s+|mi\s+)?(?:playlist|lista)\s+(.+)$",
            norm,
        )
        if m_pl_play:
            raw_pl = m_pl_play.group(1)
            shuffle = bool(re.search(r"\b(aleatorio|shuffle|mezclada)\b", raw_pl))
            pl_name = _clean_entity(re.sub(r"\b(?:en\s+)?(?:modo\s+)?(aleatorio|shuffle|mezclada)\b", "", raw_pl))
            res = await self.media.play_playlist(pl_name, shuffle=shuffle)
            return SkillResult(True, "playlist_play", res["spoken"], res)

        # ---- 7. PLAYBACK TRANSPORT (PAUSE / STOP / RESUME / NEXT / PREV) ----
        if re.search(r"\b(pausa(?: la musica)?|pon pausa|pausar|pause)\b", norm):
            res = await self.media.pause()
            return SkillResult(True, "media_pause", res["spoken"], res, keep_music_paused=True)

        if re.search(r"\b(para(?: la musica)?|deten(?: la musica)?|apaga la musica|stop music|detener)\b", norm):
            res = await self.media.stop()
            return SkillResult(True, "media_stop", res["spoken"], res, keep_music_paused=True)

        if re.search(
            r"\b(reanuda(?: la musica)?|continua(?: la musica)?|sigue reproduciendo|pon la musica|dale play|resume)\b",
            norm,
        ):
            res = await self.media.resume()
            return SkillResult(True, "media_resume", res["spoken"], res)

        if re.search(
            r"\b(siguiente(?: cancion)?|cambia(?: de)? cancion|salta(?: esta)? cancion|skip|next song|next track)\b",
            norm,
        ):
            res = await self.media.next_track()
            return SkillResult(True, "media_next", res["spoken"], res)

        if re.search(
            r"\b(cancion anterior|anterior|regresa(?: la cancion)?|vuelve a la anterior|previous song|previous track)\b",
            norm,
        ):
            res = await self.media.previous_track()
            return SkillResult(True, "media_previous", res["spoken"], res)

        # ---- 8. PLAY ALBUM ----
        m_album = re.search(
            r"\b(?:pon|reproduce|toca|quiero escuchar|escucha)\s+(?:el\s+)?(?:album|disco)\s+(.+)$",
            norm,
        )
        if m_album:
            album_q = _clean_entity(m_album.group(1))
            res = await self.media.play_album(album_q, added_by=satellite_id)
            return SkillResult(True, "play_album", res["spoken"], res)

        # ---- 9. PLAY SONG / ARTIST ----
        m_play = re.search(
            r"\b(?:pon(?:me)?|reproduce|toca|quiero escuchar)\s+(?:la cancion\s+|musica de\s+|canciones de\s+)?(.+)$",
            norm,
        )
        if m_play:
            target = _clean_entity(m_play.group(1))
            # Avoid stealing non-music phrases like "pon una alarma" or "pon atencion"
            if target and not re.match(r"^(una alarma|atencion|un recordatorio|un temporizador)", target):
                if target in ("musica", "algo de musica", "algo"):
                    res = await self.media.resume()
                    return SkillResult(True, "media_resume", res["spoken"], res)
                res = await self.media.play_query(target, added_by=satellite_id)
                return SkillResult(True, "play_song", res["spoken"], res)

        return None
