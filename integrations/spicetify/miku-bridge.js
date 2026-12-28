// NAME: Miku-Dot Spotify Bridge
// AUTHOR: Miku-Dot (https://github.com/c90Beretta/miku-dot)
// DESCRIPTION: Keyless local WebSocket bridge connecting Spotify Desktop (Spicetify) to Miku-Brain.
//              Enables voice search, full album playback, queue, playlists, and Jam with ZERO Spotify API keys.

(function MikuDotBridge() {
  const DEFAULT_WS_URL = "ws://127.0.0.1:8765/ws/spotify-bridge";

  function getWsUrl() {
    try {
      return localStorage.getItem("miku_brain_spotify_ws") || DEFAULT_WS_URL;
    } catch (_) {
      return DEFAULT_WS_URL;
    }
  }

  function extractCurrentTrack() {
    const data = Spicetify.Player?.data;
    const item = data?.item || data?.track;
    if (!item) return null;
    const meta = item.metadata || {};
    const artists =
      Array.isArray(item.artists) && item.artists.length
        ? item.artists.map((a) => a.name).join(", ")
        : meta.artist_name || "Spotify";
    const durMs = Number(item.duration?.milliseconds || meta.duration || 0);
    return {
      title: item.name || meta.title || "",
      artist: artists,
      album: item.album?.name || meta.album_title || "",
      uri: item.uri || "",
      duration_sec: Math.round(durMs / 1000),
      thumbnail: meta.image_xlarge_url || meta.image_url || "",
    };
  }

  async function handleRpc(cmd, params = {}) {
    switch (cmd) {
      case "now_playing": {
        return {
          ok: true,
          is_playing: Boolean(Spicetify.Player.isPlaying()),
          volume: Math.round((Spicetify.Player.getVolume() || 0) * 100),
          track: extractCurrentTrack(),
        };
      }

      case "search": {
        const query = String(params.query || "").trim();
        const kind = params.kind === "album" ? "album" : "track";
        const limit = Math.max(1, Math.min(20, Number(params.limit || 5)));
        if (!query) return { ok: false, error: "empty query" };

        const url = `https://api.spotify.com/v1/search?q=${encodeURIComponent(query)}&type=${kind}&limit=${limit}`;
        const body = await Spicetify.CosmosAsync.get(url);

        if (kind === "album") {
          const albums = body?.albums?.items || [];
          const items = albums.map((alb) => ({
            title: alb.name,
            artist: (alb.artists || []).map((a) => a.name).join(", ") || "Spotify",
            album: alb.name,
            uri: alb.uri,
            duration_sec: 0,
            thumbnail: alb.images?.[0]?.url || "",
          }));
          return { ok: true, items };
        }

        const tracks = body?.tracks?.items || [];
        const items = tracks.map((tr) => ({
          title: tr.name,
          artist: (tr.artists || []).map((a) => a.name).join(", ") || "Spotify",
          album: tr.album?.name || "",
          uri: tr.uri,
          duration_sec: Math.round((tr.duration_ms || 0) / 1000),
          thumbnail: tr.album?.images?.[0]?.url || "",
        }));
        return { ok: true, items };
      }

      case "play_uri": {
        const uri = String(params.uri || "");
        if (!uri) return { ok: false, error: "missing uri" };
        if (typeof params.shuffle === "boolean") {
          Spicetify.Player.setShuffle(params.shuffle);
        }
        await Spicetify.Player.playUri(uri);
        return { ok: true, uri };
      }

      case "add_to_queue": {
        const uri = String(params.uri || "");
        if (!uri) return { ok: false, error: "missing uri" };
        await Spicetify.addToQueue([{ uri }]);
        return { ok: true, uri };
      }

      case "pause":
        Spicetify.Player.pause();
        return { ok: true };

      case "play":
        Spicetify.Player.play();
        return { ok: true };

      case "next":
        Spicetify.Player.next();
        return { ok: true };

      case "previous":
        Spicetify.Player.back();
        return { ok: true };

      case "set_volume": {
        const level = Math.max(0, Math.min(1, Number(params.level ?? 0.7)));
        Spicetify.Player.setVolume(level);
        return { ok: true, level };
      }

      case "list_playlists": {
        const body = await Spicetify.CosmosAsync.get("https://api.spotify.com/v1/me/playlists?limit=50");
        const items = (body?.items || []).map((pl) => ({
          id: pl.id,
          name: pl.name,
          uri: pl.uri,
          tracks_total: pl.tracks?.total || 0,
        }));
        return { ok: true, items };
      }

      case "create_playlist": {
        const name = String(params.name || "").trim();
        if (!name) return { ok: false, error: "empty playlist name" };
        if (Spicetify.Platform?.RootlistAPI?.createPlaylist) {
          const uri = await Spicetify.Platform.RootlistAPI.createPlaylist(name, { before: "start" });
          return { ok: true, uri, name };
        }
        return { ok: false, error: "RootlistAPI unavailable" };
      }

      case "add_to_playlist": {
        const playlistUri = String(params.playlist_uri || "");
        const trackUri = String(params.track_uri || "");
        if (!playlistUri || !trackUri) return { ok: false, error: "missing uri" };
        if (Spicetify.Platform?.PlaylistAPI?.add) {
          await Spicetify.Platform.PlaylistAPI.add(playlistUri, [trackUri], { after: "end" });
          return { ok: true };
        }
        return { ok: false, error: "PlaylistAPI unavailable" };
      }

      default:
        return { ok: false, error: `unknown command: ${cmd}` };
    }
  }

  function startBridge() {
    if (!window.Spicetify?.Player || !window.Spicetify?.CosmosAsync) {
      setTimeout(startBridge, 500);
      return;
    }

    let ws = null;
    let reconnectTimer = null;

    function pushState() {
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      ws.send(
        JSON.stringify({
          type: "player_state",
          is_playing: Boolean(Spicetify.Player.isPlaying()),
          volume: Math.round((Spicetify.Player.getVolume() || 0) * 100),
          track: extractCurrentTrack(),
        })
      );
    }

    function connect() {
      clearTimeout(reconnectTimer);
      try {
        ws = new WebSocket(getWsUrl());
      } catch (_) {
        reconnectTimer = setTimeout(connect, 3000);
        return;
      }

      ws.onopen = () => {
        ws.send(
          JSON.stringify({
            type: "hello",
            client: "spicetify",
            version: Spicetify.Config?.version || "unknown",
          })
        );
        pushState();
      };

      ws.onmessage = async (ev) => {
        let msg;
        try {
          msg = JSON.parse(ev.data);
        } catch (_) {
          return;
        }
        if (msg.type !== "rpc") return;
        let result;
        try {
          result = await handleRpc(msg.cmd, msg.params || {});
        } catch (err) {
          result = { ok: false, error: String(err?.message || err) };
        }
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "rpc_result", id: msg.id, ...result }));
        }
      };

      ws.onclose = () => {
        reconnectTimer = setTimeout(connect, 3000);
      };

      ws.onerror = () => {
        try {
          ws.close();
        } catch (_) {}
      };
    }

    Spicetify.Player.addEventListener("songchange", pushState);
    Spicetify.Player.addEventListener("onplaypause", pushState);
    connect();
    console.info("[Miku-Dot] Spicetify bridge active ->", getWsUrl());
  }

  startBridge();
})();
