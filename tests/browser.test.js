import assert from 'node:assert/strict';
import test from 'node:test';
import { captureOptions, microphoneError } from '../web/app.js';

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

test('flight tracking and rail schedules show provenance and unavailable fares', async () => {
  const { travelCardLines } = await import('../web/app.js');
  const row = { service_number: 'AI123', name: 'Air India', origin: 'Mumbai', destination: 'Delhi', passengers: 3 };
  const flight = travelCardLines(row, { data_type: 'flight_tracking' });
  assert.ok(flight.includes('Real-time flight information · Aviationstack'));
  assert.ok(flight.includes('Fare unavailable.'));
  assert.equal(flight.some(line => /seats|book/i.test(line)), false);
  const rail = travelCardLines({...row, service_number: '12951', name: 'Rajdhani', requested_class: '3ac'},
    { data_type: 'rail_schedule' });
  assert.ok(rail.includes('Railway schedule · RailRadar'));
  assert.ok(rail.includes('Requested class 3ac · availability unverified'));
});
