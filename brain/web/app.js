(() => {
  const LED_COUNT = 12;
  const STATE_LABELS = {
    idle: "En espera",
    wake: "¡Miku activada!",
    listening: "Escuchando...",
    thinking: "Pensando...",
    speaking: "Hablando con Kokoro",
    muted: "Micrófono silenciado",
    error: "Error de canal",
  };

  const state = {
    status: null,
    activeSatelliteId: null,
    ringState: "idle",
    audioLevel: 0,
    monitorWs: null,
    browserSatWs: null,
    audioCtx: null,
    micStream: null,
    micProcessor: null,
    playCursorTime: 0,
    playSampleRate: 24000,
    browserMicActive: false,
  };

  const el = (id) => document.getElementById(id);

  // Build 12 arc segments for the Echo Dot translucent light ring
  const ledArcs = [];
  function buildLedRing() {
    const group = el("led-ring-segments");
    group.innerHTML = "";
    const cx = 120;
    const cy = 120;
    const r = 114;
    const gapDeg = 5;
    const step = 360 / LED_COUNT;

    for (let i = 0; i < LED_COUNT; i++) {
      const a0 = ((i * step - 90 + gapDeg / 2) * Math.PI) / 180;
      const a1 = (((i + 1) * step - 90 - gapDeg / 2) * Math.PI) / 180;
      const x0 = cx + r * Math.cos(a0);
      const y0 = cy + r * Math.sin(a0);
      const x1 = cx + r * Math.cos(a1);
      const y1 = cy + r * Math.sin(a1);
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${r} ${r} 0 0 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`);
      path.setAttribute("fill", "none");
      path.setAttribute("stroke", "#143533");
      path.setAttribute("stroke-width", "6.5");
      path.setAttribute("stroke-linecap", "round");
      group.appendChild(path);
      ledArcs.push(path);
    }
  }

  function animateRing(nowMs) {
    const t = nowMs / 1000;
    const mode = state.ringState;
    const rmsBoost = state.audioLevel;

    for (let i = 0; i < LED_COUNT; i++) {
      const phase = (i / LED_COUNT) * Math.PI * 2;
      let r = 20, g = 80, b = 76;

      if (mode === "idle") {
        const p = 0.18 + 0.14 * (0.5 + 0.5 * Math.sin(t * 1.6));
        r = 25 * p; g = 197 * p; b = 187 * p;
      } else if (mode === "wake") {
        const w = 0.5 + 0.5 * Math.sin(phase - t * 12);
        r = 90 * w; g = 255 * w; b = 242 * w;
      } else if (mode === "listening") {
        const w = 0.6 + 0.4 * Math.sin(phase * 2 - t * 6) + rmsBoost * 0.35;
        r = Math.min(255, 57 * w); g = Math.min(255, 232 * w); b = Math.min(255, 220 * w);
      } else if (mode === "thinking") {
        const dist = (((i - t * 9) % LED_COUNT) + LED_COUNT) % LED_COUNT / LED_COUNT;
        const tail = Math.max(0.12, 1 - dist * 1.5);
        r = 55 * tail; g = 168 * tail; b = 255 * tail;
      } else if (mode === "speaking") {
        const amp = 0.45 + 0.55 * Math.abs(Math.sin(t * 7.2 + phase * 1.5));
        r = 65 * amp; g = 225 * amp; b = 212 * amp;
      } else if (mode === "muted") {
        r = 224; g = 58; b = 64;
      } else if (mode === "error") {
        const blink = Math.sin(t * 8) > 0 ? 1 : 0.2;
        r = 240 * blink; g = 160 * blink; b = 45 * blink;
      }
      ledArcs[i].setAttribute("stroke", `rgb(${r | 0}, ${g | 0}, ${b | 0})`);
    }

    const glow = el("puck-glow");
    if (mode === "muted") {
      glow.style.background = "radial-gradient(circle, rgba(224,82,82,0.28) 0%, rgba(224,82,82,0) 70%)";
    } else if (mode === "thinking") {
      glow.style.background = "radial-gradient(circle, rgba(110,168,254,0.28) 0%, rgba(110,168,254,0) 70%)";
    } else if (mode === "listening" || mode === "speaking" || mode === "wake") {
      glow.style.background = "radial-gradient(circle, rgba(57,197,187,0.36) 0%, rgba(57,197,187,0) 70%)";
    } else {
      glow.style.background = "radial-gradient(circle, rgba(57,197,187,0.12) 0%, rgba(57,197,187,0) 70%)";
    }

    requestAnimationFrame(animateRing);
  }

  function currentSat() {
    if (!state.status || !state.status.satellites.length) return null;
    return (
      state.status.satellites.find((s) => s.satellite_id === state.activeSatelliteId) ||
      state.status.satellites[0]
    );
  }

  function renderStatus(snap) {
    state.status = snap;
    const { wakeword, tts, llm, stt } = snap.engines;

    const pillWake = el("pill-wake");
    pillWake.textContent = `Wake: ${wakeword.active} ("${wakeword.keyword}")`;
    pillWake.classList.toggle("ok", wakeword.active !== "disabled");

    const pillTts = el("pill-tts");
    pillTts.textContent = `TTS: ${tts.active} (${tts.voice})`;
    pillTts.classList.toggle("ok", tts.active === "kokoro_onnx" || tts.active === "kokoro_fastapi");

    const pillLlm = el("pill-llm");
    pillLlm.textContent = `IA: ${llm.profile.label}`;
    pillLlm.classList.add("ok");

    // Satellite selector
    const sel = el("satellite-select");
    const prev = state.activeSatelliteId;
    sel.innerHTML = "";
    if (!snap.satellites.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "Sin satélites conectados";
      sel.appendChild(opt);
      state.activeSatelliteId = null;
      el("hw-meta").textContent =
        "Sin Echo Dot conectado aún. Conecta tu Dot Alpine Linux o pulsa 'Conectar micrófono de esta PC' para probar ahora mismo.";
    } else {
      for (const s of snap.satellites) {
        const opt = document.createElement("option");
        opt.value = s.satellite_id;
        opt.textContent = `${s.satellite_id} (${s.hardware} · ${s.os})`;
        sel.appendChild(opt);
      }
      state.activeSatelliteId =
        snap.satellites.some((s) => s.satellite_id === prev) ? prev : snap.satellites[0].satellite_id;
      sel.value = state.activeSatelliteId;
      const sat = currentSat();
      if (sat) {
        state.ringState = sat.state || "idle";
        el("state-title").textContent = STATE_LABELS[state.ringState] || state.ringState;
        el("btn-mute").classList.toggle("active", Boolean(sat.muted));
        el("hw-meta").innerHTML =
          `Hardware: <span class="mono">${sat.hardware}</span> · OS: <span class="mono">${sat.os}</span> · Vol: <span class="mono">${sat.volume}%</span> · Activaciones: <span class="mono">${sat.wake_count}</span>`;
      }
    }

    // LLM profiles form
    const profSel = el("llm-profile-select");
    profSel.innerHTML = "";
    for (const [id, p] of Object.entries(llm.profiles)) {
      const opt = document.createElement("option");
      opt.value = id;
      opt.textContent = p.label;
      profSel.appendChild(opt);
    }
    profSel.value = llm.active_profile;
    fillLlmFields(llm.profile);
    el("llm-system-prompt").value = llm.system_prompt || "";

    // Kokoro voices
    const voiceSel = el("tts-voice");
    voiceSel.innerHTML = "";
    for (const v of tts.voices || []) {
      const opt = document.createElement("option");
      opt.value = v.id;
      opt.textContent = v.label;
      voiceSel.appendChild(opt);
    }
    voiceSel.value = tts.voice;
    el("tts-speed").value = tts.speed;
    el("tts-speed-val").textContent = `${Number(tts.speed).toFixed(2)}x`;

    // Wake word & STT
    el("wake-threshold").value = wakeword.threshold;
    el("wake-threshold-val").textContent = Number(wakeword.threshold).toFixed(2);
    el("stt-lang").value = stt.language || "es";

    // Transcripts
    renderTranscripts(snap.transcripts || []);
  }

  function fillLlmFields(profile) {
    el("llm-base-url").value = profile.base_url || "";
    el("llm-model").value = profile.model || "";
    el("llm-api-key").value = profile.api_key || "";
  }

  function renderTranscripts(list) {
    const log = el("transcript-log");
    if (!list.length) return;
    log.innerHTML = "";
    for (const item of list) {
      appendTranscript(item.role, item.text);
    }
  }

  function appendTranscript(role, text) {
    const log = el("transcript-log");
    const empty = log.querySelector(".empty-msg");
    if (empty) empty.remove();
    const div = document.createElement("div");
    div.className = `msg ${role}`;
    const roleLabel = document.createElement("div");
    roleLabel.className = "msg-role";
    roleLabel.textContent = role === "user" ? "Tú" : "Miku (Kokoro)";
    const body = document.createElement("div");
    body.textContent = text;
    div.appendChild(roleLabel);
    div.appendChild(body);
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
  }

  function setFeedback(id, text, ok = true) {
    const node = el(id);
    node.textContent = text;
    node.className = `inline-feedback ${ok ? "ok" : "err"}`;
  }

  // Live Monitor WebSocket
  function connectMonitor() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/monitor`);
    state.monitorWs = ws;

    ws.onopen = () => {
      el("ws-indicator").classList.add("connected");
    };
    ws.onclose = () => {
      el("ws-indicator").classList.remove("connected");
      setTimeout(connectMonitor, 2000);
    };
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "snapshot" || msg.type === "config_updated") {
        renderStatus(msg.status);
      } else if (msg.type === "satellite_connected" || msg.type === "satellite_disconnected") {
        refreshStatus();
      } else if (msg.type === "satellite_state") {
        if (!state.activeSatelliteId || msg.satellite_id === state.activeSatelliteId) {
          state.ringState = msg.state;
          el("state-title").textContent = STATE_LABELS[msg.state] || msg.state;
          el("state-detail").textContent = msg.detail || "";
          el("btn-mute").classList.toggle("active", msg.state === "muted");
        }
      } else if (msg.type === "audio_level") {
        if (!state.activeSatelliteId || msg.satellite_id === state.activeSatelliteId) {
          state.audioLevel = msg.level || 0;
          el("rms-meter").style.width = `${Math.round(state.audioLevel * 100)}%`;
        }
      } else if (msg.type === "transcript") {
        appendTranscript(msg.role, msg.text);
      }
    };
  }

  async function refreshStatus() {
    const resp = await fetch("/api/status");
    if (resp.ok) {
      renderStatus(await resp.json());
    }
  }

  // Browser Virtual Echo Dot Satellite (16kHz PCM mic uplink + Kokoro PCM downlink)
  function downsampleTo16k(float32, inputRate) {
    if (inputRate === 16000) {
      const out = new Int16Array(float32.length);
      for (let i = 0; i < float32.length; i++) {
        out[i] = Math.max(-32768, Math.min(32767, float32[i] * 32767));
      }
      return out.buffer;
    }
    const ratio = inputRate / 16000;
    const outLen = Math.floor(float32.length / ratio);
    const out = new Int16Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const idx = Math.floor(i * ratio);
      out[i] = Math.max(-32768, Math.min(32767, float32[idx] * 32767));
    }
    return out.buffer;
  }

  function playPcm16Chunk(arrayBuffer) {
    if (!state.audioCtx) return;
    const pcm = new Int16Array(arrayBuffer);
    const floatBuf = new Float32Array(pcm.length);
    for (let i = 0; i < pcm.length; i++) floatBuf[i] = pcm[i] / 32768;

    const audioBuf = state.audioCtx.createBuffer(1, floatBuf.length, state.playSampleRate);
    audioBuf.copyToChannel(floatBuf, 0);
    const src = state.audioCtx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(state.audioCtx.destination);
    const now = state.audioCtx.currentTime;
    const startAt = Math.max(now + 0.02, state.playCursorTime);
    src.start(startAt);
    state.playCursorTime = startAt + audioBuf.duration;
  }

  async function toggleBrowserMic() {
    const btn = el("btn-browser-mic");
    if (state.browserMicActive) {
      stopBrowserMic();
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      state.audioCtx = ctx;
      state.micStream = stream;

      const proto = location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${proto}://${location.host}/ws/satellite/web-console`);
      ws.binaryType = "arraybuffer";
      state.browserSatWs = ws;

      ws.onopen = () => {
        ws.send(JSON.stringify({
          type: "hello",
          satellite_id: "web-console",
          hardware: "browser-console",
          os: "web-audio",
          sample_rate: 16000,
          channels: 1,
          led_count: 12,
          capabilities: ["led_ring", "speaker", "browser_mic"],
        }));
        state.activeSatelliteId = "web-console";

        const source = ctx.createMediaStreamSource(stream);
        const proc = ctx.createScriptProcessor(4096, 1, 1);
        proc.onaudioprocess = (ev) => {
          if (ws.readyState !== WebSocket.OPEN) return;
          if (state.ringState === "speaking") return; // prevent acoustic feedback
          const input = ev.inputBuffer.getChannelData(0);
          ws.send(downsampleTo16k(input, ctx.sampleRate));
        };
        source.connect(proc);
        proc.connect(ctx.destination);
        state.micProcessor = proc;
        state.browserMicActive = true;
        btn.textContent = "Desconectar micrófono de esta PC";
        btn.classList.remove("primary");
        btn.classList.add("danger");
      };

      ws.onmessage = (ev) => {
        if (ev.data instanceof ArrayBuffer) {
          playPcm16Chunk(ev.data);
          return;
        }
        const msg = JSON.parse(ev.data);
        if (msg.type === "tts_start") {
          state.playSampleRate = msg.sample_rate || 24000;
          state.playCursorTime = Math.max(state.playCursorTime, ctx.currentTime);
        } else if (msg.type === "tts_end" && msg.interrupted) {
          state.playCursorTime = ctx.currentTime;
        }
      };

      ws.onclose = () => stopBrowserMic();
    } catch (err) {
      el("state-detail").textContent = `No se pudo abrir el micrófono: ${err.message}`;
    }
  }

  function stopBrowserMic() {
    state.browserMicActive = false;
    if (state.micProcessor) {
      state.micProcessor.disconnect();
      state.micProcessor = null;
    }
    if (state.micStream) {
      state.micStream.getTracks().forEach((t) => t.stop());
      state.micStream = null;
    }
    if (state.browserSatWs) {
      state.browserSatWs.close();
      state.browserSatWs = null;
    }
    if (state.audioCtx) {
      state.audioCtx.close();
      state.audioCtx = null;
    }
    const btn = el("btn-browser-mic");
    btn.textContent = "Conectar micrófono de esta PC";
    btn.classList.remove("danger");
    btn.classList.add("primary");
  }

  // Wire UI Events
  function wireEvents() {
    // Tabs
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
        tab.classList.add("active");
        el(`tab-${tab.dataset.tab}`).classList.add("active");
      });
    });

    el("satellite-select").addEventListener("change", (e) => {
      state.activeSatelliteId = e.target.value;
      refreshStatus();
    });

    el("btn-browser-mic").addEventListener("click", toggleBrowserMic);

    const callSat = async (endpoint, method = "POST", body = null) => {
      const sat = currentSat();
      if (!sat) {
        el("state-detail").textContent = "Conecta un satélite o el micrófono del navegador primero.";
        return;
      }
      await fetch(`/api/satellites/${encodeURIComponent(sat.satellite_id)}/${endpoint}`, {
        method,
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
    };

    el("btn-trigger-wake").addEventListener("click", () => callSat("wake"));
    el("btn-action").addEventListener("click", () => {
      if (state.ringState === "speaking" || state.ringState === "thinking") {
        callSat("interrupt");
      } else {
        callSat("wake");
      }
    });
    el("btn-interrupt").addEventListener("click", () => callSat("interrupt"));
    el("btn-mute").addEventListener("click", () => {
      if (state.browserSatWs && state.browserSatWs.readyState === WebSocket.OPEN) {
        state.browserSatWs.send(JSON.stringify({ type: "button", button: "mute", pressed: true }));
      } else {
        callSat("interrupt");
      }
    });
    el("btn-vol-up").addEventListener("click", () => {
      const sat = currentSat();
      if (sat) callSat("volume", "POST", { level: Math.min(100, (sat.volume || 75) + 10) });
    });
    el("btn-vol-down").addEventListener("click", () => {
      const sat = currentSat();
      if (sat) callSat("volume", "POST", { level: Math.max(0, (sat.volume || 75) - 10) });
    });

    el("btn-clear-history").addEventListener("click", async () => {
      const sat = currentSat();
      if (sat) await callSat("history", "DELETE");
      el("transcript-log").innerHTML = '<div class="empty-msg">Memoria limpiada.</div>';
    });

    el("prompt-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const input = el("prompt-input");
      const text = input.value.trim();
      if (!text) return;
      input.value = "";
      await callSat("prompt", "POST", { text });
    });

    el("llm-profile-select").addEventListener("change", (e) => {
      const prof = state.status?.engines.llm.profiles[e.target.value];
      if (prof) fillLlmFields(prof);
    });

    el("btn-save-llm").addEventListener("click", async () => {
      const id = el("llm-profile-select").value;
      const existing = state.status?.engines.llm.profiles[id];
      const payload = {
        upsert_llm_profile: {
          id,
          label: existing ? existing.label : id,
          base_url: el("llm-base-url").value.trim(),
          model: el("llm-model").value.trim(),
          api_key: el("llm-api-key").value.trim() || "local",
        },
        system_prompt: el("llm-system-prompt").value.trim(),
      };
      const resp = await fetch("/api/config", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (resp.ok) setFeedback("llm-feedback", "Perfil IA guardado y activo.", true);
      else setFeedback("llm-feedback", "Error al guardar perfil.", false);
    });

    el("btn-test-llm").addEventListener("click", async () => {
      setFeedback("llm-feedback", "Probando conexión...", true);
      const resp = await fetch("/api/llm/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          base_url: el("llm-base-url").value.trim(),
          model: el("llm-model").value.trim(),
          api_key: el("llm-api-key").value.trim() || "local",
        }),
      });
      const data = await resp.json();
      if (data.ok) {
        const count = (data.available_models || []).length;
        setFeedback("llm-feedback", `Conectado (${count} modelos detectados).`, true);
      } else {
        setFeedback("llm-feedback", `Sin conexión: ${data.error}`, false);
      }
    });

    el("tts-speed").addEventListener("input", (e) => {
      el("tts-speed-val").textContent = `${Number(e.target.value).toFixed(2)}x`;
    });

    el("btn-save-tts").addEventListener("click", async () => {
      const resp = await fetch("/api/config", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tts_voice: el("tts-voice").value,
          tts_speed: Number(el("tts-speed").value),
        }),
      });
      if (resp.ok) setFeedback("tts-feedback", "Voz Kokoro actualizada.", true);
      else setFeedback("tts-feedback", "No se pudo actualizar la voz.", false);
    });

    el("btn-preview-tts").addEventListener("click", async () => {
      setFeedback("tts-feedback", "Sintetizando con Kokoro...", true);
      const resp = await fetch("/api/tts/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: el("tts-preview-text").value.trim(),
          voice: el("tts-voice").value,
          speed: Number(el("tts-speed").value),
        }),
      });
      if (!resp.ok) {
        setFeedback("tts-feedback", `Error TTS: ${await resp.text()}`, false);
        return;
      }
      const engine = resp.headers.get("X-Miku-TTS-Engine") || "tts";
      const blob = await resp.blob();
      const audio = new Audio(URL.createObjectURL(blob));
      audio.play();
      setFeedback("tts-feedback", `Reproduciendo (${engine}).`, true);
    });

    el("wake-threshold").addEventListener("input", (e) => {
      el("wake-threshold-val").textContent = Number(e.target.value).toFixed(2);
    });

    el("btn-save-wake").addEventListener("click", async () => {
      const resp = await fetch("/api/config", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          wakeword_threshold: Number(el("wake-threshold").value),
          stt_language: el("stt-lang").value,
        }),
      });
      if (resp.ok) setFeedback("wake-feedback", "Umbral e idioma actualizados.", true);
      else setFeedback("wake-feedback", "Error al aplicar cambios.", false);
    });
  }

  buildLedRing();
  wireEvents();
  refreshStatus();
  connectMonitor();
  requestAnimationFrame(animateRing);
})();
