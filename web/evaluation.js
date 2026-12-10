const root = document.querySelector('#report');
const status = document.querySelector('#loading');
const data = async name => {
  const response = await fetch('/evaluation-data/' + name + '.json');
  if (!response.ok) throw new Error(name);
  return response.json();
};
const pct = value => value == null ? '—' : (value * 100).toFixed(1) + '%';
const ms = value => value == null ? '—' : Math.round(value).toLocaleString() + ' ms';
const ratio = (n, d) => n == null || d == null ? '—' : `${n}/${d}`;
const label = value => value.replaceAll('_', ' ').replaceAll('-', ' ');
const node = (tag, content) => {
  const element = document.createElement(tag);
  if (content != null) element.textContent = content;
  return element;
};
function section(id, title, description) {
  const box = node('section');
  box.id = id;
  box.className = 'panel';
  box.append(node('h2', title), node('p', description));
  root.append(box);
  return box;
}
function table(box, caption, columns, rows) {
  if (!rows.length) return;
  const scroll = node('div');
  scroll.className = 'table-scroll';
  const grid = node('table');
  grid.append(node('caption', caption));
  const heading = grid.createTHead().insertRow();
  columns.forEach(column => {
    const cell = node('th', column);
    cell.scope = 'col';
    heading.append(cell);
  });
  const contents = grid.createTBody();
  rows.forEach(row => {
    const tr = contents.insertRow();
    row.forEach((value, i) => {
      const cell = node(i === 0 ? 'th' : 'td', value ?? '—');
      if (i === 0) cell.scope = 'row';
      tr.append(cell);
    });
  });
  scroll.append(grid);
  box.append(scroll);
}
const score = row => [pct(row?.scores.normalized.words.error_rate), pct(row?.scores.normalized.chars.error_rate)];
const latency = row => [ms(row?.p50), ms(row?.p95)];

async function render() {
  const [original, clean, assembly, noise, numbers, turns, travel, ground, old, clouds, local, tts, finalText, delivery] =
    await Promise.all(['phase3-perception-clean', 'phase32/clean', 'phase32/assemblyai', 'phase32/noise',
      'phase32/numeric-review', 'phase4-turns', 'phase5-travel', 'phase6-grounding', 'phase6-cloud-summary',
      'phase7-cloud-summary', 'phase7-local', 'phase7-tts', 'phase8-text', 'phase8-delivery'].map(data));
  const [final, rescue, capabilities, normalized, voice, future] = await Promise.all([
    data('phase8-cloud').catch(() => null),
    data('phase81-summary').catch(() => null),
    data('real-travel-capabilities').catch(() => null),
    data('real-travel-normalized').catch(() => null),
    data('real-travel-voice').catch(() => null),
    data('real-travel-future-check').catch(() => null),
  ]);
  const o = section('overview', 'Overview',
    'Browser audio processing → WebRTC and LiveKit → SoXR → Silero and Sarvam → turn manager → travel tools → grounded text → Bulbul TTS → LiveKit playback.');
  table(o, 'Case inventory', ['Suite', 'Cases', 'Conditions'], delivery.suites);
  o.append(node('p', `Regression suite · ${delivery.tests.python} Python and ${delivery.tests.javascript} JavaScript tests passed.`));
  o.append(node('p', 'Selected defaults · Browser AEC, noise suppression and AGC, 16 kHz SoXR, Saaras v4 with automatic language and codemix, fixed 600 ms, RapidFuzz with context, deterministic grounding, optional hosted planner, Bulbul v4 and eSpeak fallback.'));
  const a = section('asr', 'Speech recognition', 'Normalized WER and CER. Corpus, language and recording setup differ across cohorts.');
  const orig = original.summary.clean;
  const names = ['human/en', 'human/hi', 'human/hinglish', 'synthetic/en', 'synthetic/hi', 'synthetic/hinglish', 'synthetic/all'];
  table(a, 'Sarvam clean cohorts', ['Cohort', 'Clips', 'WER', 'CER'], [
    ['Original eSpeak', orig.cases, pct(orig.wer), pct(orig.cer)],
    ...names.map(name => {
      const row = clean.summaries[name + '/None'];
      return [name, row.cases, ...score(row)];
    }),
  ]);
  table(a, 'Sarvam and AssemblyAI on matched PCM', ['Cohort', 'Clips', 'Sarvam WER', 'Sarvam CER', 'AssemblyAI WER', 'AssemblyAI CER'],
    ['human/en', 'human/hi', 'human/hinglish', 'synthetic/all'].map(key => [
      key, assembly.matched_sarvam[key].cases, ...score(assembly.matched_sarvam[key]), ...score(assembly.summaries[key + '/None']),
    ]));
  table(a, 'Same clips under fan noise', ['Cohort', 'SNR', 'Clips', 'WER', 'CER'],
    ['human/all', 'synthetic/all'].flatMap(cohort => ['None', '10', '5'].map(snr => {
      const row = noise.summaries[cohort + '/' + snr];
      return [cohort, snr === 'None' ? 'Clean' : snr + ' dB', row.cases, ...score(row)];
    })));
  const num = numbers.summary['clean/None'];
  const entity = clean.summaries['synthetic/all/None'];
  table(a, 'Labeled travel facts', ['Measure', 'Matches'], [
    ['Critical names', ratio(entity.entity_tp, entity.entity_tp + entity.entity_fn)],
    ['Numeric values by parser', ratio(num.parser_matches, num.expected)],
    ['Numeric values by manual review', ratio(num.manual_matches, num.expected)],
  ]);
  const t = section('turns', 'Turn-taking', 'Selected policy is fixed 600 ms. Replay uses labeled pauses and does not include natural provider finalization timing.');
  table(t, 'Endpoint policy replay', ['Cohort', 'Policy', 'Cases', 'False cutoffs', 'EOT F1', 'Delay P50'],
    [['Synthetic events', turns.synthetic_event_traces], ['Human Hindi', turns.human_replay]].flatMap(([cohort, entries]) =>
      Object.entries(entries).map(([policy, {summary: row}]) =>
        [cohort, label(policy), row.cases, ratio(row.hold_false_cutoffs, row.holds), pct(row.eot_f1), ms(row.endpoint_ms?.p50)])));
  table(t, 'Digital interruption controls', ['Cases', 'False interruption rate', 'Miss rate', 'Confirmation P50'],
    [[turns.barge_in.cases.length, pct(turns.barge_in.false_interruption_rate), pct(turns.barge_in.missed_interruption_rate), ms(turns.barge_in.confirmation_ms?.p50)]]);
  const tr = section('travel-eval', 'Travel intelligence', 'Phase 5 metrics are post-fix replay. The frozen Phase 8 text cases are scored separately.');
  table(tr, 'Entity resolution · 60 cases', ['Strategy', 'Top 1', 'Recall@5', 'Coverage', 'Abstained'],
    Object.entries(travel.entity).map(([key, row]) => [key, pct(row.top1), pct(row.recall_at_5), pct(row.coverage), pct(row.abstention_rate)]));
  table(tr, 'Phase 5 first-party text replay', ['Measure', 'Score'], [
    ['Intent accuracy', pct(travel.intent_slots.accuracy)], ['Slot F1', pct(travel.intent_slots.slots.f1)],
    ['Numeric and date exact match', pct(travel.numeric_dates.exact)], ['Dialogue correction', pct(travel.dialogue.correction)],
    ['Clarification', pct(travel.dialogue.clarification)], ['Tool failure handling', pct(travel.tools.failure_handling)],
  ]);
  table(tr, 'Phase 8 first-pass text holdout', ['Category', 'Passed', 'Cases'],
    Object.entries(finalText.groups).map(([key, row]) => [key, row.passed, row.cases]));
  if (rescue) {
    table(tr, 'Phase 8.1 post-fix text replay · same prompts', ['Category', 'Historical first pass', 'Post-fix replay'],
      Object.entries(rescue.text_replay).map(([group, row]) => [
        group, ratio(rescue.historical_text[group].passed, row.cases), ratio(row.passed, row.cases),
      ]));
  }
  if (capabilities) {
    table(tr, 'Authenticated provider checks', ['Capability', 'Observed response', 'Records when reported'],
      Object.entries(capabilities).map(([test, row]) =>
        [label(test), row.http ? `HTTP ${row.http}${row.code ? ' · ' + row.code : ''}`
          : label(row.status ?? row.failure ?? 'unavailable'), row.count]));
  }
  if (normalized) {
    table(tr, 'Live adapter normalization · separate smoke run', ['Mode', 'Result', 'Cards', 'Source'],
      [...Object.entries(normalized), ...(future?.future_schedule ? [['future_schedule_recheck', future.future_schedule]] : [])].map(([name, row]) =>
        [label(name), row.error ? label(row.error) : 'Returned', row.cards, label(row.source.provider)]));
  }
  if (voice) tr.append(node('p', `Generated-speech RailRadar voice smoke · ${voice.passed ? 'passed' : 'failed'}.`));
  const g = section('grounding', 'Response grounding', 'Deterministic rendering handles validated searches, clarifications, PNR and tool failures. The hosted planner is optional and limited to eligible general questions.');
  table(g, 'Frozen grounding cases', ['Group', 'Passed', 'Cases'],
    Object.entries(ground.summary).map(([key, row]) => [label(key), row.passed, row.cases]));
  g.append(node('p', `${ground.numeric_speech_preserved} numeric speech checks preserved · ${ground.unsupported_claims} unsupported claims in the frozen suite.`));
  const l = section('latency', 'Latency', 'Browser decoding and server timings are measured in separate clock domains. Results here come from separate experiments.');
  table(l, 'Synthetic Chrome and LiveKit Cloud', ['Run', 'Successful turns', 'Browser P50', 'Browser P95', 'TTS first PCM P50', 'Final to commit P50'], [
    ['Phase 6 archived', old.fixture_speech_end_to_browser_pcm_detection_ms.n, ...latency(old.fixture_speech_end_to_browser_pcm_detection_ms),
      ms(old.tts_first_audio_ms.p50), ms(old.last_asr_final_to_turn_decision_ms.p50)],
    ...Object.entries(clouds.arms).map(([name, run]) => {
      const row = run.latency_ms;
      return ['Phase 7 ' + label(name), row.fixture_end_to_decoded?.n, ...latency(row.fixture_end_to_decoded),
        ms(row.tts_request_to_pcm?.p50), row.asr_final_to_commit ? row.asr_final_to_commit.p50.toFixed(2) + ' ms' : '—'];
    }),
    ...(final?.attempted ? [['Phase 8 holdout (successful cases)', final.successful_turns, ...latency(final.success_latency_ms),
      ms(final.tts_first_pcm_ms?.p50), '—']] : []),
  ]);
  table(l, 'Direct TTS sockets · three prompts per mode', ['Mode', 'First PCM P50', 'First PCM P95'],
    Object.entries(tts.first_audio_ms).map(([name, row]) => [name, ...latency(row)]));
  table(l, 'Mock search with simulated API delay', ['Injected delay', 'Cases', 'Off P50', 'On P50', 'Drafts reused'],
    Object.entries(local.tools).map(([delay, row]) => [delay + ' ms', row.cases, ms(row.baseline_ms.p50), ms(row.optimized_ms.p50), ratio(row.outcomes.hit, row.issued)]));
  const r = section('reliability', 'Reliability', 'Cloud tests use headless Chrome and synthetic microphone input. Physical microphone behavior and audible echo rejection require manual testing.');
  table(r, 'Cloud scenario outcomes', ['Run', 'Passed', 'Failed scenarios'], [
    ...Object.entries(clouds.arms).map(([name, row]) => [label(name), ratio(row.passed, Object.keys(row.scenarios).length),
      Object.entries(row.scenarios).filter(([, pass]) => !pass).map(([k]) => label(k)).join(', ') || 'None']),
    ...(final?.attempted ? [['Phase 8 holdout', ratio(final.passed, final.attempted),
      Object.entries(final.cases).filter(([, row]) => !row.passed).map(([k]) => label(k)).join(', ') || 'None']] : []),
  ]);
  table(r, 'Final demo recheck · previously inspected prompts', ['Scenario', 'Task result', 'Decoded turns', 'Cancellation'],
    Object.entries(delivery.demo_recheck ?? {}).map(([name, row]) =>
      [label(name), row.passed ? 'Passed' : 'Failed', row.decoded_recordings, row.interrupted ? 'Observed' : '—']));
  table(r, 'Phase 7 forensic classification', ['Run', 'Scenario', 'Classification'], delivery.failure_classification);
  table(r, 'Phase 7 server cancellation', ['Run', 'Confirmation P50', 'Queue clearance P50'],
    Object.entries(clouds.arms).filter(([, row]) => row.latency_ms.server_queue_clear).map(([name, row]) =>
      [label(name), ms(row.latency_ms.barge_confirmation?.p50), row.latency_ms.server_queue_clear.p50.toFixed(3) + ' ms']));
  table(r, 'Final Cloud labeled checks', ['Measure', 'Correct'], Object.entries(final?.labeled_checks ?? {}).map(([name, counts]) => [label(name), ratio(...counts)]));
  if (rescue) {
    table(r, 'Phase 8.1 · first incorrect stage in historical scenarios', ['Stage', 'Scenarios'],
      Object.entries(rescue.first_failure_counts));
    table(r, 'Phase 8.1 · local reference and committed transcript replay', ['Transcript input', 'Before fixes', 'After fixes'],
      Object.entries(rescue.before).map(([input, row]) => [
        input === 'oracle' ? 'Correct reference' : 'Historical committed ASR',
        ratio(row.passed, row.evaluated), ratio(rescue.after[input].passed, rescue.after[input].evaluated),
      ]));
    table(r, 'Phase 8.1 · Cloud replay and new synthetic scenarios',
      ['Run', 'Task success', 'Correct clarifications', 'Incorrect dispatches', 'Successful browser P50'],
      Object.entries(rescue.cloud).map(([run, row]) => [
        ({ replay: 'Post-fix replay of failed cases', unseen: 'New frozen scenarios', demo: 'Post-fix live demo replay' })[run],
        row.attempted ? ratio(row.passed, row.attempted) : 'Unavailable',
        ratio(...(row.labeled_checks?.clarification ?? [])), row.incorrect_dispatches, ms(row.success_latency_ms?.p50),
      ]));
  }
  if (final?.grounding_screen) {
    r.append(node('p', `Visible grounding screen · ${ratio(final.grounding_screen.passed, final.grounding_screen.checked)}.`));
  }
  r.append(node('p', `Provider probe · ASR ${final?.providers?.asr ?? 'unavailable'} · TTS ${final?.providers?.tts ?? 'unavailable'}.`));
  r.append(node('p', 'Experimental defaults stay off. Shorter provider VAD cut off a replay turn, mock search speculation offered negligible benefit, and quicker TTS preconnection did not produce a consistent browser gain.'));
  status.hidden = true;
}
render().catch(() => {
  status.textContent = 'Evaluation results could not be loaded. Confirm the server is running from the project checkout.';
  status.className = 'error';
});
