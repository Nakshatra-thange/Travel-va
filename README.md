# Travel Voice Transport

Phase 1 connects a browser microphone to a Python receiver through LiveKit Cloud. The optional server-generated tone checks the reverse audio path.

## Setup on Apple Silicon

From this directory, use a native ARM64 Python 3.11 or 3.12 and Node.js 22 or newer. The supplied `.env` should contain the three variables shown in `.env.example`.

```sh
python3.12 -c 'import platform; assert platform.machine() == "arm64"; print(platform.machine())'
python3.12 -m venv .venv
.venv/bin/python -c 'import platform, sys; assert platform.machine() == "arm64" and sys.prefix != sys.base_prefix; print(platform.machine(), sys.version.split()[0])'
.venv/bin/python -m pip install -r requirements.txt
npm ci
```

## Run the tests

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test tests/browser.test.js
```

The Python suite includes a loopback HTTP integration test. The JavaScript suite checks microphone error messages with simulated device errors.

## Verify microphone streaming and remote playback

In one terminal run:

```sh
.venv/bin/python -m transport.server --test-tone
```

In another terminal run:

```sh
open http://127.0.0.1:8080/
tail -F metrics/transport.jsonl
```

1. Click **Connect** and grant microphone access. Speak and confirm the level meter responds and the log contains `first_frame`, continuing `frame` records, and periodic `frame_rate` records.
2. Listen for the one-second tone played by the Python participant. If browser autoplay blocks it, click **Enable remote audio** as soon as it appears. Reconnect to repeat the tone. Use headphones if you want to avoid acoustic feedback into the microphone.
3. Leave the connection up for at least 10 seconds. Open **Audio diagnostics** to inspect the actual capture settings and codec. Look for `browser_webrtc` and `backend_webrtc` in the log. The first browser sample can precede the browser's receipt of RTCP feedback.
4. Click **Mute**, verify the indicator goes quiet, then **Unmute** and speak again. Click **Disconnect** and confirm that the browser stops using the microphone. Allow up to 12 seconds for the receiver to close after the participant leaves.
5. To verify permission denial, block microphone access in the browser's site settings and click **Connect**. Expect a clear error and an enabled Connect button. Restore the permission when done.
6. Stop the server with Ctrl+C. Startup without the test tone uses `.venv/bin/python -m transport.server`.

See [architecture](ARCHITECTURE.md) and [metric definitions](docs/evaluation.md).
