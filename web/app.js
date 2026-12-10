import { icon, resultGroup, renderJourney } from './product.js';

export function microphoneError(error) {
  switch (error.name) {
    case 'NotAllowedError':
    case 'PermissionDeniedError':
      return 'Microphone access was denied. Allow it in your browser settings, then reconnect.';
    case 'NotFoundError':
      return 'No microphone was found.';
    case 'NotReadableError':
      return 'The microphone could not be opened. Check your system settings.';
    default:
      return 'The microphone could not be started.';
  }
}

export function captureOptions({ echoCancellation = true, noiseMode = 'webrtc', autoGainControl = true } = {}) {
  return { channelCount: 1, echoCancellation, noiseSuppression: noiseMode === 'webrtc', autoGainControl };
}

function debugEvent(session, event, fields = {}) {
  if (!session?.id || !session.debugRecording) return;
  fetch(`/debug/${session.id}/event`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ event, fields }),
    keepalive: true,
  }).catch(() => {});
}

function pcm16FromFloat32(input) {
  const output = new Int16Array(input.length);
  for (let index = 0; index < input.length; index += 1) {
    const sample = Math.max(-1, Math.min(1, input[index]));
    output[index] = sample < 0 ? sample * 32768 : sample * 32767;
  }
  return output;
}

async function flushDebugMic(session) {
  if (session.debugMicSending || !session.debugMicQueue?.length) return;
  session.debugMicSending = true;
  try {
    while (session.debugMicQueue.length) {
      const chunk = session.debugMicQueue.shift();
      const params = new URLSearchParams({
        sample_rate: String(chunk.sampleRate),
        sequence: String(chunk.sequence),
        captured_monotonic_ms: String(chunk.capturedMonotonicMs),
        captured_epoch_ms: String(chunk.capturedEpochMs),
      });
      await fetch(`/debug/${session.id}/audio/browser_mic?${params}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: chunk.pcm,
      });
    }
  } catch {
    // Local diagnostic capture must not alter conversation behavior.
  } finally {
    session.debugMicSending = false;
    if (session.debugMicQueue?.length) void flushDebugMic(session);
  }
}

function startDebugMic(session) {
  if (!session.debugRecording || session.debugProcessor || !session.mic?.mediaStreamTrack) return;
  const source = session.context.createMediaStreamSource(new MediaStream([session.mic.mediaStreamTrack]));
  const processor = session.context.createScriptProcessor(4096, 1, 1);
  const silence = session.context.createGain();
  silence.gain.value = 0;
  session.debugMicQueue = [];
  session.debugMicSequence = 0;
  session.debugMicSource = source;
  session.debugMicGain = silence;
  session.debugProcessor = processor;
  processor.onaudioprocess = event => {
    if (!session.debugRecording) return;
    const input = event.inputBuffer.getChannelData(0);
    const pcm = session.mic.isMuted ? new Int16Array(input.length) : pcm16FromFloat32(input);
    const sequence = ++session.debugMicSequence;
    if (session.debugMicQueue.length >= 24) return;
    session.debugMicQueue.push({
      pcm: new Uint8Array(pcm.buffer),
      sampleRate: session.context.sampleRate,
      sequence,
      capturedMonotonicMs: performance.now(),
      capturedEpochMs: Date.now(),
    });
    void flushDebugMic(session);
  };
  source.connect(processor);
  processor.connect(silence);
  silence.connect(session.context.destination);
}

function stopDebugMic(session) {
  if (session.debugProcessor) session.debugProcessor.onaudioprocess = null;
  session.debugProcessor?.disconnect();
  session.debugMicSource?.disconnect();
  session.debugMicGain?.disconnect();
  session.debugProcessor = session.debugMicSource = session.debugMicGain = undefined;
  void flushDebugMic(session);
}

function instrumentPlayback(session, element, trackSid = '') {
  if (!session.debugRecording || !element || element.__voiceAiPlaybackInstrumented) return;
  element.__voiceAiPlaybackInstrumented = true;
  session.remoteAudio ??= [];
  session.remoteAudio.push(element);
  const snapshot = name => debugEvent(session, 'playback_state', {
    transition: name, track_sid: trackSid, paused: element.paused, ended: element.ended,
    current_time: element.currentTime, ready_state: element.readyState, muted: element.muted,
    observed_monotonic_ms: performance.now(), observed_epoch_ms: Date.now(), volume: element.volume, can_playback_audio: session.room?.canPlaybackAudio ?? null,
  });
  for (const name of ['loadstart', 'canplay', 'playing', 'pause', 'ended', 'waiting', 'stalled', 'suspend', 'play', 'volumechange', 'muted', 'unmuted']) {
    element.addEventListener(name, () => snapshot(name));
  }
}


export function currentSearchGeneration(session, travel, fallback) {
  if (travel && Object.hasOwn(travel, 'active_search_generation_id')) {
    session.searchGeneration = travel.active_search_generation_id;
  }
  return Object.hasOwn(session, 'searchGeneration') ? session.searchGeneration : fallback;
}

if (typeof document !== 'undefined') initialize();

function initialize() {
  const ui = Object.fromEntries(
    ['status', 'error', 'capture-controls', 'aec', 'ns', 'agc', 'resample', 'connect', 'disconnect', 'mute', 'play', 'level', 'diagnostics', 'remote', 'transcript', 'transcript-status', 'transcript-final', 'transcript-partial', 'conversation', 'turn-diagnostics', 'committed-turn', 'travel', 'travel-status', 'travel-diagnostics', 'agent', 'agent-state', 'agent-history', 'offer-cards', 'clarification', 'response-diagnostics', 'text-input', 'text-submit', 'debug-recording-consent', 'provider-status', 'journey-summary', 'journey-empty', 'provider-mode', 'settings-open', 'engineering', 'voice-wave', 'voice-action', 'voice-state', 'composer-mic', 'conversation-scroll', 'conversation-empty', 'search-loading']
      .map(id => [id, document.getElementById(id)]),
  );
  const sdk = window.LivekitClient;
  let current;
  let transcriptSession;

  async function pollTranscript(session) {
    if (transcriptSession !== session) return;
    try {
      const response = await fetch(`/transcripts/${session.id}`, { cache: 'no-store' });
      if (transcriptSession !== session || response.status === 404) return;
      if (response.ok) {
        const feed = await response.json();
        if (transcriptSession !== session) return;
        const startupExpired = session.startupDeadline && performance.now() > session.startupDeadline;
        const waiting = feed.status === 'waiting' || feed.status === 'provider_ready';
        const readyStatus = ({
          waiting: 'Connecting ASR. Wait for Listening.',
          provider_ready: 'ASR connected. Waiting for microphone audio…',
          listening: session.mediaReady ? 'Listening' : 'Connecting microphone audio…',
          reconnecting: 'Reconnecting transcription…',
          finished: 'Transcription finished',
        })[feed.status];
        const status = feed.error === 'provider_startup_timeout'
          ? 'ASR connection timed out. Disconnect and reconnect to retry.'
          : ['provider_402', 'http_402'].includes(feed.error) ? 'Sarvam returned 402. Check the account billing, then reconnect.'
          : feed.error ? `Transcription unavailable (${feed.error}).`
          : waiting && startupExpired ? 'Audio startup timed out. Disconnect and reconnect to retry.'
          : readyStatus;
        if (feed.status === 'listening') session.startupDeadline = undefined;
        if (ui['transcript-status'].textContent !== status) ui['transcript-status'].textContent = status;
        const lines = JSON.stringify(feed.finals);
        if (lines !== session.transcriptLines) {
          session.transcriptLines = lines;
          ui['transcript-final'].replaceChildren(...feed.finals.map(event => {
            const item = document.createElement('li');
            item.textContent = event.raw;
            item.dir = 'auto';
            return item;
          }));
        }
        ui['transcript-partial'].textContent = feed.partial?.raw ?? '';
        if (feed.conversation) renderConversation(feed.conversation);
        if (feed.agent) renderAgent(session, feed.agent, feed.travel, status, feed.conversation?.generation_id);
        if (Object.hasOwn(feed, 'travel')) {
          ui.travel.hidden = false;
          const travel = feed.travel;
          const tool = travel?.tool_result;
          const status = travel?.clarification?.question ??
            (tool?.error || travel?.error ? `Travel search error: ${tool?.error ?? travel.error}` :
              travel?.comparison_results && Object.keys(travel.comparison_results).length ? 'Comparison results ready' :
              tool ? (tool.simulated ? 'Simulated results ready' : 'Provider results ready') :
                'Waiting for a committed travel request');
          if (ui['travel-status'].textContent !== status) ui['travel-status'].textContent = status;
          const details = travel ? JSON.stringify(travel, null, 2) : '';
          if (ui['travel-diagnostics'].textContent !== details) ui['travel-diagnostics'].textContent = details;
        }
        if ((feed.status === 'finished' || feed.status === 'error') && !feed.agent) return;
      }
    } catch {
      // The next poll can recover from a temporary local HTTP error.
    }
    if (transcriptSession === session) setTimeout(() => pollTranscript(session), 300);
  }

  function renderConversation(turn) {
    ui.conversation.hidden = false;
    const mode = turn.mode === 'fixed' ? `Fixed ${turn.fixed_ms} ms` : turn.mode;
    const decision = turn.decision;
    const interruption = turn.interruption;
    const rows = [
      `State: ${turn.state}`,
      `Generation: ${turn.generation_id}`,
      `Endpointing: ${mode}`,
      `VAD speech probability: ${turn.probability?.toFixed(3) ?? 'Awaiting audio'}`,
      turn.acoustic_probability != null && `Smart Turn completion probability: ${turn.acoustic_probability.toFixed(3)}`,
      decision && `Decision: ${decision.action} · ${decision.reason.replaceAll('_', ' ')}`,
      decision?.action === 'EOT' && `Endpointing delay: ${decision.delay_ms.toFixed(0)} ms`,
      turn.repairs.length && `Possible repair: ${turn.repairs.map(repair => repair.marker).join(', ')}`,
      interruption && `Interrupted generation ${interruption.generation_id} · ${interruption.confirmation_ms} ms to confirm`,
    ].filter(Boolean);
    ui['turn-diagnostics'].textContent = rows.join('\n');
    const last = turn.committed;
    const text = last ? `Committed turn ${last.turn_id} · ${last.transcript}` : '';
    if (ui['committed-turn'].textContent !== text) ui['committed-turn'].textContent = text;
  }

  function renderAgent(session, agent, travel, transcriptStatus, currentGeneration) {
    ui.agent.hidden = false;
    const working = travel?.pending || agent.state === 'thinking';
    const state = agent.state === 'speaking' ? 'Speaking' : working ? 'Thinking' : transcriptStatus;
    const wasLoading = !ui['search-loading'].hidden;
    const scroll = ui['conversation-scroll'];
    const follow = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 100;
    ui['search-loading'].hidden = !travel?.pending;
    ui['conversation-empty'].hidden = !!agent.history.length || !!travel?.pending;
    if (ui['agent-state'].textContent !== state) ui['agent-state'].textContent = state;
    syncVoice(state);
    const searchGeneration = currentSearchGeneration(session, travel, currentGeneration);
    const history = JSON.stringify([searchGeneration, agent.history]);
    if (session.agentHistory !== history) {
      session.agentHistory = history;
      const last = agent.history.at(-1);
      ui['response-diagnostics'].textContent = last ? JSON.stringify({
        generation_id: last.generation_id, status: last.status, synthesis: last.synthesis,
        latency_ms: last.latency_ms, provider_error: last.error,
      }, null, 2) : '';
      ui['agent-history'].replaceChildren(...agent.history.map(turn => {
        const item = document.createElement('li');
        const request = document.createElement('p');
        const answer = document.createElement('p');
        request.className = 'user-bubble';
        answer.className = 'assistant-bubble';
        if (!turn.agent) answer.classList.add('pending');
        request.textContent = turn.user || 'Speech could not be transcribed';
        request.dir = answer.dir = 'auto';
        const audioError = ['tts_provider_402', 'tts_http_402'].includes(turn.error)
          ? 'Sarvam billing error' : 'audio unavailable';
        const end = turn.status === 'interrupted' ? ' (interrupted)' : '';
        const fallback = turn.synthesis === 'local-espeak-batch' ? ' (local batch voice)' : '';
        answer.textContent = (turn.agent ?? 'Preparing a reply…') + fallback + end;
        answer.prepend(icon('mark'));
        item.append(request, answer);
        if (turn.status === 'error') {
          const indicator = document.createElement('small');
          indicator.className = 'note';
          indicator.textContent = audioError === 'Sarvam billing error' ? 'Voice unavailable · Sarvam billing' : 'Voice unavailable · reply shown above';
          item.append(indicator);
        }
        if (turn.agent && turn.comparison_groups) {
          const active = searchGeneration === turn.generation_id;
          for (const group of turn.comparison_groups) {
            const label = group.mode === 'air' ? 'Flights' : 'Trains';
            const outbound = group.cards.filter(card => card.leg !== 'return');
            const inbound = group.cards.filter(card => card.leg === 'return');
            if (outbound.length) item.append(resultGroup(outbound, group.source, active, label));
            if (inbound.length) item.append(resultGroup(inbound, group.source, active, label + ' return'));
          }
        }
        if (turn.structured_cards?.length && turn.agent) {
          const active = searchGeneration === turn.generation_id;
          const outbound = turn.structured_cards.filter(card => card.leg !== 'return');
          const inbound = turn.structured_cards.filter(card => card.leg === 'return');
          if (outbound.length) item.append(resultGroup(outbound, turn.source_metadata, active, inbound.length ? 'Outbound' : ''));
          if (inbound.length) item.append(resultGroup(inbound, turn.source_metadata, active, 'Return'));
        }
        return item;
      }));
      if (follow) {
        const latest = ui['agent-history'].lastElementChild;
        scroll.scrollTop = latest ? latest.offsetTop - 14 : 0;
      }
    }
    if (!wasLoading && travel?.pending && follow) scroll.scrollTop = scroll.scrollHeight;
    const question = travel?.clarification?.exhausted
      ? 'Type the exact detail, or say or type “start over” to restart.'
      : travel?.clarification?.question ?? '';
    ui.clarification.textContent = question;
    ui.clarification.hidden = !question || agent.history.at(-1)?.kind === 'clarification';
    const journeyKey = JSON.stringify([travel?.validated_slots, travel?.canonical_names, travel?.journey_cities, travel?.dialogue_state?.mode]);
    if (session.journeyKey !== journeyKey) {
      session.journeyKey = journeyKey;
      ui['journey-empty'].hidden = renderJourney(ui['journey-summary'], travel);
    }
    const hasStructured = agent.history.some(turn => turn.structured_cards?.length);
    const offers = hasStructured ? [] : travel?.tool_result?.offers?.slice(0, 3) ?? [];
    const offerKey = JSON.stringify(offers);
    if (session.offerKey !== offerKey) {
      session.offerKey = offerKey;
      ui['offer-cards'].hidden = !offers.length;
      ui['offer-cards'].replaceChildren(...offers.map(offer => {
        const card = document.createElement('li');
        const fare = (offer.fare_paise / 100).toLocaleString('en-IN', {
          style: 'currency', currency: offer.currency,
        });
        const route = document.createElement('span');
        const itinerary = document.createElement('span');
        const price = document.createElement('strong');
        const seats = document.createElement('small');
        route.textContent = `${offer.origin.split(':').at(-1)} → ${offer.destination.split(':').at(-1)}`;
        itinerary.textContent = `${offer.departure.slice(0, 10)} at ${offer.departure.slice(11, 16)} IST · ${offer.travel_class}`;
        price.textContent = fare;
        seats.textContent = `Simulated · ${offer.seats_available} seats`;
        card.append(route, itinerary, price, seats);
        return card;
      }));
    }
  }

  function error(message) {
    ui.error.textContent = message;
    ui.error.hidden = !message;
  }

  function status(message) {
    ui.status.textContent = message;
    ui.status.dataset.connected = String(message === 'Connected');
    syncVoice();
  }

  function syncVoice(state = ui['agent-state'].textContent) {
    const ready = current?.mediaReady;
    const muted = ready && current.mic?.isMuted;
    const label = ready ? muted ? 'Microphone muted' : (state || 'Connecting audio…')
      : current || ui.connect.disabled ? 'Connecting…' : 'Microphone off';
    if (ui['voice-state'].textContent !== label) ui['voice-state'].textContent = label;
    ui['voice-wave'].dataset.active = String(!!ready && !muted);
    ui.connect.hidden = !!ready;
    ui.disconnect.hidden = ui.disconnect.disabled;
    ui.mute.hidden = !ready;
    for (const button of [ui['voice-action'], ui['composer-mic']]) {
      const action = ready ? muted ? 'Unmute microphone' : 'Mute microphone' : 'Connect microphone';
      button.setAttribute('aria-label', action);
      button.title = action;
      button.disabled = ready ? ui.mute.disabled : ui.connect.disabled;
      button.querySelector('use').setAttribute('href', '/travel-icons.svg#' + (muted ? 'mic-off' : 'mic'));
    }
  }

  function report(session, event, fields = {}) {
    if (!session.id) return;
    fetch(`/metrics/${session.id}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ event, ...fields }),
      keepalive: true,
    }).catch(() => {});
  }

  function release(session) {
    clearInterval(session.timer);
    if (session.animation) cancelAnimationFrame(session.animation);
    stopDebugMic(session);
    session.mic?.stop();
    session.context?.close().catch(() => {});
    if (current === session) {
      current = undefined;
      if (transcriptSession === session) transcriptSession = undefined;
      ui.remote.replaceChildren();
      ui.level.value = 0;
      ui['voice-wave'].style.setProperty('--level', '0');
      ui.connect.disabled = false;
      ui['capture-controls'].disabled = false;
      ui.disconnect.disabled = true;
      ui.mute.disabled = true;
      ui.mute.textContent = 'Mute';
      ui.play.hidden = true;
      status('Disconnected');
    }
  }

  async function collectStats(session) {
    if (session.sampling) return;
    session.sampling = true;
    try {
      const stats = await session.mic.getRTCStatsReport();
      if (!stats || current !== session) return;
      const outbound = [...stats.values()].find(row => row.type === 'outbound-rtp' && row.kind === 'audio');
      if (!outbound) return;
      const codec = stats.get(outbound.codecId);
      const receiver = stats.get(outbound.remoteId);
      const pair = stats.get(stats.get(outbound.transportId)?.selectedCandidatePairId);
      const network = {
        codec: codec?.mimeType,
        codec_clock_rate: codec?.clockRate,
        codec_channels: codec?.channels,
        packets_sent: outbound.packetsSent,
        packets_lost: receiver?.packetsLost,
        jitter_seconds: receiver?.jitter,
        rtt_seconds: receiver?.roundTripTime ?? pair?.currentRoundTripTime,
      };
      ui.diagnostics.textContent = JSON.stringify({ capture: session.capture, webrtc: network }, null, 2);
      report(session, 'webrtc', network);
    } catch {
      // Stats may disappear while the SDK replaces a sender during recovery.
    } finally {
      session.sampling = false;
    }
  }

  function meter(session) {
    const analyser = session.context.createAnalyser();
    const media = new MediaStream([session.mic.mediaStreamTrack]);
    session.context.createMediaStreamSource(media).connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    function draw() {
      analyser.getFloatTimeDomainData(samples);
      ui.level.value = session.mic.isMuted ? 0
        : Math.sqrt(samples.reduce((sum, sample) => sum + sample * sample, 0) / samples.length);
      ui['voice-wave'].style.setProperty('--level', Math.min(1, ui.level.value * 8).toFixed(2));
      session.animation = requestAnimationFrame(draw);
    }
    draw();
  }

  async function connect() {
    if (!sdk || !navigator.mediaDevices?.getUserMedia) {
      error('The LiveKit SDK or microphone capture is unavailable. Open the app using its loopback URL.');
      return;
    }
    error('');
    ui.connect.disabled = true;
    ui['capture-controls'].disabled = true;
    const noiseMode = ui.ns.value;
    const capture = captureOptions({
      echoCancellation: ui.aec.checked,
      noiseMode,
      autoGainControl: ui.agc.checked,
    });
    status('Waiting for microphone permission…');
    const requested = {
      noise_mode: noiseMode,
      echo_cancellation: capture.echoCancellation,
      auto_gain_control: capture.autoGainControl,
      resample: ui.resample.checked,
      debug_recording: Boolean(ui['debug-recording-consent']?.checked),
    };
    transcriptSession = undefined;
    ui.transcript.hidden = true;
    ui.conversation.hidden = true;
    ui.travel.hidden = true;
    ui.agent.hidden = true;
    ui['agent-history'].replaceChildren();
    ui['journey-summary'].hidden = true;
    ui['journey-empty'].hidden = false;
    ui['conversation-empty'].hidden = false;
    ui['search-loading'].hidden = true;
    ui['agent-state'].textContent = '';
    ui['journey-summary'].textContent = '';
    ui['response-diagnostics'].textContent = '';
    ui['offer-cards'].replaceChildren();
    ui.clarification.hidden = true;
    ui.clarification.textContent = '';
    ui['travel-status'].textContent = '';
    ui['travel-diagnostics'].textContent = '';
    ui['turn-diagnostics'].textContent = '';
    ui['committed-turn'].textContent = '';
    ui['transcript-final'].replaceChildren();
    ui['transcript-partial'].textContent = '';
    const { Room, RoomEvent, Track, createLocalAudioTrack } = sdk;
    const room = new Room();
    const session = { room };
    current = session;
    try {
      session.context = new AudioContext();
      session.context.resume().catch(() => {});
      room.startAudio().catch(() => {});
      try {
        session.mic = await createLocalAudioTrack(capture);
      } catch (cause) {
        throw new Error(microphoneError(cause));
      }
      if (noiseMode === 'rnnoise' && session.mic.mediaStreamTrack.getSettings().noiseSuppression !== false) {
        throw new Error('RNNoise requires the browser to report noise suppression off.');
      }
      status('Microphone ready. Connecting audio…');
      const response = await fetch(`/token?${new URLSearchParams(requested)}`, { method: 'POST' });
      if (!response.ok) throw new Error(await response.text());
      const { url, token, session: id, audio, transcription, debug_recording: recording, travel_mode: travelMode } = await response.json();
      if (!audio || Object.entries(requested).some(([name, value]) => name !== 'debug_recording' && audio[name] !== value)) {
        throw new Error('Server did not confirm the selected microphone processing settings.');
      }
      session.id = id;
      ui['provider-mode'].hidden = false;
      ui['provider-mode'].textContent = travelMode === 'live' ? 'Live schedules' : 'Demo data';
      ui['provider-mode'].dataset.mode = travelMode;
      ui['provider-status'].hidden = false;
      ui['provider-status'].textContent = travelMode === 'live'
        ? 'Published schedules · fares and seats may be unverified'
        : 'Simulated schedules, fares and seats';
      session.debugRecording = recording;
      if (requested.debug_recording && !recording) error('Local recording is disabled on the server.');
      if (transcription) {
        transcriptSession = session;
        ui.transcript.hidden = false;
        pollTranscript(session);
      }
      room.on(RoomEvent.TrackSubscribed, track => {
        if (track.kind === Track.Kind.Audio) {
          const element = track.attach();
          instrumentPlayback(session, element, track.sid);
          ui.remote.append(element);
        }
      });
      room.on(RoomEvent.TrackUnsubscribed, track => track.detach().forEach(element => element.remove()));
      room.on(RoomEvent.AudioPlaybackStatusChanged, () => { ui.play.hidden = room.canPlaybackAudio; });
      room.on(RoomEvent.Reconnecting, () => {
        session.mediaReady = false;
        session.startupDeadline = undefined;
        if (transcriptSession === session) ui['transcript-status'].textContent = 'Reconnecting audio…';
        status('Reconnecting…');
        report(session, 'reconnecting');
      });
      room.on(RoomEvent.Reconnected, () => {
        session.mediaReady = true;
        status('Connected');
        report(session, 'reconnected');
      });
      room.on(RoomEvent.Disconnected, () => {
        report(session, 'disconnected');
        release(session);
      });
      const started = performance.now();
      await room.connect(url, token);
      report(session, 'connected', { elapsed_ms: performance.now() - started });
      await room.localParticipant.publishTrack(session.mic, {
        source: Track.Source.Microphone,
        forceStereo: false,
      });
      if (current !== session) return;
      session.mediaReady = true;
      session.startupDeadline = performance.now() + 12000;
      const settings = session.mic.mediaStreamTrack.getSettings();
      session.capture = {
        noise_mode: audio.noise_mode,
        backend_output_sample_rate: audio.resample ? 16000 : 48000,
        echo_cancellation_requested: capture.echoCancellation,
        sample_rate: settings.sampleRate,
        channels: settings.channelCount,
        echo_cancellation: settings.echoCancellation ?? null,
        noise_suppression_requested: capture.noiseSuppression,
        noise_suppression: settings.noiseSuppression ?? null,
        auto_gain_control_requested: capture.autoGainControl,
        auto_gain_control: settings.autoGainControl ?? null,
      };
      report(session, 'capture', session.capture);
      debugEvent(session, 'microphone_settings', session.capture);
      startDebugMic(session);
      ui.diagnostics.textContent = JSON.stringify({ capture: session.capture }, null, 2);
      meter(session);
      session.timer = setInterval(() => collectStats(session), 5000);
      collectStats(session);
      ui.disconnect.disabled = false;
      ui.mute.disabled = false;
      ui.play.hidden = room.canPlaybackAudio;
      status('Connected');
    } catch (cause) {
      if (current === session) error(cause instanceof Error ? cause.message : 'Connection failed.');
      try {
        await room.disconnect();
      } finally {
        release(session);
      }
    }
  }

  async function submitTyped() {
    const session = current;
    if (!session?.id || !session.mediaReady) {
      error('Connect before sending a typed turn.');
      return;
    }
    const text = ui['text-input'].value.trim();
    if (!text) return;
    ui['text-submit'].disabled = true;
    try {
      const response = await fetch(`/text/${session.id}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
      });
      if (!response.ok) throw new Error(await response.text());
      if (current === session) ui['text-input'].value = '';
    } catch (cause) {
      error(cause instanceof Error ? cause.message : 'Typed turn failed.');
    } finally {
      ui['text-submit'].disabled = false;
    }
  }

  ui.connect.addEventListener('click', connect);
  for (const button of [ui['voice-action'], ui['composer-mic']]) {
    button.addEventListener('click', () => (current?.mediaReady ? ui.mute : ui.connect).click());
  }
  ui['settings-open'].addEventListener('click', () => {
    const details = ui.engineering;
    details.open = !details.open;
    if (details.open) {
      details.querySelector('summary').focus({ preventScroll: true });
      details.scrollIntoView({ block: 'start' });
    }
  });
  ui.engineering.addEventListener('toggle', () => {
    ui['settings-open'].setAttribute('aria-expanded', String(ui.engineering.open));
  });
  ui['text-submit'].addEventListener('click', submitTyped);
  ui['text-input'].addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing) submitTyped();
  });
  ui.disconnect.addEventListener('click', async () => {
    const session = current;
    ui.disconnect.disabled = true;
    ui.mute.disabled = true;
    try {
      await session.room.disconnect();
    } finally {
      release(session);
    }
  });
  ui.mute.addEventListener('click', async () => {
    const session = current;
    ui.mute.disabled = true;
    try {
      if (session.mic.isMuted) await session.mic.unmute();
      else await session.mic.mute();
      if (current === session) ui.mute.textContent = session.mic.isMuted ? 'Unmute' : 'Mute';
    } catch {
      if (current === session) error('Could not change the microphone mute state.');
    } finally {
      if (current === session) {
        ui.mute.disabled = false;
        syncVoice();
      }
    }
  });
  ui.play.addEventListener('click', async () => {
    try {
      await current.room.startAudio();
      ui.play.hidden = true;
    } catch {
      error('Remote audio playback is blocked by the browser.');
    }
  });
}
