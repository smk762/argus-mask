# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security

- **Breaking:** every HTTP request to the server or the editor, `GET` and `/health` included, is refused with `403`
  `untrusted Host` unless its `Host` is an IP address, `localhost`, `mask`, `argus-mask` or a name in
  `ARGUS_MASK_TRUSTED_HOSTS`. A web page that pointed its own domain name at mask (DNS rebinding) could read its faces
  and the editor's recordings. **Migration:** if a browser, proxy, probe or another service reaches mask by any other
  name (a machine name, `host.docker.internal`, a generated container name), add that name to
  `ARGUS_MASK_TRUSTED_HOSTS`.

### Added

- **The editor's published API says what each route answers with** (`editor/replies.py`; editor API 1.4), so a UI in
  another repo can generate its types. A guided build job now names its `step` (`build`), as the other jobs do (#376).
- **An editor UI can be served from another origin** ([docs/editor-ui.md](docs/editor-ui.md); editor API 1.5).
  - `ARGUS_MASK_EDITOR_TOKEN`: every change to the editor then needs it. Reads stay open. **Set it before updating an
    editor whose `--host` is not loopback**: without it, that editor now refuses every change (503) (#378).
  - `ARGUS_MASK_EDITOR_UI_ORIGINS`: the origins that may use the editor; their changes need the token (#378).
  - The viewer's modules are served under `/viewer/`, listed with their exports in `/viewer/modules.json` (#379).
  - `argus-mask editor --api-only` (`ARGUS_MASK_EDITOR_PAGES=0`) serves no pages, and `argus-mask editor-ui` writes them
    as a static site (#377).

### Changed

- **The editor's guided jobs share one start, run and stop** (`editor/jobs.py`), its pages share one `el()`, `$` and
  `status()` (`reach.js`), and unused helpers are gone. `scenes.json`, `aliases.json`,
  `favourites.json` and consent records are written with cortex's `write_atomic` (#381).

### Fixed

- **The guided Turns and Speech steps say when `uv` is missing**, as Rest does, instead of reading as ready and failing
  when run. The reason names `ARGUS_MASK_UV`.
- **Rebuilding a face that was only exported shows the new preview** in the editor, not the old exported model.

## [0.8.0] - 2026-12-27

### Added

- **Speech in any Grok voice carries `ARGUS_MASK_TTS_CLONE_TOKEN`.** After 0.4.0, argus-echo's Grok engine speaks only
  for a named consumer, so its built-in voices stopped. This applies to the service `ARGUS_GROK_URL` names.
- **Speech carries argus-echo's `ECHO_API_TOKEN`.** After 0.4.0, argus-echo refuses all speech without a token when its
  port is not on loopback, so a built-in voice stopped too. Set the same value as echo's, in the environment or the suite
  file, **before updating echo**. It goes only to the TTS services in argus-mask's own settings.

### Changed

- **Every variable is declared in one place** (`argus_mask.declared`, argus-cortex ADR-0010), and `.env.example` is
  generated from it and checked in CI. No variable the server or the editor reads has a new name.
  - **Compose's `.env` takes mask's own names** (`ARGUS_MASK_DRIVER`, `ARGUS_MASK_CORS_ORIGINS`, ...). The short names
    it used before (`DRIVER`, `A2F_URL`, `FPS`, `CORS_ORIGINS`, `TRUSTED_HOSTS`, `READ_ONLY`, `TTS_URL`, `TTS_VOICE`)
    still work; when both are set, mask's own name wins. Compose also reads the shell, so an `ARGUS_MASK_*` exported
    for a local editor now reaches the container too.
  - Compose now also passes `ARGUS_MASK_TTS_SERVICES`, `ARGUS_MASK_TTS_CLONE_TOKEN` and
    `ARGUS_MASK_A2F_INSECURE_TOKEN` on, and no longer sets `ARGUS_MASK_READ_ONLY=0` when nothing asks for it.
  - Every variable but `ARGUS_MASK_A2F_INSECURE_TOKEN` can be set in the suite file, not only the broker's, the peers'
    and the TTS ones. The environment still wins.
  - A blank variable means its default. A blank `ARGUS_MASK_FPS` or other number used to stop startup, and a blank
    `ARGUS_MASK_ASSETS_DIR` meant the working directory.
- **MediaPipe 0.10.35** (was 0.10.21) in the LAM image, the rest fit and the speech check. It no longer brings protobuf,
  whose 4.x has a known vulnerability (GHSA-7gcm-g887-7qv7), or jax. Heads need no new fit: the landmarks are the same.
  **On Linux, the machine that runs the rest fit and the speech check now needs `libGLESv2`** (`apt install libgles2`).
  The LAM image already has it.
- **argus-ci v1.5.1.** The workflows are pinned to the released commit. They were pinned to an untagged commit from just
  before the release.

### Fixed

- **A job stopped while its script was starting no longer leaves a browser running.** Rest fits, speech checks and
  turn measurements are affected; only the script's own process was stopped, not what it had already started.
- Stopping a splat head build finishes its cleanup when it is stopped twice, and asks Docker again when the first stop
  times out. A changed LAM checkout or model folder is no longer served from the head cache, whose
  key changed: each head is built again the first time after the upgrade.
- The a2f check gives up at its deadline when a reply trickles in.
- The editor keeps the selected face when a refused alias reloads the list.
- **A splat head no longer fails with "did not load in 60 s" when it had in fact loaded.** The renderer never clears its
  loading flag when a head's file arrives in one piece, and the viewer waited for that flag. It hit about half of the
  loads from a local server, and failed rest fits and speech checks.
- `argus-mask schema` prints the write failure for the editor OpenAPI instead of a success line when that write did not succeed.
- The editor API contract (`EDITOR_API_VERSION` 1.1) no longer requires derived provenance fields on a request, binds a consented voice to its release, and documents the origin check on `GET /voices?tts=`.

## [0.7.0] - 2026-12-25

### Added

- **The editor keeps a picture of each face** (`assets/.thumbs/`). The first page to need one renders it; after that
  the Broadcast and Saved faces pages load an image, where each LAM head could take a minute or show none.
- **Favourites on the Broadcast page.** A star on each face lists it first, on every device.
- **Delete on the Broadcast page**, for any face, the editor's own or not. It calls
  `DELETE /saved/{id}?from=export&any=1` (behind the `WriteGuard` origin and read-only checks) and moves the face to
  `assets/.trash/`. A face an alias points at is refused, and so is a folder the editor did not make that has no
  `manifest.json`. Without `any=1`, as on the Saved faces page, only a face the editor made (its `preset.json`, or a
  guided head's `build.json`) can be deleted.
- **The editor's HTTP API is a published contract** (#216, step 1): `schema/editor-api.openapi.json`, written by
  `argus-mask schema` and checked in CI. It has its own version (`EDITOR_API_VERSION`, 1.0), which the editor
  reports on `/health` as `wire.editor_api` and as the version of its `/openapi.json` (was the package's).


### Changed

- **argus-cortex 0.23 and argus-ci v1.5.0.** The cortex pin is `>=0.23.0,<0.24`, the argus-ci workflows are pinned to v1.5.0,
  and `faces.sha256_file` is cortex's own. The suite rules' new findings are in the baseline.
- CI runs the tests in four processes (`test-workers: 4`), so a PR waits less for them.
- **The Audio2Face server's port is 8112** (#312), the port SUITE.md gives it. It was 8110, which SUITE.md gives to
  argus-realms. Recreate the a2f container, and change any `A2F_URL`, `ARGUS_MASK_A2F_URL` or `A2F_PUBLISH` that
  names 8110.
- **`a2f/README.md` says how to reach the Audio2Face server from another machine**: TLS in front (a reverse proxy
  and an `https://` URL), or `ARGUS_MASK_A2F_INSECURE_TOKEN=1` only on a link that is already encrypted. The README's
  configuration table lists that switch. The changelog's own entries now agree on where the demo deploys from.
- `lam/Dockerfile.base` names its CUDA image by digest as well as tag, so a tag pushed again changes nothing.
- `record` raises `NoBrowserError` (a `RecordError`) when no browser starts at all, apart from one that starts and
  cannot render the face.

### Fixed

- **A browser no longer runs an old editor script after an update**: the pages and scripts are checked on each load.
- The hosted demo serves `robots.txt`, which names its `sitemap.xml`.
- **The hosted demo serves `/favicon.ico`**, the Dragonhound icon, where browsers asking for it got a 404.
- Deleting a voice on the Voices page asks the TTS service that holds the clone, whatever service the page names. A
  voice whose service is not an HTTP one is refused with a 409 and kept, not trashed.
- `record` refuses a clip name that differs only in case from its own WAV, take or frames, which on a case-insensitive
  file system (macOS, Windows) would overwrite them.
- `lam/refine_gaussians.py` reads `offset.ply` up to the same size limit as other archive members, and `a2f/check.py`
  reports a malformed URL instead of raising.
- The editor sends a recording's WAV as `audio/wav` and its take as `application/x-ndjson`, where the type was
  guessed from the file name. `argus-mask schema` no longer ends in a traceback on a malformed setting.
- **Speech in a cloned voice carries `ARGUS_MASK_TTS_CLONE_TOKEN`.** After 0.4.0, argus-echo speaks in an
  owned clone only for its owner, and would tell `say`, `POST /speak` and the editor that their own voice does not
  exist. Set the token where the server and `say` run too, or in the suite file. It is still never sent
  over plain http to a host you have not listed: the speech is asked for without it, and a refusal says why.
- **The rest fit, the speech check and the LAM image install again.** All three pinned MediaPipe 0.10.14, which PyPI no
  longer offers. They now pin 0.10.21, and a test keeps the image and the editor on one version. An image already built
  keeps working.
- The rest fit and the speech check run on Python 3.12 in an environment of their own, where a checkout on 3.13 had no
  MediaPipe to install. The rest fit also brings its own Playwright.
- `lam/frontend.py` and `lam/likeness.py` stop the MediaPipe detector after 120 s and say so, where a detector that
  hung held the head build or the likeness score for ever. The release gate's check that the image copies only the
  wheel from the build stage now refuses `/dist/.` and `/dist/*` too.
- **Deleting a voice no longer trashes its record on a 404 alone.** A TTS service also answers 404 for an id it could
  not match, and the record is the only way from the editor (a consent revocation included) to the clone. The record
  goes once the service's own list shows the clone is not there; otherwise the delete is refused (502) and says what
  to check. The same holds for the clone removed when a revocation lands while a voice is being made.
- `consent revoke` reports a face whose folder would not move to the trash as a removal that failed, by its id
  (`Withdrawal.faces_failed`), where it was listed with folders that could not be read.
- **Two stars set at once are both kept**, and a `favourites.json` that cannot be read is no longer written over
  with a list of one: the star is refused (500) with what to do, and the file stays as it was.
- A guided step cut short between holding a file and swapping it leaves no `.was` file behind after the next read.
- The Audio2Face server writes its model JSON aside and renames it in, so a write cut short never leaves half a file.
- A turns report whose `threshold` is `true` or `false` is refused, not read as 1 or 0.
- `fetch_stock_head.py` reports a download cut short mid-body as a fetch error, not a traceback.
  `make_asset_catalogue.py` reads a `Content-Length` that is not ASCII digits as no size, and refuses `tries` under 1
  by name.
- The demo's reach check (`demo/bombadil/reached.mjs`) counts a page with no caption or scrubber field as not having
  shown one, where it crashed or counted the caption as seen.
- The age read ranks a face whose `bbox` curator sent as an object last, where it stopped the step with a `KeyError`.
- The demo's docs build refuses, with what to check, when a `git` call does not answer in 60 s, where it waited
  for ever.
- A stream the Audio2Face server ends with an error reports that error, where it sometimes said only that a2f closed
  the stream (when the server had closed before the next audio was sent).
- The Audio2Face server refuses a stream whose `fps` is not the warmed `A2F_FPS`, where another rate reloaded the
  model (about a second) and a client could stall the one-stream slot by alternating rates.
- A consent check whose server closes before any status line is treated as unreachable, as a connection reset on
  the same path already was, not as a reply that broke HTTP.
- The editor's `server_get` strips a trailing slash from the server URL, so `--server-url http://host:8000/` no
  longer requests `//health`.
- Export answers with the face id, not the host's absolute assets path.
- A guided save with some but not all look-alike fields filled is refused on the page, naming the missing fields.
- Generated voice candidates take the lowest unused `candidate-N.wav` name, so a removal cannot reuse a name still
  in the set.
- `GuidedStore.change` reports a build removed before the write as `NoSuchBuild`, as `keep` and `_stage` already did.
- The 0.5.0 changelog entries for `ARGUS_GPU_COORDINATOR` now agree: it left `.env.example`.
- The LAM image installs MediaPipe from a hashed lock (`lam/mediapipe-requirements.txt`), so a rebuild cannot silently
  change the tracker's transitive packages.
- Curator's age call labels a JPEG or WEBP as that type, not always `image/png`.
- `a2f/check.py` reads a health reply up to a size and a deadline, where a slow drip could hang the check.
- The LAM base image deletes the FBX SDK wheel in the same step that installs it.
- A LAM docker client that misses its wait is reaped after it is killed, and a likeness picture is closed after
  its header is read.
- A failed alias reload on Saved faces is reported, not left as an unhandled rejection.

### Security

- **A script that names an unconfigured TTS service on a `GET` must send `X-Argus-Mask: 1`** (`GET /voices?tts=…`
  on the editor). Without it, and without a browser's same-origin mark, the request is refused (403), so another
  site's page cannot make the editor call a service you never configured. The editor's own page sends it.
- **A name or target in `aliases.json` that is a path is never looked up on disk**: only a face id is joined to the
  assets root. The other joins the suite's `inter-path-join` rule named (a recording's name, a framing's model, a
  saved face's model file, a pack's download, a bake's outputs, the shape fit's files) check the segment where it is
  joined, and leave the baseline (51 hits to 38).

## [0.6.0] - 2026-12-18

### Added

- **A revoked voice's failed TTS delete is retried and shown until the service confirms it** (#243). The editor tries
  again at startup and every 15 minutes, and deletes the voices of a revocation dated in the future once it takes
  effect. What is left shows on the Voices page, in `argus-mask consent list` (which takes `--voices`) and as the
  editor's `/health` check `revoked_voices`.
- The hosted demo's pages each name their canonical URL, and `sitemap.xml` lists them (#213).
- The hosted demo is tested by Bombadil (`demo/bombadil`, #291): on every PR a browser walks round the built site at
  random and checks the play button, clip buttons, captions, scrubber and credits dialog in each state it reaches.

### Changed

- The editor's hair picker marks `bob01` and `bob02` "covers an eye" and lists them last (#59).
- Updated from argus-pkg-template 8937f34: CI checks the branch rules and the published docs, `docs/cli.md` is the
  generated CLI reference (`make docs`), and tests hold the version, image and Python-matrix rules.
- Package metadata: PyPI keywords and Trove `Topic ::` classifiers, so PyPI lists the package under its subject. They reach PyPI with the next release.
- **The Audio2Face server needs `A2F_TOKEN`** (suite rule `admin-fail-open`). With none set it refuses every
  `WS /drive` with 503, where it used to let any client that reached the port drive the GPU; its `/health` answers
  `ready: false` with the reason, which mask's own `/health` shows. There is no opt-out: the server listens on every
  address of its container, so it cannot tell who reaches it. `a2f/check.py` sends the token from `A2F_TOKEN`, and
  `demo/make_clips.py` from `ARGUS_MASK_A2F_TOKEN`.
  **Migration:** before updating the a2f image, set `A2F_TOKEN` (`openssl rand -hex 32`) in compose's `.env`, which
  gives it to both services, or set it on the server and `ARGUS_MASK_A2F_TOKEN` to the same value on mask; then
  recreate both.
- **Python 3.12 is the floor, and 3.13 the version to run** (`requires-python = ">=3.12"`, was `>=3.11`). The image is
  built on `python:3.13-slim` (was 3.15, which no test ran on), CI tests 3.12 and 3.13, and `make install`, the demo
  build and the `lam` job use 3.13. The Audio2Face and LAM images keep the Python 3.10 their bases need.
  **Migration:** a virtualenv on 3.11 has to be made again (`rm -rf .venv && make install`).
- **argus-cortex `>=0.22,<0.23`** (was `>=0.20,<0.21`; `demo/requirements.txt` with it). Cortex now refuses an on/off
  setting it does not recognise instead of reading it as off, so `ARGUS_MASK_READ_ONLY=enabled`, which used to leave
  writes open, stops the server and the editor at startup with an error that names the variable. **Migration:** set it
  to `1` or `0` (`true`, `yes`, `on` and their opposites also work).
- CI calls argus-ci at its `v1.3.0` release (python-ci, suite-rules, suite-check, pages-deploy), from `v1.0.0`. The
  suite-rules baseline takes the hits of the rules new to it (`data-path-join` 12, `dockerfile-user-copy` 4,
  `entrypoints-on-top` 3, `agent-instruction-owners` 2, `admin-fail-open` 1) as their to-do list.

### Fixed

- Stopping a guided build job while its result is being written now waits for the write: the job says what was stored,
  not "stopped", and the next job does not start early.
- The editor's Broadcast page no longer offers Stop for a broadcast whose start reply was lost and so has no id; it
  asks the editor until it can say whether one is playing.
- A TTS service's `/health`, `/speakers` and `/clones` replies are read up to a size and a time limit, and each voice
  list has its own wait while the service loads its model.
- The hosted demo says so when the browser has no WebGL, instead of showing an empty stage.
- The hosted demo clears the last clip's caption as soon as the next clip is ready, not a frame later.
- A LAM splat archive's member names are checked as the archive wrote them.
- An asset pack's member paths are resolved until they stop changing (argus-cortex's `safe_join`), and a path that
  never does is refused as a `PackError`.
- A guided build's work file named as a folder that is already there is refused with a `GuidedError`, not an
  `IsADirectoryError`.
- **The Voices page sends no recording to a TTS service whose `/health` does not answer**: making a voice is refused
  (502) when the service's `/health` fails or is not a JSON object. It was read as "not hosted", so a hosted engine
  with a failing `/health` could be sent a real person's clips. A service still loading its model (503) is
  waited for, then reported as still loading.
- **A clone whose record cannot be saved is deleted from the TTS service again**, or, when that fails too, the answer
  names the clone and the service so it can be deleted by hand. It was left there with no `voice.json`, where a
  consent revocation could not find it. The clips kept with a voice are now the bytes that were sent, so a staged
  clip evicted during a long clone no longer fails the save. When the clone call times out or its answer is
  lost, the error says the clone may be on the service and where to delete it.

## [0.5.0] - 2026-12-10

### Added

- **Curator's service token (argus-cortex 0.20, cortex ADR-0012).** argus-curator now requires a bearer on every
  write route (curator#287), and every curator call mask makes is one (`POST /upload`, `/scan/folder`,
  `/scan/{id}/select`, `/scan/{id}/delete`, `/faces`, `DELETE /scan/{id}`). The editor's `CuratorClient` sends the
  suite-wide `ARGUS_CURATOR_API_TOKEN` (environment, then the suite file) through cortex's
  `peers.peer_auth_headers`, to curator and nothing else. It is kept back over plain http to a host that is neither
  loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS`, and curator's redirects are followed only to the same host and never
  from https to http. A `401` or `503` names the variable and whether it was refused, withheld or unset, never the
  value. **Migration:** set `ARGUS_CURATOR_API_TOKEN` for the editor (ideally in the suite file, which curator reads
  too), or the portrait and age checks come back `not_checked` from a curator that is not on loopback.
- **`ARGUS_MASK_TTS_CLONE_TOKEN`**: argus-mask's token for a TTS service's clone routes. argus-echo is closing
  `POST /clone-voice` and `DELETE /clones/<id>` to anything but a named consumer's token
  (`ECHO_CLONE_TOKENS=argus-mask:<token>`, argus-echo#121); the Voices page and `consent revoke` now send this one
  as a bearer on those two calls only. It is never sent over plain http to a host that is neither loopback nor in
  `ARGUS_PLAIN_HTTP_KEY_HOSTS`, nor along a redirect from https to http. A `401` from the service names the
  variable to set. **Migration:** once the engines require a token, set it for the editor (and for whoever runs
  `consent revoke`), or making a voice fails and a revocation cannot delete the person's voices from the service.


- **Grok voices.** The editor offers the voices of argus-echo's grok engine (Grok Voice, hosted by xAI, argus-echo#67)
  when the suite names it (`ARGUS_GROK_URL`), beside the default service and the suite's XTTS; never as the default,
  since xAI bills every character. Broadcast's voice list marks a hosted service (`/voices/all`'s `hosted`) and shows
  Grok's display names (Eve, not eve). The Voices page does not make voices on a hosted engine: it refuses before any
  clip is sent, and says to make the voice on XTTS, or in xAI's console and pick it from the list.

- **The editor as a service.** `deploy/argus-mask-editor.service`, a systemd user unit with its settings in
  `~/.config/argus/mask-editor.env` (`deploy/editor.env.example`), so the editor starts at boot and restarts when it
  stops; `deploy/README.md` says how to install and check it.

- **Share cards for the hosted demo.** The demo page and every /docs/ page carry Open Graph and Twitter card tags (each with its own title and URL, a shared 1200x630 `og.png`), so a link to them shows a preview card.

- **The Audio2Face server is a suite peer.** `compose.yaml`'s `a2f` service carries the suite directory labels
  (`argus.peer: a2f`, `argus.service: argus-mask`, `argus.health`, `argus.port`) and `ARGUS_PEER`, and its
  `GET /health` is argus-cortex's `ServiceHealth`: `status` `ok` once the model is loaded, `starting` until then,
  with `version` / `build` from the image's `VERSION` / `GIT_SHA` build args. Every field it had is still there
  (`ready`, `reason`, `model`, `fps`, `gpu_solver`, `busy`, `streams`) and it still answers 200 while starting, so
  mask's driver, `a2f/check.py`, the image's healthcheck and argus-iris's container resident read it as before.
  The image has no argus-cortex; `tests/test_a2f_health.py` validates the body with cortex's model.
- **Broadcast offers every model's voices.** The voice list holds the voices of every configured TTS service at
  once, grouped by the engine each names in its `/health` (`miso`, `xtts-v2`): `ARGUS_MASK_TTS_URL`'s first, then
  the new `ARGUS_MASK_TTS_SERVICES` (comma-separated) and the suite's XTTS when `ARGUS_XTTS_URL` names it. Picking a
  voice sets the TTS URL to its service. The editor's `GET /voices/all` lists them by service; a configured
  service needs no origin check, as the default never did.
- **`GET /health` is argus-cortex's `ServiceHealth`** on the server and the editor (`install_health`): `service`,
  `version`, `status` (`ok`, or `degraded` when the driver does not answer), `started_at`, `wire`
  (`mask_version`), `checks` (`driver`), `read_only`, and `build` / `peer` from `ARGUS_BUILD` / `ARGUS_PEER`. Every
  field it had is still there under the same name: the server's `driver`, `fps`, `free_vram_mb`, `faces`, `live`,
  `screens`, `aliases`; the editor's `ready`, `reason`, `building`. It still answers 200 whenever the process does.
  `GET /health?checks=0` skips the check; the image's healthcheck uses it.
- **Suite-wide peer URLs** (cortex's `peers`). `ARGUS_MASK_DARKROOM_URL`, `ARGUS_MASK_CURATOR_URL` and
  `ARGUS_MASK_OCR_URL` still win; unset, mask reads `ARGUS_DARKROOM_URL`, `ARGUS_CURATOR_URL` and `ARGUS_OCR_URL`.
  `off` turns one off for mask. `ARGUS_MASK_TTS_URL` is used as written (a stream endpoint, or `wyoming://`); unset,
  mask uses the suite's XTTS engine, `ARGUS_XTTS_URL`, at `/synthesise/stream`.
- **The suite file** (`$XDG_CONFIG_HOME/argus/suite.env`, `/etc/argus/suite.env` in a container): the broker URL and token
  and the peer URLs can be set there once. `live_coordinator()` reads the broker settings through cortex's
  `settings`, as `coordinator_from_env()` does. `compose.yaml` mounts it (see Changed).
- `compose.yaml` labels the server for argus-iris's directory: `argus.peer: mask`, `argus.service: argus-mask`,
  `argus.health: /health`, `argus.port: "8109"`, and sets `ARGUS_PEER`.

### Changed

- **argus-cortex pin is now `>=0.20.0,<0.21`** (and `demo/requirements.txt` with it). Two of cortex's changes reach
  mask: the GPU broker's token is no longer sent over plain http to a host that is neither loopback nor in
  `ARGUS_PLAIN_HTTP_KEY_HOSTS` (compose now passes that variable to `mask`), and a suite-file line that does not
  parse now sets its name to the line's text instead of nothing, so mask's refusal of an unparseable
  `ARGUS_GPU_BROKER_TOKEN` line checks where the value came from rather than whether it is empty. The clone token's
  plain-http rule is cortex's `net.plaintext_credential_host` now, not a local copy.


- CI calls argus-ci at its `v1.0.0` release, pinned by commit SHA, instead of the moving `@v1` tag; Dependabot proposes each later argus-ci release as a PR.
- **The suite file is mounted by default** (#219, cortex 0.17's ADR-0009): `compose.yaml` mounts the directory
  `/etc/argus` read-only and adds group `argus` (gid 8120), so a root-owned, mode 640 `/etc/argus/suite.env` reads
  whatever user the image runs as. A host without the directory still starts: Docker creates `/etc/argus` empty
  (root-owned) at the first `up`. The container sees every file in `/etc/argus`, not only `suite.env`: keep only
  the suite's own files there, or drop the mount and `group_add` (a compose override) on a host that keeps other
  secrets in it. `ARGUS_GPU_COORDINATOR` and `ARGUS_GPU_BROKER_FALLBACK` leave `compose.yaml` and `.env.example`:
  `ARGUS_GPU_BROKER_URL` alone selects the broker. Cortex still reads them from the environment, as overrides.
- **argus-cortex `>=0.19,<0.20`** (was `>=0.15,<0.16`; `>=0.16,<0.17` earlier in this release). The guided editor's
  clock is cortex's `utc_now()` (an aware UTC `datetime`, as before) instead of mask's own copy in `editor/guided.py`
  (#225). Cortex 0.19 reads the suite file's quoting strictly: a quoted value ends at its closing quote, so
  `KEY="abc" # note` now reads `abc`, and a line with no closing quote is skipped with a warning and its variable
  reads as unset. Check the broker and peer URLs in your suite file when you upgrade.
- A peer URL that is not an absolute `http(s)` URL (`ARGUS_MASK_DARKROOM_URL`, `ARGUS_MASK_CURATOR_URL`,
  `ARGUS_MASK_OCR_URL`, or their suite-wide names) is now a configuration error when the editor starts, naming the
  variable. It used to surface when the step ran.
- `argus-mask plate --darkroom` no longer reads its default through the option's `envvar`; unset, it resolves as
  above (mask's variable, the suite's, then `http://localhost:8106`).
- `.env.example` drops `ARGUS_GPU_BROKER_FALLBACK` and `ARGUS_GPU_COORDINATOR`: with a broker, the URL and token
  are enough. Cortex still reads `ARGUS_GPU_COORDINATOR` from the environment as an override.

### Fixed

- **No redirect can switch a request off http(s)**: every service client (the server checks, TTS, darkroom,
  curator, asset packs, lam's portraits) opens URLs through `argus_mask.web`, whose opener has only the http(s)
  handlers, so a 30x to `ftp:` fails instead of being followed; a2f's model download and the asset scripts' openers
  hold only https. Proxies from the environment still apply, to http(s) only.
- The Broadcast page stops following a broadcast the editor answers 404 for (it restarted since), and frees Send,
  instead of polling it forever with Send off.
- The guided editor lets go of a preview's head and WebGL context once its build is left or its candidate is gone,
  so a long session no longer runs past the browser's limit on live contexts and blanks older previews.
- **Every urllib call allows only http(s)**, checked in the function that opens it or a helper beside it (the
  suite's `urllib-scheme-allowlist` rule): the editor's server checks, the TTS voices and clone calls, the curator,
  darkroom plates, record's consent and scene checks, and a2f's model download refuse `file:`, `ftp:` and the rest.
- A guided job's head copy is checked beside where it is served and renamed into place only if it matches, so a head
  that changed is never left there.
- a2f: a client that stops reading is dropped after 10 s per frame, so the flush waits only on the model and a stalled
  client no longer makes the server reload a healthy one.
- A consent revocation whose bin is on another filesystem leaves no half copy in the bin when the copy fails, and
  says the folder is only partly removed, and where the whole copy is, when the delete after it fails.
- lam: a darkroom stream event that is not UTF-8 is skipped like any broken event, instead of losing the record.
- **The guided editor keeps a build it has committed**: a failure after a build's record is renamed into place no
  longer rolls its files back under it, and holding a file for rollback never overwrites one already at the backup
  name.
- Speech, rest-fit and turns re-check the sha256 of the head they serve, so a head changed after its hash is refused
  rather than measured; a turns report that does not say its threshold is refused.
- **The release image's bases are pinned by digest** (in `Dockerfile`, checked by `tests/test_release_gates.py`):
  `python:3.15-slim` and the `uv` binary copied into the image (now 0.13.5) change only by a commit; dependabot
  proposes updates.
- A consent revocation reserves its name in the bin before moving there, so a revocation landing at the same moment
  never puts one folder inside the other.
- lam: a portrait download is checked against the image sha256 in darkroom's record (a body cut short with no
  Content-Length used to be kept as the PNG), and a generate stream that trickles on is given up after 30 minutes.
- `record` refuses a scene with a reason when the server's plate list holds a name that is not text, or no plates,
  instead of crashing.
- **A guided build survives a crash mid-write**: its record and work files are synced to disk before they are renamed
  into place, and their folder after, so a power loss cannot leave a completed build's record empty.
- The Audio2Face server retires its worker after any failure in the worker's stream (a frame too short to unpack,
  say), not only its death, and brings a fresh one up; before, the next client was handed a worker in an unknown state.
- `record`'s plate and consent checks read at most 1 MiB of the server's reply.
- Speech: a comma after an amount stays (`$20, then` keeps its pause).
- The Broadcast page takes a face's picture again once it is re-exported or reframed, instead of keeping the first
  for the life of the page. The guided page shows "overruled" only on a check the server lets be overruled, and a
  scene preview stops once another build is opened.
- Guided speech serves its reference face from a copy of that face alone, not the whole assets tree; turns are judged
  at the configured threshold, and a script that reports another is refused.
- lam: renders are rounded to the nearest level, not truncated; the refine record's `start_pull` is `final_pull`,
  which is what it measures; `portraits.py` keeps the record when a `[DONE]` or cut-short event follows it. The LAM
  images build their git dependencies from commits and import what `--no-deps` installs at build time.
- CI and suite workflows run with a read-only token.

- **A guided step that fails to keep its files never deletes the only copy of the one it replaced**: if a replaced
  file cannot be put back, it stays beside its place and the error names it, with the move that restores it.
- Turns measure the head they recorded: the copy served for measuring is hashed again, and a head changed meanwhile
  fails the job instead of being measured under the old record.
- The voice page's Make waits for what the chosen source must name (a generated voice's generator, a consenting
  speaker and the release's sha256), as the server would refuse without it.
- lam: the preflight says an embedding that is not mounted is missing, not wrong; the Gaussian refine refuses a
  NaN or infinite position or pixel instead of aiming a NaN camera or saving arbitrary pixels.
- **`record` refuses when the consent check fails TLS or answers in something other than HTTP**: an untrusted
  certificate or a non-HTTP reply used to count as "unreachable" and skip the check. A broken plate listing refuses
  the scene with a reason instead of crashing.
- **The release checks the image's `/health` version before pushing any tag**, so a broken build never replaces
  `latest` on GHCR. The image is built in two stages and no longer carries the source tree or its `.git` history.
- The demo deploy installs hashed, exact pins (`demo/requirements.txt`), and a tag pushed before its CI run is queued
  waits for that run instead of failing.
- A restyle that falls from synthetic to personal records the new darkroom record as its source, with its generator.
- A revoked consent folder is never moved inside an earlier one that shares its name and second.
- A LAM build whose watch fails for any reason halts its container and script; a non-numeric Audio2Face weight is a
  `DriverError`, so the stream ends cleanly. `lam/portraits.py` skips a seed whose image download fails and goes on.
- The a2f README and ADR 0008 state the real exposure (the Origin check is not access control) and the supported
  broker topologies.
- **`consent revoke` keeps a voice whose record names no TTS service** and reports it, instead of trashing the record
  while the clone may still be on the service. Delete that clone by hand, then the folder.
- **`record` refuses a 404 from the consent check unless it is the server's own "no face"**: a proxy, a wrong base path
  or a server without the route used to let a real person's face be recorded unchecked.
- **Mask refuses to start when the suite file sets `ARGUS_GPU_BROKER_TOKEN` on a line cortex skips** (an unclosed
  quote), naming the file and line, instead of running with no broker credential.
- A darkroom record id is escaped as one path segment, so an id from the guided page addresses only that record.
- Stopping a likeness job while it writes its result waits for the write and reports `done`, not `stopped` beside a
  stored result.
- The image's `latest` tag moves only for the newest final release: never for a pre-release or a fix tagged on an
  older line.
- **The hosted demo's production is a release tag** (`pages.yml`, by argus-ci's pages-deploy standard): a `v*` tag
  deploys mask.dragonhound.dev, and each `dev` commit that passed CI deploys staging
  (dev.argus-mask.pages.dev, noindex). Until now `dev` was production (0.3.0). A tag or a dispatch deploys only once
  CI has passed on that commit.
- `lam/portraits.py` reads a multi-line server-sent event whole, and a stream that ends with no record is an error
  with darkroom's reason, not an empty record. `lam/preflight.py` refuses an `.npy` whose header disagrees with its
  size before allocating anything.
- `compose.yaml` says the a2f server has no auth: publish it only where the broker's host alone can reach it.
- **The image runs as `mask` (uid 1000), not root.** The server only reads `/assets` (compose mounts it read-only) and
  the suite file (via `group_add` 8120), so a host whose assets directory is owned by uid 1000 needs nothing.
  Where the editor runs as another user, run the container as that user instead (`user: "<uid>:<gid>"` in a compose
  override; `group_add` still applies). `chown -R 1000:1000` on `ASSETS_DIR` suits only a host where nothing else
  writes there: it locks that editor out of its own files. Group access (mode `750`/`640` with a matching
  `group_add`) is not enough: consent records are written mode `600`, and the folders the editor saves or exports
  are mode `700`, so only their owner can read them. Do not make `ASSETS_DIR` world-readable (`chmod -R o+rX`),
  because it holds `.consent/`, `.trash/` and `.guided/` records.

- **A voice a service renamed is checked and revoked by the service's id.** A TTS service may give a voice its own id
  (echo's grok engine: xAI's) and list it by that. The record now keeps the `companion_id` `/clone-voice` answered
  with; a consented voice is found by it (so its consent check and disclosure label still apply when picked from the
  list), and Delete and `consent revoke` delete that id. Revoking by ours would have been a 404, read as "gone",
  leaving the person's voice on the service.

- **Actionable errors when the editor or server is down.** Every editor page reaches the editor through one helper
  (`page/reach.js`): when the editor does not answer, the page says so and how to start it, instead of the browser's
  "NetworkError when attempting to fetch resource". When the server does not answer, the editor's reason names
  `docker compose up -d` and `--server-url`.


- **Fixes that missed 0.1.0 and #148**, pushed after their PRs merged and redone against today's code:
  - An alias to a face the server does not list is no longer shown as cleared on the Broadcast page.
  - A pack's page link must be https on the MakeHuman community's site, as its thumbnails already must; a
    catalogue's `javascript:` or off-site link is dropped.
  - A splat archive is inspected under a lock: two scans at once no longer unpack it twice, or read the cache entry
    the other dropped (`KeyError`).
  - `Stage.load` resolves `false` when a later load supersedes it, and the editor stops there instead of naming the
    stale face.
  - Broadcast asks a voice service with no voices again every 15 s (XTTS while its model loads), keeping what was
    picked meanwhile; `GET /voices/all` gives an empty list a reason.
  - One `model_response`, shared by the server and the editor.
- **Guided heads.** A portrait's framing refusal from curator counts; one unreadable picture no longer blocks the
  others' text check; a refused portrait always ranks below one that was not; sharpness is measured signed (the
  threshold stays). Uploads to curator have a folder of their own per run (curator never overwrites, so a portrait
  checked again could be scored as it was before) and are deleted afterwards where curator allows it.
- **Guided restyle** checks consent again, refuses a source that changed while it waited, keeps the portrait it was
  made from, and leaves the source as it was when it fails.
- **Guided builds.** A build's files replace the earlier head's only with the result that the record takes; a cache
  that cannot be written never fails the head. Saving puts the earlier face back if the new one cannot be installed
  or served.
- Stopping a likeness, rest, turns or speech job ends everything it started (container, browser, server), and
  stopping portrait checks writes nothing more.
- **Guided page.** A second candidate can be added, the recorded backdrop is shown, pick previews have a size, and
  labels reach assistive technology.
- `lam/`: the tracker works in the job's own directory; the Gaussian refine (a spike) keeps the parameters its loss is of
  and never writes over the archive it reads.
- The hosted demo's docs are read from the commit they name, not the working tree.

## [0.4.0] - 2026-11-23

### Added

- **Zero-config argus-iris registration** (argus-cortex 0.15). `argus-mask serve` registers `gpu-tenant.yaml` with
  the GPU broker at startup (its lifespan, `argus_cortex.gpu.aregistered` around the live coordinator), keeps it
  registered, and sends `DELETE /tenants/argus-mask` on shutdown, so iris knows the `a2f` resident before the first
  stream. It never blocks startup and does nothing without a broker URL. The editor does not register.
- **Accessories spike** (#67): a committed procedural earpiece (`viewer/accessories/`) layers on a
  splat or mesh head bone via `?accessory=earpiece`. Splat heads use a post-Gaussian overlay (the
  vendored scene draws under the splats). Record poses match; img2threejs stays an optional authoring
  aid, not a runtime dependency — see `docs/accessories-spike.md`. No wire / manifest field yet.

- **Gaussian refine spike** (#173): `lam/refine_gaussians.py` optimises a packed head's
  `offset.ply` (colour → opacity/scale → small xyz, pull to LAM) in the LAM image;
  `lam/run_refine_spike.sh` and `lam/refine-spike.md` record photo L1 before/after on
  `splat-01`, `lam-s622` and `lam-c1022`. Frontal error drops; turns/speech not cleared,
  so no guided step and no default `FIT_REFINE` yet.

- **Guided must-never rows** (#178): CLAUDE.md names a check for each guided rule (save
  without `build.json`, refusal bypass, LoRA→`synthetic` / restyle raising kind,
  `not_checked` counting as passed, `lam-head` around darkroom). Extra tests pin
  ownership, save-after-refusal, required `not_checked`, and that source imports no
  GPU lease; the existing write/consent sweeps already cover the new routes.

- **Guided head builder docs** (#177): README step-by-step for `/guided.html` (what each
  step checks and refuses), `docs/synthetic-faces.md` points at the guided flow first
  (by-hand CLI kept), `lam/README.md` lists what the editor runs, `.env.example` names
  the LAM / FLAME / curator / OCR / eval settings.

- **A guided face's save and look-alike record** (#176, step 7 of #163, wire 1.9):
  `POST /guided/{id}/save` writes the picked head into the assets root with its
  measured limits, rest set, scene/shot, and `build.json` as the editor's ownership
  mark. `Provenance.lookalike` records who checked, when, how, and what was found;
  derived `demo_ready` is true only for a cleared face with that check. Without one
  a cleared face still saves, but is not offered for the demo. Companion:
  argus-cortex#201.

- **A guided face's background and shot** (#175, step 6 of #163): after pick,
  `POST /guided/{id}/scene` records the backdrop and splat shot (`close` / `wide`),
  scores the plate's floor behind the bust, and flags a bright floor as an advisory
  (garden's pale path; lake does not). Face-step overrule at `POST /guided/{id}/overrule`.
  The guided page previews the picked head over the chosen scene.

- **The guided head builder page and pick** (#174, step 5 of #163): `GET /guided.html`
  reads the build record only (every check, score, refusal and blocker), with panels
  for source / portrait / build / evals and a side-by-side pick. `POST /guided/{id}/pick`
  chooses a settled candidate; `POST .../candidates/{c}/overrule` overrules an advisory;
  `GET .../file/{path}` and `GET .../candidates/{c}/head.zip` serve artifacts the record
  names (for the page's Stage preview through look / motion / splat).

- **A guided face's age read** (#172, step 4 of #163): after a LAM build,
  `POST /guided/{id}/candidates/{candidate}/age` asks argus-curator `POST /faces` (MiVOLO) for the
  apparent age of the portrait-crop and of the head render, writes both and their difference, and
  flags when the head reads much older (≥ 7 years by default: #151's photograph heads ≈ +10,
  character heads did not). A likeness score, not the 18-or-over gate. Settings: `ARGUS_MASK_AGE_*`,
  `ARGUS_MASK_CURATOR_URL`.

- **A guided face's speech eval** (#171, step 4 of #163): after build and rest fit,
  `POST /guided/{id}/candidates/{candidate}/speech` plays the fixed `talk.json` take (no TTS), reads the
  lip gap per frame (MediaPipe), and scores closed-share / direction reversals / opening p95 against
  `splat-01` (or #161's after baseline). Flags a stutter or oversized mouth as advisories. Scoring in
  `argus_mask.speech_eval`; the editor job runs `lam/measure_speech.py`. Settings: `ARGUS_MASK_SPEECH_*`.

- **A guided face's turn checks and measured limits** (#170, step 4 of #163): after a LAM build,
  `POST /guided/{id}/candidates/{candidate}/turns` draws the contact-sheet poses (limits off), scores
  hairline/temple gaps, and writes measured `limits` (`yaw`, `pitch_up`, `pitch_down`) into the build
  record. Save (#176) copies them onto the face manifest. Calibrated so a weak head (like `splat-01`)
  gives out near 12° yaw / 7° back and a strong one (like `syn-w101`) holds ~20° / 8°. Scoring lives in
  `argus_mask.turns`; the editor job runs `lam/measure_turns.py` (playwright) or an injectable analyzer
  in tests. Settings: `ARGUS_MASK_TURNS_*`.

- **A guided face's portrait checks before any GPU time** (#168, step 2 of #163): `POST /guided/{id}/portrait`
  runs curator `face_source`, retina OCR (cortex `OcrClient`), and mask's own checks (framing, expression,
  lighting, temples, photograph advisory with a restyle hint). A required check that could not run is
  `not_checked` and blocks the build; advisories can be overruled. `GET /guided/{id}/portrait` returns the
  batch ranked by how the checks went. Settings: `ARGUS_MASK_CURATOR_URL`, `ARGUS_MASK_OCR_URL`,
  `ARGUS_MASK_PORTRAIT_*`.

- **A guided face's source portrait and provenance** (#167, step 1 of #163): four ways into the build record —
  generate a batch of seeds through darkroom (`POST /guided/{id}/source/generate`), pick a passed darkroom record
  (`POST .../source/pick`), upload with declared provenance (`POST .../source/upload`), or restyle a settled source
  image-to-image into a style template (`POST .../source/restyle`). Kind is computed from what was checked (a LoRA
  record is never `synthetic`; a restyle never raises the kind). Style templates and record checks live in
  `argus_mask.portraits` (what `lam/portraits.py` uses). No GPU lease around darkroom. Settings:
  `ARGUS_MASK_DARKROOM_URL`, `ARGUS_MASK_DARKROOM_POLICY`, `ARGUS_MASK_PORTRAIT_*`, `ARGUS_MASK_RESTYLE_DENOISE`.
  Create a build with `POST /guided`.

- **A guided face's likeness and rest set** (#169, step 4–5 of #163): after a LAM build, the editor scores the
  head against its portrait (`POST /guided/{id}/candidates/{candidate}/likeness`) and fits a rest set
  (`POST .../rest`), each as a job. Likeness runs `lam/likeness.py` in the LAM image on the two pictures the build
  keeps (portrait crop and head at the portrait's camera): colour per region, DINOv2 identity (Apache-2.0), lid
  aperture, lip fullness and landmark misfit — the scores that ranked character heads above photo heads on #151's
  set; detail did not and is not kept. Scores flag and rank; they do not refuse. Rest fit runs `lam/fit_rest.py`
  against a short-lived server serving the head, with smile ≥ 0.15 and lip-parting shapes capped. Settings:
  `ARGUS_MASK_DINOV2`, `ARGUS_MASK_LANDMARKER`, `ARGUS_MASK_LIKENESS_*`, `ARGUS_MASK_REST_*`.

- **A build record for a guided face** (#166, the first part of the guided head builder, #163):
  `<assets>/.guided/<id>/build.json` keeps each step's result (inputs and outputs by sha256, the models used, its
  checks with their reasons, its scores), and the editor serves it at `GET /guided` and `GET /guided/{id}` with
  each step's status and what stands in the way of the next. The record holds the flow's rules itself: a step is
  refused while one it needs is missing, refused, failed, not checked, stale or carries an advisory nobody
  overruled; only an advisory can be overruled, with its reason and time kept; and a result reads `stale` once an
  earlier step is run again and finds something else.
- **A guided face's LAM head is built by the editor** (#155, step 3 of #163):
  `POST /guided/{id}/candidates/{candidate}/build` runs `lam/make_heads.sh` on the portrait the build's record
  keeps, as a job (`GET /guided/{id}/jobs/{job}`, `POST .../stop`), one head at a time. It starts only once the
  portrait's checks are settled and 12 GB of host memory is free, kills LAM's container if free memory falls under
  2 GB, holds the `lam-head` GPU lease only while the pipeline runs, and keeps heads by portrait and pipeline, so
  the same portrait is not built twice. The result goes in the build record: the head (checked as the server
  checks a splat face), every part it depends on with its licence, the log's tail and the timings. Settings:
  `ARGUS_MASK_LAM_DIR`, `ARGUS_MASK_FLAME_OPEN` and the rest of `ARGUS_MASK_LAM_*` (README § Configuration).
  `make_heads.sh` takes `LAM_CONTAINER`, a name for LAM's container.
- **A fourth cleared splat head, `splat-04`** (#151), from a character-art portrait like `splat-02` and `splat-03`,
  with its rest set and a look-alike check. **Every demo clip is now on a splat head**: Hello on `splat-02`, How it
  works on `splat-03`, On a screen on `splat-04`, each with its own voice and resting as its lock says
  (`demo/make_clips.py`); the mesh full body is off the demo. `fetch_stock_head.py --no-rest` keeps
  `expressions.json` out of the demo's site.

- **A LAM head's rest set fitted to its portrait** (#151): `lam/fit_rest.py` scores the viewer's drawing of a head
  against its portrait with MediaPipe (features placed against the outline, how much iris the lids show, how full
  the lips are) and searches the rest set that matches best; `warm`'s closed lids were what hooded them. Portraits
  take a `--style` (`character`, `stylised`, `photo`, `semireal`): realistic character art survives LAM where a
  photograph comes out older. `FIT_SHAPE=1` also fits the head's FLAME shape (opt-in). See
  `docs/synthetic-faces.md § For a LAM head`.
- **Two more cleared splat heads, `splat-02` and `splat-03`** (#151): LAM heads from synthetic character-art
  portraits (FLUX.1 schnell, text prompt only, no LoRA), each with a look-alike check in its provenance, published to
  the `stock-heads` release. A lock may now carry the head's `rest` set: `scripts/fetch_stock_head.py` adds it to
  `assets/expressions.json` and chooses it for the head, and never replaces a set or a choice already there.

- **Broadcast shows each face's picture** (click to enlarge), and Saved faces has a Broadcast… button that opens
  the page with that face picked.
- **Broadcast remembers a voice per face**, and lists the voices typed before under "Used before", so a service
  that cannot list its speakers still gets a pick list.

- **A splat head stays inside what its portrait showed** (#152, #154). A LAM head smears when it turns to a side
  the portrait never showed, so a screen now eases every head turn towards a limit and never passes it: 20° of yaw,
  8° tipped back and 20° tipped forward by default. A face's manifest can set its own in `limits` (wire 1.7:
  `yaw`, `pitch_up`, `pitch_down`, and `jaw` for where the jaw cap sits); `splat-01` does. Takes are unchanged, and
  a mesh head turns as before. `?turn=0` switches the limit off.
- **LAM heads to a recipe** (#151): `docs/synthetic-faces.md § For a LAM head` (hair over the hairline and temples is
  what lets a head turn), `lam/portraits.py` (a batch of FLUX schnell portraits through argus-darkroom, refusing any
  record that did not pass or names a LoRA) and `lam/sheet.py` (a contact sheet of heads with their limits off).
- **A `lam-head` GPU lease** (`gpu.py`, `gpu-tenant.yaml`): batch, 10 GB, for building LAM heads; never held around
  darkroom, which leases for itself. `lam/Dockerfile.base` takes `--build-arg COMPILE_JOBS` (8 parallel CUDA
  compiles ran a shared host out of memory).
- **A splat head ends in a soft edge** (#153) in place of ragged wisps under the collarbone, over a plain colour
  and over a backdrop, and in recordings.

### Changed

- **argus-cortex `>=0.15,<0.16`** (was `>=0.14,<0.15`). `ARGUS_GPU_BROKER_URL` and `ARGUS_GPU_BROKER_TOKEN` are all
  the broker needs: the URL alone selects it (`live_coordinator()` follows cortex here), and the manifest is found at
  `/app/gpu-tenant.yaml`. `compose.yaml` no longer defaults `ARGUS_GPU_COORDINATOR` to `none` and drops
  `ARGUS_GPU_TENANT_MANIFEST`; `.env.example` likewise. Set `ARGUS_GPU_COORDINATOR=none` to ignore a broker URL.
- `gpu-tenant.yaml`: the `a2f` resident drops `base_url: http://morpheus:8110`. The broker places it on the node
  whose agent reports the `a2f` container (by name, else compose service) at the port it publishes.

- **A splat head's shot is chosen with its backdrop** (#151, wire 1.8: `FaceScene.shot`): close (head and
  shoulders) or wide (a floating head with room around it), in the editor's Saved faces beside the backdrop, kept in
  `scenes.json`, and `?shot=` on a screen. Unchosen, it is as before: close over a scene, wide on a plain background.
- **A rest set's lip-parting shapes rest only** (`motion.js`): `mouthUpperUp`, `mouthLowerDown` and `jawOpen` drop
  out while the face speaks, as the rest of its mouth halves. Held open under speech they fought every closure (a
  stutter on m, b, p) and widened every opening.
- **A splat head is drawn with a long lens** (#151): 23° from 1.6 m, as its portrait was taken, in place of 50° from
  0.7 m, which made a head read narrower, longer and older. The head fills the frame as before; a manifest with the
  old default takes the new one, and one that chose its own framing keeps it.

- **Face ids, pack ids, cache keys, asset folder, recording and splat folder names are checked by argus-cortex's
  `fs.safe_name`** (ai-code-auditor#60), each with its own pattern in place of safe_name's default, so every check
  is exactly as strict as before. `models.is_face_id` replaces the three module copies of the face id regex, and
  `models.is_safe_name` is the one place a pattern meets safe_name. `scripts/fetch_stock_head.py` keeps its own
  check: it is standard library only.

### Fixed

- **Voices are listed from agent-composer's rag-chat.** A TTS URL ending `/synthesise/pcm` was not taken for the
  `/synthesise` contract, so the editor never asked it for speakers. A named speaker (XTTS's studio speakers) is
  listed as `speaker:<name>`; listed bare, it was sent as a clone id.
- **A review that cannot be opened leaves the one still loading to finish** (Saved faces, `faces.js`). A click whose
  manifest was refused while another review's model was loading cancelled that review: its model reached the stage
  under the name, buttons and pickers of the review before, which saved a backdrop or rest set for that one.

## [0.3.0] - 2026-11-19

### Fixed

- **132 ai-code-auditor findings checked; 125 fixed or already fixed, 7 closed as not a bug.** Fixes that change
  what a caller sees:
  - A `RestSet`'s weights must be 0 to 1, as documented (the wire schema says so too).
  - `record` refuses when the consent check times out, rather than treating a slow server as an unreachable one.
  - A plate's darkroom record must report the negative prompt the request sent.
  - `bake` refuses a glTF primitive that isn't triangles, and mesh nodes that share a name.
  - Session and TTS URLs read their scheme in any case, and anything but http(s)/ws(s) is an error rather than
    plain `ws://`. A bad port is a `ClientError`, not a `ValueError`.
  - A pack install refuses to replace a file another writer created during the move (it hard-links into MPFB's
    data, so that directory needs hard-link support).

  Other fixes close leaked sockets and TTS replies, make cancelled voice candidates release the one-at-a-time slot,
  write plates, depth maps, consent revocations and `cameras.json` atomically, and fix races in the editor and demo
  pages. The demo clips are re-recorded at the new engine.
- **Id and name checks match the whole string** (argus-cortex's `fullmatch` codemod, ai-code-auditor#56). With
  `re.match`, an anchored check like `^[a-z0-9][a-z0-9_-]{0,63}$` also accepted the value followed by a newline,
  because `$` matches before a final `\n`. Face ids, pack ids, cache keys, recording names, library asset names, LAM
  head folders, expression names and `scripts/fetch_stock_head.py`'s face id now use `fullmatch`, so `"stock-01\n"`
  is refused like any other bad id.
- **A plate's depth map waits for a busy darkroom behind the GPU broker.** With the argus-iris broker
  (argus-darkroom#53), darkroom answers a full queue with `409 ... already queued or running`, not `already running`.
  `POST /depth/{id}` retried only the second, so a depth map failed the plate instead of waiting. Both are retried now;
  any other 409 (no stored image) is still an answer.

### Added

- **Docs in the hosted demo** (#123). mask.dragonhound.dev/docs/ is the README and `docs/*.md`, rendered at the
  deployed commit with a version header (version, commit, PyPI, GitHub), recorded in `docs/sources.json` with a
  sha256 per file. The build fails closed on an opsec hit, and on clips the engine has changed since. The demo page
  gets a Docs link and a "Made with" line from each clip's record, and unknown paths get a real 404. The demo now
  deploys from `dev`, not `main` (until 0.5.0, where a release tag became production and `dev` staging).
- **Hosted demo** (#118). `demo/`: a static page that replays recorded clips (a take and its audio) with the viewer's
  own modules, with pause, scrub, captions and what made each clip; `demo/make_clips.py` makes the clips (TTS as
  `say`, Audio2Face as `drive`), `make demo` builds the site, and `pages.yml` deploys it to mask.dragonhound.dev.
- **Gestures** (#62). A waist-up or full-body face talks with its hands: over some phrases one hand or both come up
  in front of the waist, palms open, and strong stressed syllables stroke them down, landing on the syllable. Which
  phrases and which hand follow the face's seed, so a take gestures the same way every time and `record` reproduces
  it. The engine puts each frame's speech cue on the wire for this: `Frame.cue` (a stress, a phrase start or end),
  only on the frames where one began.
- **Full-body stock heads** (#62). `stock-01` revision 6 and `stock-02` revision 3 wear boots (`shoes03`, CC0) and
  come with `full.glb` beside `head.glb` and `waist.glb` (on the `stock-heads` release; `fetch_stock_head.py`
  fetches all three). All three models are rebuilt, so no skin shows through the uniform.
- **Full body** (#62). A preset's `framings` may ask for `full`: the same character head to shoes, nothing cut, with
  twice the triangle budget. It must wear shoes: they are their own slot in the library and the editor (**Shoes**, and
  **Full body too** under Advanced), and a full-body preset without them is refused. Screens show it with
  `?framing=full` (and `record --framing full`): feet together from MakeHuman's A-pose, the soles flat, the same
  breathing and weight shifts as waist-up with the thighs taking back the hips' sway so the feet stay planted, and a
  soft contact shadow under the feet (no shadow map, so on every profile).

### Changed

- argus-cortex is pinned `>=0.9,<0.10` (was `>=0.7.0,<0.8`), so the suite's paved-road helpers (`fs`, `net`, `auth`,
  `limits`; ai-code-auditor#56) are available.
- **Skin under clothes is hidden by the recipe** (#62). Below the neck, skin a garment covers (cloth within 3 cm out
  along its normal) or pokes through (cloth within 12 mm in) is deleted: under the coverall the shins showed through
  at the knees. Every framing has fewer triangles for it.

- **Accessories** (#61). A preset's `accessories` adds small metallic pieces the recipe makes itself (CC0) and
  places on the dressed body: a `badge` on the chest, collar `pins`, an `earpiece` at the ear, each on the wearer's
  left or right, in a colour, riding on a bone (so the earpiece turns with the head and the badge breathes with the
  chest). The editor has an Accessories panel.
- **More triangles when asked for.** A preset's `max_triangles` (the editor's Triangle budget) now goes up to
  120,000; 45,000 stays the default and the weak-screen budget `inspect` warns about. Waist-up gets 1.5x, within
  the same ceiling. Garments are only thinned to fit whatever budget is set.
- **Garment colourways** (#61). A preset's `garment_colours` recolours a garment at build time: `tint` keeps the
  fabric's shading and detail, `solid` paints it one colour and so removes print the texture carries (logos, emblems).
  The editor's Clothes panel has a Colour row for the outfit worn.
- **Heavier garments fit the budget** (#61). Over the triangle budget, the recipe thins the clothes alone (Blender's
  Decimate, one ratio, never below 40%), carrying a garment's own shapes (a collar's `jawOpen`) over, so the community
  coverall and duty uniform build waist-up within 45,000 triangles.
- **Waist-up stock heads.** `stock-01` and `stock-02` come with a `waist.glb` beside the head (published on the
  `stock-heads` release, same revisions); a lock file lists each extra framing's url and size, and
  `fetch_stock_head.py` downloads and checks every model before writing any.
- **Relaxed arms for waist-up faces.** The arms no longer hang straight with flat hands: the elbows bend a little,
  the forearms turn the palms toward the thighs and the fingers curl. Each arm drifts by about a degree at the
  shoulder and elbow on its own slow period, so the two never move in step.
- **Life below the neck** (#62, step 2b). A waist-up figure breathes (chest and shoulders, a 4.4 s breath), shifts
  its weight slowly (pelvis and spine, two unrelated periods, the head kept level) and lets its chest follow a nod.
  Viewer-side (`rig.js` `BodyLife`), a function of the face's seed and the time: the posed frame's in a recording.
- **Waist-up framing** (#62, step 2a). A preset's `framings: ["waist"]` (the editor's Advanced → **Waist-up too**)
  builds the same face again from the hips up, arms and all, as `waist.glb` beside `head.glb`, with a camera from the
  build's extent; the manifest lists it under `framings` (wire contract 1.5) and the store checks it like the head.
  Screens show it with `?framing=waist` (arms posed down from the A-pose; the head still turns at the neck), and
  `record --framing waist` records it. Saved faces → Review has head / waist up buttons.
- **Rigged stock heads:** `stock-01` revision 5 and `stock-02` revision 2, built with the rigged recipe and
  published on the `stock-heads` release; `make head` and `fetch_stock_head.py` fetch them.
- **Rigged heads: the head turns at the neck** (#62, step 1). The recipe skins every head to MPFB's `game_engine`
  rig (53 bones): skin, body parts and clothes, with the face shapes unchanged. The viewer and the editor's
  previews turn a rigged head through `neck_01` and `head` (40/60, about world axes), so the shoulders stay put
  where the whole bust used to swing. A head without the bones turns whole, as before. About 0.3 MB more per head.
- **Backdrops behind splat faces.** A LAM head now shows `?scene=`, its own default and `record --scene`: the splat
  renderer draws the backdrop behind the head on the same canvas, so recordings stay frame-exact. Over a backdrop
  the camera moves in to a head-and-shoulders shot that ends above LAM's fade at the collarbone, so the head does
  not float. The editor's Saved faces previews it.
- **Plates: backdrops from a still image** (#55). `argus-mask plate generate` asks argus-darkroom for a picture
  under its SFW policy, then for darkroom's depth map of the same record (Depth Anything V2 Small), checks
  both against darkroom's sha256, and writes `background.json` with provenance (`PlateManifest`, wire contract
  1.4). `plate depth` adds the depth map to a plate made without one, and `plate check` checks one. The viewer's
  `scenes/plate.js` animates a plate with built-in effects: drift with parallax over the depth map, sway,
  dappled light, a light pulse, softness and exposure, all functions of the scene's time.
- **`?scene=garden`**: an overgrown glass conservatory, the first plate, from FLUX.1 schnell (Apache-2.0)
  through darkroom, with darkroom's depth map for parallax. `argus-mask record --scene garden` too.
- **Plates of your own, served from the assets** (#55). The server serves each plate in
  `<assets>/backgrounds/<name>/` that passes `plate check` (`GET /scenes`, `GET /scene/{name}/background.json`
  and its images, nothing else), and refuses the rest. `?scene=<name>` and `record --scene <name>` show it.
  `backgrounds` is a reserved face id.
- **A face's own backdrop** (#55). Saved faces → Review → Backdrop previews a scene behind the face and, for an
  exported face, keeps it in `<assets>/scenes.json`; it follows a rename and goes with a delete. Screens show it
  unless they ask for another (`?scene=`, or `?scene=none` for a plain background), and so does `record`
  (`--scene none` to leave it out). `GET /face/{id}/scene` (`FaceScene`).
- **`?scene=lake`**: an alpine lake at dusk, the third scene, a plate made with `argus-mask plate generate`
  through darkroom in one step (FLUX.1 schnell, Apache-2.0, with darkroom's depth map).
- **A recorded frame could be the one before** (#108). `pose()` resolved inside the draw, before the browser had
  presented it, so a screenshot taken at once could show the previous frame (an idle half-blink, the last pose).
  It now resolves two frames later, for meshes and splats. A new test records a real stock head twice (head and
  waist) and allows only the GPU's off-by-one blending of a few pixels; it runs where `assets/stock-01` exists.
- **Two recordings of a real face differed in about 10,000 pixels.** GTAO's denoiser drew its noise texture from
  `Math.random` on each page load, so the ambient occlusion around the eyes, mouth and collar changed between runs.
  It is seeded now; what remains is a few pixels of blended hair, off by one level, from the GPU.
- **The look finds a rigged head's parts.** three.js renames a mesh that shares its name with a bone (`head` →
  `head_1`), which lost the skin treatment; parts are now matched by the name in the file.
- **A splat face from `inspect` kept the wide shot over a backdrop.** `inspect` writes LAM's standard framing into the
  manifest, which counted as the face's own, so the close head-and-shoulders shot never applied. LAM's standard
  framing now counts as not set.
- **A splat face's review on Saved faces timed out** ("did not load in 20 s") when opened while the thumbnails
  were still loading: two splat renderers building at once stall each other, so the page's stages now take turns.
- **Two recordings of one take match at `high`** (#81). Film grain's noise followed the post chain's wall clock, so
  it depended on how long the browser took to draw. In record mode it now follows the posed frame's `t_ms`; live
  screens keep the clock. A test records one take twice in headless Chromium and compares the frames byte for byte.
- **The image reports the release's version** (#88). The 0.2.0 image said `0.2.1.dev0+g8e0618f5c.d20261114` at
  `/health`: `.dockerignore` left the tracked `.github/` out of the build context while keeping `.git`, so hatch-vcs
  saw a dirty tree. `.github/` is back in the context, the release passes the tag to the build as `VERSION`, and the
  release fails if the pushed image's `/health.version` is not the tag.

## [0.2.0] - 2026-11-14

### Added

- **Consented faces and voices** (#26, #83). A real person can be the avatar under a release written for this use:
  `docs/likeness-release.md` (a template for a lawyer to review), `docs/consented-faces.md` (the face capture
  protocol and reference images), `docs/voices.md` § A consenting speaker (the voice session) and `docs/consent.md`.
  - `argus-mask consent new` writes a consent record to `<assets>/.consent/<release_sha256>.json`. It holds the
    hashes of the release, the reference images and the reference recordings, never the documents, media or ID; the
    face, the voice and its deliveries; the uses `avatar`, `video`, `speech` and `training`; dates; and the
    revocation terms. `consent list` shows each record and whether it holds today.
  - `consent revoke` ends a release. Nothing under it is served or spoken from its effective day (a UTC day, as the
    record's dates are), its voices are deleted from the TTS services they were made on and moved to the trash, and
    its faces are moved to the trash. It can be re-run if a service was down.
  - A `consented` face is served only while its record covers it (`avatar`); `record` also needs `video`, which it
    asks of the new `GET /face/{id}/consent`. The Voices page makes a consented voice only with a record that covers
    the voice and its delivery. `say`, `POST /speak`, the Broadcast page and **Try** refuse one that the record no
    longer covers.
  - A face's subject and a voice's speaker must match the record's exactly, spaces at the ends aside.
  - The record and its checks (`ConsentRecord`, `consent_valid`, `consent_matches`) are argus-cortex's
    (`argus_cortex.consent`), shared with curator and darkroom. Mask adds its own rules for the records it writes:
    delivery names as the Voices page uses them (`warm`, not `Warm`), and length limits.
- **The disclosure label.** A consented face's provenance carries `disclosure`, and a stream in a consenting
  person's voice carries it in its header (`SourceHello.disclose`, set by `say` and Broadcast). The viewer shows it on
  every screen, kiosks and `?hud=0` included, and in every recording.
- **Generated faces say how:** `Provenance.generator` (the model, its sha256, the seed and the prompt), for
  `synthetic` and `personal` faces only; `inspect --generator … --generator-sha256 … --generator-seed … --prompt …`.
- **Backdrops** (part of #55). `?scene=ftl` draws stars streaking past at warp behind the face, tuned with
  `scene.speed`, `scene.density` and `scene.tint`, and `argus-mask record --scene ftl` records it. A scene is a
  procedural shader module (`viewer/scenes/`), drawn by `viewer/backdrop.js` into a half-float render target capped
  by the look's profile (480 px at 30 fps on `low`) and used as the scene's background, so depth of field softens
  it; it leans the rim lights toward its own light. In `record` its clock is each frame's `t_ms` (the viewer's
  `pose()` takes it as a fourth argument), so recordings of one take match. Flat tier and mesh faces only: `hld`
  stays black and a splat face refuses a scene. `docs/backgrounds.md` is the recipe for adding one.
- **Hair colour** (part of #59). A preset's `hair_colour` bakes a colour into the hair's texture at build time:
  `eumelanin` (brown to black) and `pheomelanin` (red to ginger), each 0 to 1, as in a physically based hair shader,
  plus an optional `dye` mixed over them by `dye_strength`. The texture keeps its own strand variation and its alpha.
  `parts` can add the brows and lashes. The editor has a Hair colour panel under the hair picker, with a swatch of the
  colour the build will bake. The model is `editor/hair_colour.py`, pure numpy: the recipe loads it by path and the
  tests import it, so both run the same code, and it is part of the build cache's key. Takes and the viewer are
  unchanged. Presets without `hair_colour` build as before.

### Changed

- Wire contract 1.3 (additive): `Provenance.generator` and `disclosure`, `SourceHello.disclose`,
  `StreamHeader.disclosure` (left out of a take when unset, so takes are unchanged), `ConsentVerdict`. Manifests and
  takes from 1.2 read as before.
- Requires argus-cortex `>=0.5.0,<0.6` (for `argus_cortex.consent`).

## [0.1.0] - 2026-11-13

### Added

- **Splat heads**: a LAM Gaussian-splat avatar (a `.zip`: `skin.glb`, `offset.ply`, `animation.glb`,
  `vertex_order.json`) is a face like any other: served (`GET /face/{id}/model`, and `/face/{id}/model/{file}` by its
  own name), shown by the viewer and the editor's Saved faces previews, driven by mask's frames, rest sets, idle life
  and lip budget (measured from the archive's `skin.glb`, with a jaw cap for the weak splat mouth: `?jaw=`), and
  recorded frame-exact by `record` and the Broadcast page. The manifest's model gains `format` (`gltf`, the default,
  or `lam-splat`); this takes the wire contract to 1.2, the version 0.1.0 ships, and older manifests read as before. The archive is checked in memory,
  never unpacked to disk: one folder of known members, size, count and compression-ratio caps, no path tricks or
  links, ARKit morph targets only. `inspect` takes a `.zip` (and `--write-manifest` for it, with the splat framing).
  The viewer draws one with Myned AI's gsplat-flame-avatar-renderer 1.4.0 (MIT) and JSZip 3.10.1 (MIT), vendored
  with three.js r187's `OrbitControls.js`; `window.__mask.renderer` says `splat` or `mesh`. LAM's weights (CC BY-NC
  4.0) and FLAME are non-commercial, so a LAM head is `personal`, never cleared. `display=hld` refuses a splat face
  for now.
- **Personal and cleared faces and voices** (#19). Provenance gains `personal` (your own use, anything lawful in
  private, such as a cartoon or a character LoRA; needs only a `source`) and `consented` (a real person or owned
  character under a release: `subject` and `release_sha256`). Every provenance carries a derived `cleared`: true for
  `stock`, `synthetic` and `consented`. `/faces`, the Saved faces page and the Broadcast page show it.
  `inspect --write-manifest` defaults to `personal`; `stock` and `synthetic` still need a licence. The Voices page has a
  **Personal use** source that records where the clips came from and is never cleared. This was wire contract 1.1;
  splat heads, above, then took it to 1.2 within the same release.
- **The face follows the voice** (#14, #15). A new `prosody.py` reads each frame's loudness and pitch from the audio
  and marks stressed syllables, phrase ends and phrase starts. In takes:
  - **Nods and brows.** The head nods on stressed syllables (up to about 2.5 degrees), settles with a small tilt at
    each phrase end (alternating sides), and the brows rise on emphasis, about once a phrase, added to the driver's own.
  - **Blinks in pauses.** Most blinks come just as a phrase ends; none starts while a word is sounding unless the last
    was more than 8 s ago. About 18 a minute, sometimes doubled.
  - **Saccades.** The eyes jump and hold for 0.2-0.6 s with a slight drift. A phrase start or a pause sometimes takes
    them away (to the side, or up, as people look away to think), and the head turns a little with them.
  - **Micro-motion.** Slow, small changes of brow tension, and of mouth tension while not speaking.

  It is all a function of the audio and the seed, so takes stay byte-identical. On five synthetic voices: 1.8 to 2.0
  stresses a second of speech, brows raised in 7-20% of frames, and every blink starting in a pause or between words.
  Analysis costs about 0.3% of real time.
- **Rest sets and idle life**: a face at rest shows a named baseline expression, `warm` by default (also `neutral`,
  `calm`, `bright`, `attentive`, and your own in the assets' `expressions.json`), chosen per face on Saved faces and
  served as `GET /face/{id}/rest`; a screen may override it (`?rest=`). While speaking, the set's brows, eyes and cheeks
  hold and its mouth weights go at half. At rest the face blinks (some doubled), glances with the head following,
  breathes, and shifts expression now and then (`?life=0` to `2`). Viewer-side only: takes are unchanged.
- **Lip budget**: the viewer measures how each mouth shape moves the gap between the lips, from the face's own mesh,
  and scales the lip-closing shapes so the lips never pass through each other (1 mm allowed for pressing), with
  `mouthShrugLower` and the rolls at 0.7. On ginger-3, lips overlapping by more than 3 mm went from 12% of frames to
  none, and the lower lip no longer rides up over the upper. Screens, `record` and the editor's previews alike.
- **Smooth playback between frames** (#13): screens and the editor's `speak` preview draw a cubic through the
  frames on either side instead of a straight line between two, so 30 fps motion has no corners (the speed jump at
  each frame, up to 0.44 of a weight per frame on Audio2Face output, is now none). Weights use a monotone cubic, so a
  mouth never overshoots a closure; the head turns as Catmull-Rom. The curve passes through every frame at its own
  time: lip timing is unchanged, and `record` (which renders at the frame times) shows exactly the frames, as before.
- **The editor's previews speak**: the `speak` pose (now the default) loops 12 s of real Audio2Face motion, with the
  lip budget, rest set and idle life a screen shows, instead of a sine-wave mouth; a `rest:` picker previews each set.

- **Named TTS speakers and delivery instructions**: a voice written `speaker:<name>` (`--voice`, `ARGUS_MASK_TTS_VOICE`,
  `/speak`'s `voice`) is sent as the service's own speaker, not as a clone, for services that name their speakers, such
  as Qwen3-TTS's CustomVoice (`speaker:Vivian`). `POST /speak` takes an optional `instruction`, how to say it, passed
  to a service that reads one; like the text, it is never logged.
- **Face aliases** (#41): a stable name for a face, such as `holly` for a persona, that the agent speaking and the
  kiosk showing it use for good while the face behind it is chosen in the editor (Saved faces → Aliases: add,
  repoint, remove, open on a screen). Kept in the assets' `aliases.json`, written by the editor and read by the server
  whenever it changes, so its read-only mount and no restart. Every route that names a face takes an alias; sources
  and screens meet on the name they use; `GET /aliases` and `/health`'s `aliases` list them, `/faces` is unchanged. A
  screen watching an alias that is repointed loads the new face on the next stream, whose header names the face
  itself. An alias never hides a face, points only at a served face and never at another alias; renaming a face
  carries its aliases, deleting one an alias points at is refused.
- **Record a broadcast from the Broadcast page**: a Record to file switch (frame size, look) for Say and Push. The
  recorder listens on the face first, the broadcast goes, then the clip renders and muxes, as `argus-mask record` does,
  into `ARGUS_MASK_RECORDINGS_DIR`; the page plays it, offers it to download and lists recent clips. `record` now
  tells its caller it is waiting only once its socket is open, and muxes off the event loop.
- **Face voices** (#37): the editor's **Voices** page checks reference clips for a cloned voice (speech length, sample
  rate, bandwidth, clipping, level, noise, edges, pauses, delivery, whether the transcript fits), each check with a
  verdict and what to change (`argus_mask.voice`, pure numpy); generates synthetic candidates from the TTS service's
  own speaker or a described voice, reading a script per delivery; makes the voice on the service (`/clone-voice`)
  with a `voice.json` record of where it came from (generated, your own, or a consenting speaker's under a release,
  by its sha256) in `ARGUS_MASK_VOICES_DIR`; refuses unsuitable clips and ids the service already has; tries a line
  in the browser. `docs/voices.md`: the reference, recording your own, synthetic voices, one voice per delivery.
- **`say` tidies speech** (#36, on by default, `--as-is` and the Broadcast page's Tidy speech turn it off): numbers,
  times, dates and symbols go as words (`speech.speakable`), a sentence of one to three words goes with the next, and
  each sentence is faded in and out and brought to the same speech level. Recordings through Miso had invented
  words for digits, one-word sentences far off in pitch, clicks at sentence ends, and 9 dB between sentences.
- **`POST /push` and `POST /speak`** on the server (#38), for agents: a WAV or raw PCM body (or text through the
  configured TTS) plays into a face exactly as a source does, paced, one source per face, behind the same guards;
  `require_screen=1` refuses when no screen can hear it. The server never sees text with `/push`.
- **External sound for house speakers** (#39): `?audio=external` (or `mute=1`) makes a viewer animate on the session's
  timeline without playing anything and without a tap; `?delay=<ms>` lines the lips up with a speaker system's
  buffer (Snapcast). `/health.screens` gains `sound: local | external`; an external screen is ready once connected.
  The On screen dialog sets both.
- **`say --context`** (#40, opt-in): each sentence goes to an HTTP TTS with the one before it, text and levelled
  audio, as Miso's `context` (voluptas#4); a service that refuses the field is asked again without it. Off by default:
  with a cloned voice on Miso, chaining the audio made pitch drift up and loudness sink over a briefing, where
  sentences sent alone held steady. The Broadcast page has it as an experimental checkbox.
- **Recording presets** (#35): 1080p, 720p and 480p, and the HLD portrait panel; an info tooltip on temperature.
- **Temperature on the Broadcast page**: a slider (0.1 to 1.5, Miso's range), left to the service's own value unless
  set; it goes as the request's `temperature` (`-p temperature=…`). Over Wyoming, `-p` fields other than the voice's
  now ride beside the text in the `synthesize` event, for a bridge to pass on, instead of being dropped.
- **Voices from an HTTP TTS**: for a `…/synthesise[/stream]` URL (Miso, agent-composer's TTS servers) the editor lists
  `GET …/speakers` and `GET …/clones`, named as the Wyoming bridge names them (`0`, `clone:<id>`), so the Broadcast
  page's voice picker works talking to Miso directly.
- **Broadcast page** in the editor: the server's faces with their readiness, and a form with every `say` option
  (voice listed from a Wyoming service, pause, seed, stream, TTS URL, `-p` fields) or a WAV to `push`, run through
  the CLI's own client with live progress, Stop, and the matching command line. `client.tts_voices()` asks a Wyoming
  service for its voices.
- **Editor to screen** (#28). On screen… in the editor and on Saved faces: checks the server lists the exported
  face (and says plainly when it does not), builds the viewer link at `ARGUS_MASK_VIEWER_URL` with display, quality,
  kiosk and background, to open, copy or scan as a QR code, shows whether screens are watching and can be heard,
  plays a test chime through the server's source socket, and gives the `say` command. The viewer shows **Tap to
  start** until its sound is unlocked and a brief **Ready** after, takes `kiosk=1`, and reports its state on its
  socket (`ViewerStatus`, in the wire schema); `/health` lists `screens` per face. The viewer's reconnect backoff
  now grows as it was meant to.
- **Stock heads republished**: `stock-01` revision 4 and `stock-02`'s first lock, both built by the recipe with the wet
  line and baked skin maps (about 10 MB each). `fetch_stock_head.py --id stock-02` fetches the second.
- **Recipe: wet line and skin maps** (#11, #9). A tear line along each lower lid (`wetline`, found by casting
  rays at the eye, moving with the lid under every shape key), and normal and roughness maps baked from the skin's
  colour map into the `.glb`. The viewer gives the wet line a fading glossy film and lays its generated pores over
  the baked maps.
- **Two-pass hair** (#12): an opaque core, then the fringe blended over it. On a 10 s recording, 26% less edge
  shimmer and 59% fewer edge pops than the cut-out; alpha to coverage alone managed 6%. The default in every profile.
- **Triangle budget 45k** (was 35k), while the weakest panels are not targets.
- **Viewer look** (`viewer/look.js`, issue #20 tier 1): a three-point light rig, image-based light and PBR Neutral
  tone mapping (#8); soft shadows from the key light (#8); physical skin with wrap lighting for subsurface scatter,
  sheen and a generated pore-scale detail map (#9); catch-lights from the eyes' cornea shell, which follow the
  gaze (#11); alpha-to-coverage hair edges (#12); and post-processing (GTAO, depth of field, bloom, grain, optional
  SMAA) in `low`, `medium` and `high` profiles with a URL switch per effect (#10). `record` renders with `high`
  (`--quality`). The editor's previews use the same look.
- **Triangle budget 35k** (was 30k): a dressed head (a uniform is ~5k triangles, MakeHuman's teeth 7k) ran just over it.
- **Editor: compare, undo, build cache.** A Before card beside the preview shows the previous build and what
  changed; the large view shows both side by side, posed together. Undo and redo step through the builds. Each
  build is cached by what it was made from (the preset without id and name, the recipe, the Blender), so a repeat
  copies in well under a second instead of running Blender: `GET /cache/{key}` serves an earlier build directly.
  `ARGUS_MASK_BUILD_CACHE` sets how many are kept (40).
- **The engine.** Audio in, animation frames out: a streaming resampler to 16 kHz, a driver, a seeded idle layer
  (blinks, gaze, head sway) and frames stamped on the audio timeline. The same audio, driver and seed give the same
  take file.
- **Drivers.** `energy` moves the mouth from loudness on the CPU, for tests and hosts with no NVIDIA card. `a2f` is
  the client of the Audio2Face server.
- **Faces.** A `.glb` with ARKit-named morph targets and a `manifest.json` with required provenance. A face with no
  provenance, a `curated` face, or one whose model no longer matches its sha256 is not served.
- **Server** (`argus-mask serve`, port 8109): `/health`, `/faces`, `/face/{id}`, `/face/{id}/model`, a source socket
  (one per face) and a viewer socket, both under the same origin rule as cortex's write guard.
- **Viewer**, bundled and served at `/`: three.js, lip sync on the page's own audio clock, the `flat` and `hld`
  display tiers.
- **CLI:** `inspect` (with `--write-manifest`), `drive`, `push`, `say`, `serve`, `schema`.
- **The stock head.** `src/argus_mask/editor/build_head.py` (was `scripts/build_stock_head.py`) builds a head with headless Blender and MPFB from a preset (CC0
  MakeHuman assets, adults only). The model is not in the repo: `scripts/fetch_stock_head.py` (`make head`) downloads
  it and checks it against `scripts/stock_heads/stock-01.lock.json`.
- Wire schema `schema/mask-wire.schema.json`.
- **Face editor** (`argus-mask editor`, port 8111): a page that builds heads from presets with headless Blender and
  MPFB, about ten seconds a build, with a posed preview. Ages 18 and up; every head wears an outfit. Skin, hair,
  clothes and a hat are picked from thumbnails;
  117 shape sliders (head, forehead, brow ridge, eyes, ears, cheeks, nose, mouth, chin, neck) over MakeHuman's CC0
  modelling targets, from `modifiers.json`, generated from MPFB's catalogue. Collapsible panels, a filter, a hover
  preview of each asset, a preview card that opens a large view, a spinner and timer while a build runs, and
  **Live update**, which builds a second after the last change. A build is a preview (`assets/.preview/`);
  **Export** puts it in `assets/<id>` and on `/faces`; **Download preset** saves the form and
  **Open preset…** loads one. A **Saved faces** page reviews, remixes, renames and deletes (to `assets/.trash/`) the
  faces the editor made, and reviews the others. It offers only assets an installed pack licenses, writes their
  licences into the face's provenance, replaces only faces it made, and is behind the write guards. Blender, MPFB and
  the asset packs are the user's to install; none ships.
- **A second stock preset**, `stock-02`: a female head, about 25, short brown hair, in the same crew uniform as
  `stock-01` (suits02 pack, CC0). Not published yet.
- **`argus-mask record`**: waits for the next session on a face and renders it to a video (MP4 or WebM), offline and
  frame-exact, in a headless browser, muxed with the session's audio; the take and WAV are written beside it. The
  viewer gets a `?record=1` mode posed from outside. Needs the `record` extra (playwright, imageio-ffmpeg).
- **The Audio2Face server** (`a2f/`): NVIDIA's Audio2Face-3D SDK behind the `a2f` driver's protocol, in its own
  Docker image. It downloads its model and builds a TensorRT engine for the host's card on first start, and holds
  about 0.5 GB of VRAM. `docker compose --profile a2f` runs it beside mask. The image is built locally, not published.

- The viewer's audio buffer is tunable (`?buffer=<ms>`, default 250).
- The stock head lock points at revision 2 of `stock-01`, with the mouth fixes.
- **Clothes.** A preset's `assets.clothes` lists garments; the body under them is removed and they are cut with the
  bust. `stock-01` revision 3 wears `thegreatengineer_galactic_warrior_uniform` from the MakeHuman community's
  suits02 pack (CC0): a high-collared crew tunic, since a bust in nothing looked undressed.

- **`say` speaks Wyoming** (`--tts-url wyoming://host:port`, `-p voice=…`), the protocol of Home Assistant's TTS
  servers and agent-composer's XTTS and Miso bridges, beside the HTTP PCM stream it already understood.
- `say` says it is waiting for the TTS service, and Ctrl-C stops the wait at once instead of hanging on the socket.
- **`say --voice`** and `ARGUS_MASK_TTS_VOICE`: the voice to ask the TTS service for, a stored clone's name or a
  speaker number, put in the field each kind of service expects.
- **`say --pause`**: the text goes to the TTS service one sentence at a time, with 300 ms of silence between
  sentences and 600 ms between paragraphs, so sentences no longer run into each other; `--pause 0` sends it whole.
- `say` pads the utterance with 150 ms of silence before and 300 ms after, so a waking output device does not eat the
  first syllable and the mouth closes before the stream ends.
- The viewer counts audio chunks that arrived while the browser had paused its audio clock (`__mask.audioDropped`) and
  asks for the clock back, so a clipped start can be told from a clipped reply.

### Fixed

- **A provenance says what it means** (#64). An unknown field is refused, not dropped in silence, and `licence` is
  read as `license` (a provenance with both, disagreeing, is refused). A `source` of only whitespace is refused like a
  missing one. A dumped record's `cleared` still reads back, and is recomputed.
- **A source that sends faster than real time is slowed, not cut off** (#2). The `a2f` driver lets up to 2 s of audio
  wait on frames, then holds the source until the model catches up; a burst of a 15 s clip used to end the stream with
  "fell more than 10s behind". A model that sends no frame for 10 s while the source is held still ends it.
- **The Audio2Face server reports a dead worker at once** (#4), not on the client's next message: a worker that crashed
  during a pause in speech left the face frozen with no error.
- **`POST /speak` in Docker**: `compose.yaml` passes `TTS_URL` and `TTS_VOICE` from `.env` to the server as
  `ARGUS_MASK_TTS_URL` and `ARGUS_MASK_TTS_VOICE`; without them `/speak` always answered `422`.
- A Broadcast recording that caught another source's session on the face is discarded, not kept as this broadcast's,
  and a failed or stopped render no longer leaves its frames behind (#35).
- `say` (without `--stream`), `/speak` and the Voices page's Try buffered a TTS reply without limit: they now refuse
  past 10 minutes of speech, saying to send less or stream (#3). The client pacing test has a wider margin (#5).
- `say --voice <name> -p speaker=<n>` against a Wyoming service dropped the voice name: a speaker now goes with the
  voice (Wyoming's `{name, speaker}`), and only a name in the request stands instead of `--voice`.
- **`say` no longer dumps a slow TTS model's speech all at once.** It fetches the whole utterance before claiming the
  face and plays it at the speed of speech (`--stream` keeps the old behaviour for a service faster than real time),
  and a source's pacing clock now starts at its first chunk rather than at connect.

- **Audio no longer runs ahead of the mouth with a slow driver.** Audio2Face answers about 0.3 s behind the audio it
  is given. The server now holds each audio chunk until frames reach its end. The stream ends only as #2 above says:
  when the model sends no frame for 10 s while audio waits on it.

[Unreleased]: https://github.com/smk762/argus-mask/compare/v0.8.0...HEAD
[0.8.0]: https://github.com/smk762/argus-mask/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/smk762/argus-mask/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/smk762/argus-mask/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/smk762/argus-mask/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/smk762/argus-mask/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/smk762/argus-mask/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/smk762/argus-mask/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/smk762/argus-mask/releases/tag/v0.1.0
