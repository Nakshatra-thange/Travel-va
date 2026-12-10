import assert from 'node:assert/strict';
import test from 'node:test';
import { duration, inr, overnight, providerAttribution, publicCode, travelClass, travellerCount } from '../web/product.js';
import { captureOptions, currentSearchGeneration, microphoneError } from '../web/app.js';

test('microphone permission denial explains how to retry', () => {
  for (const name of ['NotAllowedError', 'PermissionDeniedError']) {
    assert.match(microphoneError({ name }), /denied.*browser settings.*reconnect/i);
  }
});

test('missing and busy microphones have distinct messages', () => {
  assert.match(microphoneError({ name: 'NotFoundError' }), /no microphone/i);
  assert.match(microphoneError({ name: 'NotReadableError' }), /system settings/i);
});


test('AEC can be toggled independently of channel count, noise suppression and gain control', () => {
  for (const enabled of [true, false]) {
    assert.deepEqual(captureOptions({ echoCancellation: enabled }), {
      channelCount: 1,
      echoCancellation: enabled,
      noiseSuppression: true,
      autoGainControl: true,
    });
  }
});

test('noise suppression defaults on and can be changed independently of AEC and AGC', () => {
  assert.deepEqual(captureOptions(), {
    channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
  });
  for (const echoCancellation of [true, false]) {
    for (const noiseMode of ['webrtc', 'off', 'rnnoise']) {
      assert.deepEqual(captureOptions({ echoCancellation, noiseMode }), {
        channelCount: 1, echoCancellation, noiseSuppression: noiseMode === 'webrtc', autoGainControl: true,
      });
    }
  }
});

test('AGC defaults on and can be toggled while AEC and suppression stay on', () => {
  for (const autoGainControl of [true, false]) {
    assert.deepEqual(captureOptions({ autoGainControl }), {
      channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl,
    });
  }
});

test('live tracking, published schedules and mock inventory have distinct provenance', () => {
  assert.equal(providerAttribution({data_type: 'flight_tracking'}), 'Real-time flight information · Aviationstack');
  assert.equal(providerAttribution({data_type: 'flight_schedule'}), 'Published flight schedule · Aviationstack');
  assert.equal(providerAttribution({data_type: 'rail_schedule'}), 'Railway schedule · RailRadar');
  assert.equal(providerAttribution({data_type: 'simulated'}), 'Simulated inventory');
});

test('product formatting preserves Indian route codes, fares and overnight arrival', () => {
  assert.deepEqual([577, 143, 439].map(duration), ['9h 37m', '2h 23m', '7h 19m']);
  assert.deepEqual(['3ac', '2ac', 'sleeper'].map(travelClass), ['AC 3 Tier (3A)', 'AC 2 Tier (2A)', 'Sleeper (SL)']);
  assert.deepEqual(['iata:PNQ', 'rail:PA', 'rail:BPL'].map(publicCode), ['PNQ', 'PUNE', 'BPL']);
  assert.equal(inr(282500), '₹2,825');
  assert.equal(inr(12345678), '₹1,23,456.78');
  assert.deepEqual([1, 3].map(travellerCount), ['1 traveller', '3 travellers']);
  assert.equal(overnight('2026-12-11T17:30:00Z', '2026-12-11T20:30:00Z'), 1);
  assert.equal(overnight('2026-12-11T08:00:00+05:30', '2026-12-11T17:00:00+05:30'), 0);
});


test('active search holds through acknowledgements and clears on journey changes', () => {
  const session = {};
  assert.equal(currentSearchGeneration(session, {active_search_generation_id: 1}, 1), 1);
  assert.equal(currentSearchGeneration(session, null, 2), 1);
  assert.equal(currentSearchGeneration(session, {active_search_generation_id: 1}, 2), 1);
  assert.equal(currentSearchGeneration(session, {active_search_generation_id: null}, 3), null);
  assert.equal(currentSearchGeneration(session, {active_search_generation_id: 4}, 4), 4);
});
