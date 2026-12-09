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
