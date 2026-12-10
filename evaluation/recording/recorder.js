const situations = [
  ['Hindi', 'Ask for two seats from Hazrat Nizamuddin on a specific date.'],
  ['Hinglish', 'Ask the fare to KSR Bengaluru, then revise your budget.'],
  ['English', 'Ask which terminal at Indira Gandhi International Airport serves a flight.'],
  ['Hindi', 'Ask for the arrival time at Ahmedabad Junction, then correct the time.'],
  ['Hinglish', 'Ask for a train from CSMT with a natural pause and a filler.'],
  ['English', 'Ask whether Shivaji Nagar and the Shivaji terminus are different stops.'],
  ['Hindi', 'Ask for a platform and a ticket price at Lokmanya Tilak Terminus.'],
  ['Hinglish', 'Ask for a morning flight from Delhi to Bengaluru under a specific price.'],
  ['English', 'Book one child and two adults, then change the child count.'],
  ['Hindi', 'Ask for a bus to the airport and give a precise time.'],
  ['Hinglish', 'Ask about a waitlist using an invented PNR and correct one digit.'],
  ['English', 'Ask which connecting train leaves earlier, with two times.'],
  ['Hindi', 'Ask if a train stops at Nizamabad before your destination.'],
  ['Hinglish', 'Ask for the sleeper fare and mention an exact price in rupees.'],
  ['English', 'Ask for a late flight to Kempegowda International Airport.'],
  ['Hindi', 'Ask for a refund amount and say the purchase date.'],
  ['Hinglish', 'Ask if a metro stop at Tilak Nagar is near the railway terminal.'],
  ['English', 'Ask whether a round trip for three people fits a specific budget.'],
  ['Hindi', 'Give your travel date, hesitate, and change it by one day.'],
  ['Hinglish', 'Ask for a trip from Ahmedabad Junction to Hazrat Nizamuddin.'],
  ['English', 'Ask about a short layover and name both airports.'],
  ['Hindi', 'Ask how many seats are left, then say your party size.'],
  ['Hinglish', 'Ask for the fare split between adults and children.'],
  ['English', 'Ask for the quickest way to a station without mentioning a station code.'],
];

const ui = Object.fromEntries(['prompt', 'scenario', 'consent', 'record', 'stop', 'status',
  'playback', 'reference', 'save-audio', 'save-reference', 'discard'].map(id => [id, document.getElementById(id)]));
let stream, recorder, recording, recordingUrl, take, timer, pending = false, withdrawn = false;
situations.forEach(([language], index) => {
  const option = document.createElement('option');
  option.value = index;
  option.textContent = `${index + 1}. ${language} (${Math.floor(index / 3) % 3 === 2 ? 'held-out' : 'development'})`;
  ui.prompt.append(option);
});

function update() {
  const active = recorder?.state === 'recording';
  ui.record.disabled = !ui.consent.checked || pending || active || Boolean(recording);
  ui.stop.disabled = !active;
  const saveDisabled = !ui.consent.checked || !recording || !ui.reference.value.trim();
  ui['save-audio'].disabled = saveDisabled;
  ui['save-reference'].disabled = saveDisabled;
  ui.discard.disabled = !recording;
  ui.prompt.disabled = pending || active || Boolean(recording);
  ui.scenario.textContent = situations[Number(ui.prompt.value)][1];
}

function release() {
  stream?.getTracks().forEach(track => track.stop());
  stream = undefined;
}

function discard() {
  if (recordingUrl) URL.revokeObjectURL(recordingUrl);
  recordingUrl = recording = take = undefined;
  ui.playback.removeAttribute('src');
  ui.playback.hidden = true;
  ui.reference.value = '';
  update();
}

function download(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

ui.record.addEventListener('click', async () => {
  pending = true;
  withdrawn = false;
  update();
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 }, video: false });
    if (withdrawn || !ui.consent.checked) {
      release();
      return;
    }
    const index = Number(ui.prompt.value);
    take = { id: crypto.randomUUID(), prompt_id: index + 1, language: situations[index][0],
      split: Math.floor(index / 3) % 3 === 2 ? 'held-out' : 'development', provenance: 'consented_natural_speech' };
    recorder = new MediaRecorder(stream);
    const parts = [];
    recorder.addEventListener('dataavailable', event => { if (event.data.size) parts.push(event.data); });
    recorder.addEventListener('stop', () => {
      clearTimeout(timer);
      release();
      if (!withdrawn && ui.consent.checked) {
        recording = new Blob(parts, { type: recorder.mimeType });
        recordingUrl = URL.createObjectURL(recording);
        ui.playback.src = recordingUrl;
        ui.playback.hidden = false;
        ui.status.textContent = 'Review the take and type what you said.';
      } else {
        discard();
        ui.status.textContent = 'Recording discarded.';
      }
      update();
    }, { once: true });
    recorder.start();
    timer = setTimeout(() => { if (recorder.state === 'recording') recorder.stop(); }, 45000);
    ui.status.textContent = 'Recording…';
  } catch {
    release();
    ui.status.textContent = 'Microphone unavailable. Check permission and open this page on loopback.';
  } finally {
    pending = false;
    update();
  }
});
ui.stop.addEventListener('click', () => recorder?.stop());
ui.discard.addEventListener('click', () => { discard(); ui.status.textContent = 'Take discarded.'; });
ui.consent.addEventListener('change', () => {
  if (!ui.consent.checked) {
    withdrawn = true;
    if (recorder?.state === 'recording') recorder.stop();
    else discard();
  }
  update();
});
function audioFilename() {
  const extension = recording.type.includes('mp4') ? 'm4a' : recording.type.includes('ogg') ? 'ogg' : 'webm';
  return `${take.id}.${extension}`;
}

ui['save-audio'].addEventListener('click', () => {
  if (!ui['save-audio'].disabled) download(recording, audioFilename());
});
ui['save-reference'].addEventListener('click', () => {
  if (ui['save-reference'].disabled) return;
  const record = { ...take, consent: true, audio: audioFilename(), reference: ui.reference.value.trim() };
  download(new Blob([JSON.stringify(record, null, 2)], {type: 'application/json'}), `${take.id}.json`);
});
ui.prompt.addEventListener('change', update);
ui.reference.addEventListener('input', update);
addEventListener('pagehide', release);
update();
