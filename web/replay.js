const scenario = document.querySelector('#case');
const start = document.querySelector('#start');
const reset = document.querySelector('#reset');
const status = document.querySelector('#replay-status');
const history = document.querySelector('#agent-history');
const events = document.querySelector('#replay-events');
let archive;
let next = 0;
const names = {
  'english-flight': 'English flight search',
  'hinglish-flight': 'Hinglish flight search',
  'missing-origin': 'Clarify a missing origin',
  correction: 'Change the passenger count',
  'barge-in': 'Interrupt an ongoing response',
  'general-llm': 'General baggage question',
};
function restart() {
  next = 0;
  history.replaceChildren();
  events.textContent = '';
  start.disabled = !archive[scenario.value].responses.length;
  status.textContent = 'Recorded trace ready. Use Next turn to reveal the exchange.';
}
scenario.addEventListener('change', restart);
reset.addEventListener('click', restart);
start.addEventListener('click', () => {
  const saved = archive[scenario.value];
  const turn = saved.responses[next];
  const item = document.createElement('li');
  const request = document.createElement('p');
  const reply = document.createElement('p');
  request.dir = reply.dir = 'auto';
  request.textContent = turn.transcript;
  const visible = saved.visible_conversation[next] ?? '';
  reply.textContent = visible.startsWith(turn.transcript) ? visible.slice(turn.transcript.length) : visible;
  item.append(request, reply);
  history.append(item);
  const names = new Set(['turn_committed', 'voice_text_ready', 'voice_first_frame_accepted', 'turn_playback_cancelled', 'voice_response_retired']);
  const lines = saved.events.filter(e => names.has(e.event) && (e.turn_id === turn.turn || e.generation_id === turn.turn));
  events.textContent += JSON.stringify(lines, null, 2) + '\n';
  next += 1;
  start.disabled = next === saved.responses.length;
  status.textContent = `Archive · turn ${next} of ${saved.responses.length}`;
});

fetch('/evaluation-data/phase6-cloud.json').then(response => {
  if (!response.ok) throw new Error('Archived trace unavailable');
  return response.json();
}).then(result => {
  archive = result;
  for (const [name, title] of Object.entries(names)) {
    if (!archive[name]?.pass_checks) continue;
    const option = document.createElement('option');
    option.value = name;
    option.textContent = title;
    scenario.append(option);
  }
  if (!scenario.options.length) throw new Error('No verified traces');
  scenario.disabled = reset.disabled = false;
  restart();
}).catch(() => { status.textContent = 'No verified replay traces could be loaded.'; });
