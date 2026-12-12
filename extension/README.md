# Myna tab recorder (Chrome extension)

Records the audio of **the browser tab you choose** — a Meet, Zoom or Teams call
in a browser, a YouTube lecture, the LMS video player — and sends it to your own
hosted Myna server for transcription. No bot joins the meeting and nothing is
recorded until you press Start.

The audio is uploaded in 10-second chunks while you record, so a three-hour
lecture is mostly on the server by the time it ends and a dropped connection
costs at most one chunk. The whole recording also stays on this computer, in
IndexedDB, so you can listen back or save it as a `.webm` file.

## Install it unpacked

1. Start the Myna server on this PC: `venv\Scripts\python.exe -m server` from
   the repository root. It listens on `http://127.0.0.1:8000`.
2. Create a **personal token** (`myna_...`, shown once) on the web app's
   settings page under Personal tokens. If that page is not built yet, create
   one from a terminal instead; the second call needs the session cookie from
   the first plus the CSRF header:

   ```
   curl.exe -c cookies.txt -H "Content-Type: application/json" -d "{\"username\":\"YOUR_NAME\",\"password\":\"YOUR_PASSWORD\"}" http://127.0.0.1:8000/api/login
   curl.exe -b cookies.txt -H "X-Myna-Request: 1" -H "Content-Type: application/json" -d "{\"name\":\"chrome extension\"}" http://127.0.0.1:8000/api/tokens
   ```
3. Open `chrome://extensions`, turn on **Developer mode** (top right).
4. Press **Load unpacked** and choose this `extension/` folder.
5. Open the extension's **Options** (on the card, *Details*, then *Extension
   options*). Enter the server address, paste the token, press **Save**.
   Chrome asks for permission to talk to that address — allow it. **Test
   connection** should answer with your username.

## Record a lecture

1. Open the lecture tab and start the audio or video playing.
2. Click the Myna icon in the toolbar. The popup opens on that tab.
3. The first time, tick **I understand** — Myna records only what you choose,
   and you are responsible for following your course's recording policy and the
   law where you are. The same reminder is printed on every visit.
4. Press **Start recording this tab**. The icon shows a red **REC** badge and
   the popup shows the elapsed time and how many parts have been sent.
   You keep hearing the tab: the captured audio is played back through the
   speakers.
5. Press **Stop** when the lecture ends. Once every part is acknowledged the
   extension asks the server to queue the transcript and offers a link to the
   job page. Closing the tab or navigating away also stops the recording.

### What happens on a failure

- **Stop and status never wait behind an upload.** Control messages are
  answered immediately, and every request has a timeout (30 s, 60 s for a
  part), so a dead network becomes a retry rather than a hang.
- **The red REC badge follows the recorder, not bookkeeping.** A permanent
  upload error (404/409/413/422) stops capture before the badge clears, and
  Stop closes the recording helper if it will not answer, so the indicator
  cannot go dark on a live recorder. The in-progress recording cannot be
  removed from the popup.
- **A refused token pauses instead of abandoning.** If the server rejects the
  token (401 or 403) while you are recording, capture keeps going, the parts
  stay on this computer and the popup says so. Fix the token in Options and the
  upload resumes at once; until then it retries on the normal backoff. Only a
  truly permanent per-upload error (404, 409, 413, 422) stops the server
  upload, and even then the local copy stays and you are told.
- **A crash does not leave a fake recording.** On startup and whenever the
  popup opens, Myna checks for a real recorder. If there is none, the
  recording is marked interrupted, its captured parts are kept and sent, and
  Start works again straight away.
- **A dead recording helper is noticed without opening the popup.** The
  offscreen document sends a heartbeat every few seconds. If it stops, a
  worker alarm ends the recording, clears the badge and sends what was
  captured.
- **The last part is never lost.** Stop resolves only after the recorder's
  final chunk is in IndexedDB; the transcript is requested only after every
  part is stored and acknowledged.
- **Retries survive worker suspension.** Unsent parts are retried from
  IndexedDB through `chrome.alarms` on one exponential schedule (1, 2, 4 ...
  capped at 60 s), retried until the parts are sent or you remove the
  recording. Chrome runs alarms no sooner than its minimum interval, about
  30 seconds, so after a long outage uploads resume within about half a
  minute. There is no fixed 15 s retry and no five-attempt limit.
- **Server limits are respected.** Myna records the `max_chunks` and
  `max_chunk_bytes` the server returns and stops cleanly with a plain message
  before writing a part the server would refuse.
- **Playback failure stops capture.** If Chrome will not let the extension
  play the captured audio back to your speakers, recording does not start, so
  the tab is never left silently muted.

Below the big buttons is **Recordings on this computer**: *Play* listens to the
local copy, *Save as file* writes a `.webm`, and *Remove local copy* deletes it
from this computer (not offered for the recording that is still running;
removing the copy of a stopped recording cancels any retries still pending for
it). The list shows how much space the copies use, and **Remove local copies
older than
30 days** appears when an old copy exists and asks before deleting. If the
computer runs out of space, recording stops with a plain message instead of
silently dropping parts. Myna's server deletes its own audio once the transcript
exists; the local copy is yours to keep or delete.

In **Options**, a plain `http://` address that is not `localhost`/`127.0.0.1`
shows a warning: the token and the audio would travel unencrypted over the
network.

## Permissions, and why each is needed

| Permission | Why |
|---|---|
| `tabCapture` | The whole point: hear the audio of the one tab you pick. Chrome mutes the tab while it is captured, which is why the audio is played back to your speakers. |
| `offscreen` | Tab capture and `MediaRecorder` need a document. Recording lives in an offscreen document with reason `USER_MEDIA`, so it keeps running when the popup closes. |
| `storage` | Keeps the server address, model, language, expected speakers and your token in `chrome.storage.local`, plus which recording is in progress. |
| `activeTab` | After you click the icon, lets the popup read the current tab's id, title and URL: the title names the transcript, and the URL is refused if it is a `chrome://` page. Nothing else is read, and only for the tab you clicked on. |
| `alarms` | Retries unsent parts after Chrome has suspended the service worker: if a lecture ends while the connection is down, an alarm wakes the worker and the upload resumes from IndexedDB instead of waiting for the popup to be opened. |

Host permissions are deliberately narrow: `http://127.0.0.1:8000/*` and
`http://localhost:8000/*`. A server on any other origin (a laptop on the local
network, say `https://192.168.1.5:8443`) is requested at runtime when you press
**Save** in Options, from `optional_host_permissions`.

There are **no content scripts**, no `<all_urls>`, no `tabs` permission and no
`scripting`. Everything is bundled: no remote code, no CDN, no analytics, and
the extension pages run under `script-src 'self'`.
## Privacy

- Recording starts only on your click, shows a red REC badge while it runs, and
  never joins or records anything on its own.
- The token is kept in `chrome.storage.local`, never written to a log, and
  shown masked in Options (`myna_••••••••xxxx`).
- Audio goes only to the server address you configured, as `Authorization:
  Bearer <your token>` requests. There is no CSRF header and no cookie use.
- The server deletes the audio once the transcript is ready; the copy in
  IndexedDB stays until you remove it. Removing the extension removes it too.
- No analytics, no telemetry, no third-party scripts or fonts.

## Files

```
manifest.json      MV3 manifest
background.js      thin MV3 wiring: hands the Chrome globals to lib/worker.js
lib/worker.js      session, uploads, badge, tab listeners, alarms (testable)
offscreen.html/js  tab capture, speaker playback, MediaRecorder, IndexedDB writes
lib/recorder.js    final-chunk stop, playback check, server-limit and storage messages
popup.html/js/css  the popup: consent, Start/Stop, progress, local recordings
options.html/js/css server address, token, model, language, speakers
icons/             toolbar icons
lib/api.js         the hosted Myna API client and plain-word error messages
lib/uploader.js    resume-aware chunk upload and completion
lib/chunkqueue.js  resume diffing and the chunk queue rules
lib/backoff.js     retry schedule, 60 s cap, which statuses are retryable
lib/sha256.js      SHA-256 hex of a chunk (WebCrypto)
lib/store.js       IndexedDB: recordings, chunk data, chunk metadata
lib/settings.js    server URL and token rules, settings validation
lib/sanitize.js    title and filename sanitising
lib/state.js       the idle -> recording -> uploading -> done state machine
lib/tabs.js        which URLs Chrome refuses to capture
lib/format.js      elapsed time, byte sizes, part counts
tests/             node:test suites for everything in lib/
```

## Tests

From the repository root (Node 26, no packages, no build step):

```
node --test extension/tests/
```

Inside this folder the same thing is `npm test`, which just runs
`node --test tests/`. They cover the pure modules (resume diffing, chunk queue
accounting and coverage, the backoff schedule and 60 s cap, SHA-256, settings
validation including distil forcing English and the plain-http warning, title
and filename sanitising, API error wording and timeouts, and the state
machine), plus the worker wiring driven through a fake `chrome.*` and an
in-memory stand-in for IndexedDB: status and Stop while an upload hangs, each
permanent-error path, stale-recording reconciliation, Stop waiting for the
recorder, alarm-driven resume after a simulated worker restart, retry delays
reaching 60 s, consent refusal, the server chunk limit, playback failure and
the storage-quota path. No test touches a real browser, real IndexedDB or the
network.

## Server API used

Every request sends `Authorization: Bearer <personal token>`; no cookie and no
CSRF header are involved.

| Call | Purpose |
|---|---|
| `POST /api/uploads` `{source:"tab", title, model, language, expected_speakers}` | Opens the upload; answers `{id, max_chunk_bytes, max_chunks}` |
| `PUT /api/uploads/{id}/chunks/{n}` raw WebM + `X-Chunk-SHA256: <hex>` | One 10-second part; the same part twice is harmless |
| `GET /api/uploads/{id}` | `{received: [indices], ...}` — what to resume from |
| `POST /api/uploads/{id}/complete` `{chunks: N}` | Assembles and queues the job; answers `{job_id}` |
| `GET /api/jobs/{id}` | `{state, progress, ...}` for the popup |
| `GET /api/me` | Used by **Test connection** |

The transcript page for a finished job is `<server>/jobs/<job_id>`.

## What is not verified here

The tests run without Chrome, and this build environment has no browser. These
parts can only be confirmed in a real Chrome and were not:

- `chrome.tabCapture.getMediaStreamId` handing a stream id to the offscreen
  document, and `getUserMedia({audio:{mandatory:{chromeMediaSource:"tab",
  chromeMediaSourceId}}})` accepting it.
- Whether Chrome keeps the offscreen document alive for a multi-hour lecture.
  The MV3 service worker may be suspended between chunks; every part is in
  IndexedDB first, and an alarm resumes the upload even with the popup closed.
- That `chrome.alarms` wakes a suspended worker when expected (Chrome's minimum
  alarm delay is about 30 s, so the first retry steps land there), and that
  `chrome.offscreen.closeDocument()` really ends capture on this Chrome
  version.
- Playing the captured stream back through `AudioContext` (tab capture mutes the
  tab, and this is the documented way to hear it again), including the path
  where Chrome refuses playback and recording must stop.
- The exact event order when the recorded tab closes: the final
  `dataavailable`, the recorder's stop promise and the worker's Stop. The code
  waits for the recorder's own promise, but the timing needs real Chrome.
- The exact wording of Chrome's runtime host-permission prompt.

By design:

- Capture cannot resume after a browser restart or a dead recording helper. The
  interrupted recording is marked as such, its parts stay on this computer and
  are still uploaded, and a new recording can start immediately.
- `chrome://` pages, the Chrome Web Store and `file://` pages cannot be captured.
- If capture fails after the upload session was created, that empty session is
  left on the server, which marks it abandoned after 24 hours.
- There is no public sign-up and no way to edit a transcript; this extension
  only records and hands the audio over.
