import assert from 'node:assert/strict';
import test from 'node:test';
import { microphoneError } from '../web/app.js';

test('microphone permission denial explains how to retry', () => {
  for (const name of ['NotAllowedError', 'PermissionDeniedError']) {
    assert.match(microphoneError({ name }), /denied.*browser settings.*reconnect/i);
  }
});

test('missing and busy microphones have distinct messages', () => {
  assert.match(microphoneError({ name: 'NotFoundError' }), /no microphone/i);
  assert.match(microphoneError({ name: 'NotReadableError' }), /system settings/i);
});
