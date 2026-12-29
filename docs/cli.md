# `argus-mask`

A talking face: audio in, animation frames out.

**Usage**:

```console
$ argus-mask [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `inspect`: Check a face against the model contract:...
* `drive`: Audio to a take file, offline.
* `push`: Play a WAV into a running server, in real...
* `say`: Speak text through a TTS service into a...
* `record`: Record the next session on a face as a...
* `serve`: Run the server: the faces, the two sockets...
* `editor`: Run the face editor: build heads from...
* `editor-ui`: Write the editor&#x27;s pages as a static site...
* `schema`: Emit the wire-contract JSON Schema...
* `consent`: Consent records for a real person&#x27;s face...
* `plate`: Plates: backdrops made from a still image...

## `argus-mask inspect`

Check a face against the model contract: which of the 52 ARKit shapes it has, and its size.

A LAM splat head (.zip) is checked without unpacking it: one folder of known members, sizes in bounds.

**Usage**:

```console
$ argus-mask inspect [OPTIONS] {face}
```

**Arguments**:

* `face <path>`: A face directory, a .glb file, or a LAM splat head&#x27;s .zip  [required]

**Options**:

* `--write-manifest`: Write manifest.json beside a .glb or .zip (needs the options below)
* `--id <str>`: The face&#x27;s id; default: its directory&#x27;s name
* `--name <str>`: Display name; default: the id
* `--kind <str>`: Provenance kind: personal (your own use, anything; the default), stock, synthetic or consented  [default: personal]
* `--source <str>`: Provenance: where the model came from
* `--license <str>`: Provenance: the model&#x27;s licence
* `--notes <str>`: Provenance: anything else worth recording
* `--subject <str>`: Provenance, consented: the person, as the release names them
* `--release-sha256 <str>`: Provenance, consented: sha256 of the signed release
* `--generator <str>`: Provenance, synthetic: the model that generated the face
* `--generator-sha256 <str>`: Provenance, synthetic: the model&#x27;s sha256
* `--generator-seed <int range>`: Provenance, synthetic: the seed  [x&gt;=0]
* `--prompt <str>`: Provenance, synthetic: the prompt
* `--distance <float>`: Framing: camera distance from the model&#x27;s origin, in metres (default 0.6; splat 0.7)
* `--height <float>`: Framing: camera height above the origin, in metres (default 0; splat 1.65)
* `--fov <float>`: Framing: vertical field of view, in degrees (default 30; splat 50)
* `--json`: Print the report as JSON
* `--help`: Show this message and exit.

## `argus-mask drive`

Audio to a take file, offline. The same audio, driver and seed give the same file.

**Usage**:

```console
$ argus-mask drive [OPTIONS] {audio}
```

**Arguments**:

* `audio <path>`: A WAV file  [required]

**Options**:

* `-o, --out <path>`: The take file to write (.ndjson)  [required]
* `--driver <str>`: energy or a2f; default: ARGUS_MASK_DRIVER
* `--fps <int>`: Frames per second; default: ARGUS_MASK_FPS (30)  [default: 0]
* `--seed <int>`: Seed of the idle layer (blinks, gaze, head sway)  [default: 0]
* `--face <str>`: Recorded in the take&#x27;s header
* `--help`: Show this message and exit.

## `argus-mask push`

Play a WAV into a running server, in real time.

**Usage**:

```console
$ argus-mask push [OPTIONS] {audio}
```

**Arguments**:

* `audio <path>`: A WAV file  [required]

**Options**:

* `--face <str>`: The face to animate  [required]
* `--url <str>`: The argus-mask server  [default: http://127.0.0.1:8109]
* `--seed <int>`: Seed of the idle layer  [default: 0]
* `--help`: Show this message and exit.

## `argus-mask say`

Speak text through a TTS service into a running server. The text goes to that service and nowhere else.

The text goes one sentence at a time with a pause between them (twice as long between paragraphs). The whole
utterance is fetched before it is played, so a slow TTS model delays the start but never stalls the face.
Numbers and times are sent as words, a very short sentence goes with the next, and each sentence is faded in
and out and brought to the same loudness; --as-is turns that off.

**Usage**:

```console
$ argus-mask say [OPTIONS] {text}
```

**Arguments**:

* `text <str>`: What to say  [required]

**Options**:

* `--face <str>`: The face to animate  [required]
* `--url <str>`: The argus-mask server  [default: http://127.0.0.1:8109]
* `--tts-url <str>`: The TTS stream endpoint; default: ARGUS_MASK_TTS_URL
* `--voice <str>`: The TTS voice: a clone&#x27;s name or a speaker number; default: ARGUS_MASK_TTS_VOICE
* `-p, --param <list[str]>`: Extra field for the TTS request, key=value (repeatable)
* `--seed <int>`: Seed of the idle layer  [default: 0]
* `--stream`: Forward audio as the TTS generates it (only for a service faster than real time)
* `--pause <int range>`: Silence between sentences in ms, each sentence its own request; 0 sends the text whole  [default: 300; x&gt;=0]
* `--context`: Send each sentence with the one before it as context (text and audio; an HTTP service like Miso takes it). Experimental: with a cloned voice it can make the tone drift rather than hold
* `--as-is`: Send the text as written and play the audio as it came: no numbers as words, no joined short sentences, no fades or levelling
* `--help`: Show this message and exit.

## `argus-mask record`

Record the next session on a face as a video, offline and frame-exact.

Waits on the face&#x27;s viewer socket; run `say` or `push` on that face meanwhile. Then renders every frame of the
session in a headless browser and muxes them with the audio, so the machine&#x27;s load never shows in the clip.
Needs argus-mask and `playwright install chromium-headless-shell`.

**Usage**:

```console
$ argus-mask record [OPTIONS]
```

**Options**:

* `--face <str>`: The face to record  [required]
* `--out <path>`: The clip (.mp4, or .webm); its take and WAV go beside it  [default: clip.mp4]
* `--url <str>`: The argus-mask server  [default: http://127.0.0.1:8109]
* `--width <int range>`: [default: 1280; x&gt;=16]
* `--height <int range>`: [default: 720; x&gt;=16]
* `--display <str>`: The viewer&#x27;s display tier: flat or hld  [default: flat]
* `--bg <str>`: Background colour, as the viewer takes it (e.g. &#x27;#202020&#x27;)
* `--scene <str>`: A backdrop behind the face, flat display only: ftl, garden, lake, a plate in the assets (GET /scenes), or none. Default: the face&#x27;s own
* `--framing <str>`: head, waist (from the hips up) or full (head to shoes), if the face has that model  [default: head]
* `--quality <str>`: The viewer&#x27;s look: low, medium or high (lighting, shadows, post)  [default: high]
* `--keep-frames`: Keep the rendered PNG frames beside the clip
* `--help`: Show this message and exit.

## `argus-mask serve`

Run the server: the faces, the two sockets and the viewer.

**Usage**:

```console
$ argus-mask serve [OPTIONS]
```

**Options**:

* `--host <str>`: Address to bind. Serving the LAN is a deliberate choice.  [default: 127.0.0.1]
* `--port <int>`: [default: 8109]
* `--assets-dir <path>`: Root of the faces; default: ARGUS_MASK_ASSETS_DIR
* `--help`: Show this message and exit.

## `argus-mask editor`

Run the face editor: build heads from presets with headless Blender and MPFB.

**Usage**:

```console
$ argus-mask editor [OPTIONS]
```

**Options**:

* `--host <str>`: Address to bind. A build starts Blender: keep it local.  [default: 127.0.0.1]
* `--port <int>`: [default: 8111]
* `--assets-dir <path>`: Root of the faces; default: ARGUS_MASK_ASSETS_DIR
* `--blender <str>`: The Blender binary; default: ARGUS_MASK_BLENDER or blender
* `--blender-user <path>`: Blender&#x27;s user directory with MPFB and its asset packs (BLENDER_USER_RESOURCES)
* `--server-url <str>`: The argus-mask server, for checks and tests; default: ARGUS_MASK_SERVER_URL or :8109
* `--viewer-url <str>`: The origin screens open the viewer at (a TLS proxy on a LAN); default: the server&#x27;s
* `--recordings-dir <path>`: Where the Broadcast page records clips; default: ARGUS_MASK_RECORDINGS_DIR or ./recordings
* `--voices-dir <path>`: Where the Voices page keeps checked clips and each voice&#x27;s record; default: ARGUS_MASK_VOICES_DIR or ./voices
* `--api-only`: Serve the API without the pages, for a UI served elsewhere (ARGUS_MASK_EDITOR_PAGES=0)
* `--help`: Show this message and exit.

## `argus-mask editor-ui`

Write the editor&#x27;s pages as a static site for another web server, working with the editor at --editor.

**Usage**:

```console
$ argus-mask editor-ui [OPTIONS] {out}
```

**Arguments**:

* `out <path>`: The directory to write: new, empty, or one this command wrote before  [required]

**Options**:

* `--editor <str>`: The editor&#x27;s address as a browser reaches it, e.g. https://host:8111  [required]
* `--help`: Show this message and exit.

## `argus-mask schema`

Emit the wire-contract JSON Schema consumers codegen against, and the editor&#x27;s HTTP API (OpenAPI).

**Usage**:

```console
$ argus-mask schema [OPTIONS]
```

**Options**:

* `-o, --output <path>`: Where to write the JSON Schema  [default: schema/mask-wire.schema.json]
* `--check`: Exit non-zero if a committed schema is stale (for CI)
* `--editor-api <path>`: Where to write the editor&#x27;s OpenAPI (default: schema/editor-api.openapi.json; skipped if only -o is given)
* `--help`: Show this message and exit.

## `argus-mask consent`

Consent records for a real person&#x27;s face or voice (docs/consent.md). A record holds hashes, never the release, the reference media or the ID.

**Usage**:

```console
$ argus-mask consent [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `new`: Write the consent record for a signed...
* `list`: Every consent record, whether it holds...
* `revoke`: Revoke a release: from its effective day...

### `argus-mask consent new`

Write the consent record for a signed release: what the person agreed to, bound by hashes.

**Usage**:

```console
$ argus-mask consent new [OPTIONS]
```

**Options**:

* `--release <path>`: The signed release (hashed here; never copied or kept)  [required]
* `--subject <str>`: The person, as the release names them  [required]
* `--collected-by <str>`: Who ran the signing session  [required]
* `--signed-on <str>`: When the release was signed, YYYY-MM-DD  [required]
* `--age-checked-by <str>`: Who checked the person&#x27;s age against ID  [required]
* `--use <list[str]>`: A use the release covers: avatar, video, speech, training (repeat)  [required]
* `--revocable / --not-revocable`: Whether the release can be revoked  [required]
* `--on-revoke <str>`: Recordings already made, on revocation: delete, or keep-labelled  [required]
* `--face`: The release covers the face
* `--voice`: The release covers the voice
* `--delivery <list[str]>`: A voice delivery the release covers (repeat)
* `--reference-image <list[Path]>`: A frontal reference image from the signing session (hashed; repeat)
* `--reference-recording <list[Path]>`: The reference clip read at the signing session (hashed; repeat)
* `--age-checked-on <str>`: When the age was checked; default: the signing day
* `--expires-on <str>`: The first day the release no longer holds; default: never
* `--notice-days <int range>`: The notice period for revocation, in days  [default: 0; x&gt;=0]
* `--exclusion <list[str]>`: An exclusion beyond the template&#x27;s list (repeat)
* `--media <list[str]>`: A medium the release names (repeat)
* `--territory <list[str]>`: A territory the release names (repeat)
* `--notes <str>`
* `--assets <path>`: The assets root; default: ARGUS_MASK_ASSETS_DIR
* `--help`: Show this message and exit.

### `argus-mask consent list`

Every consent record, whether it holds today, and the revoked voices still on a TTS service.

**Usage**:

```console
$ argus-mask consent list [OPTIONS]
```

**Options**:

* `--assets <path>`: The assets root; default: ARGUS_MASK_ASSETS_DIR
* `--voices <path>`: The voices directory; default: ARGUS_MASK_VOICES_DIR
* `--help`: Show this message and exit.

### `argus-mask consent revoke`

Revoke a release: from its effective day nothing under it is served or spoken; its voices are deleted from
the TTS services they were made on, and its voices and faces moved to the trash. Safe to run again.

**Usage**:

```console
$ argus-mask consent revoke [OPTIONS] {release}
```

**Arguments**:

* `release <str>`: The release&#x27;s sha256, or its first 8+ characters  [required]

**Options**:

* `--by <str>`: Who records the revocation  [required]
* `--requested-on <str>`: When it was asked for; default: today (UTC)
* `--effective-on <str>`: When it takes effect; default: the day it was asked for
* `--assets <path>`: The assets root; default: ARGUS_MASK_ASSETS_DIR
* `--voices <path>`: The voices directory; default: ARGUS_MASK_VOICES_DIR
* `--help`: Show this message and exit.

## `argus-mask plate`

Plates: backdrops made from a still image generated through argus-darkroom (docs/backgrounds.md).

**Usage**:

```console
$ argus-mask plate [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `generate`: Generate a plate through darkroom: the...
* `depth`: Add darkroom&#x27;s depth map of the plate&#x27;s...
* `check`: Check plates: the manifest, every file,...

### `argus-mask plate generate`

Generate a plate through darkroom: the picture, its depth map, and background.json with provenance.

**Usage**:

```console
$ argus-mask plate generate [OPTIONS] {directory}
```

**Arguments**:

* `directory <path>`: Where the plate goes; its name is the plate&#x27;s: &lt;assets&gt;/backgrounds/&lt;name&gt; for your own screens, src/argus_mask/viewer/scenes/&lt;name&gt; to ship one  [required]

**Options**:

* `--prompt <str>`: The setting, with no people, real places, brands or artists  [required]
* `--title <str>`: What the plate shows, in a few words  [required]
* `--checkpoint <str>`: [default: flux/flux1-schnell-fp8-e4m3fn.safetensors]
* `--license <str>`: The checkpoint&#x27;s output licence, if not a known one
* `--seed <int range>`: Default: a random one, recorded  [x&gt;=0]
* `--width <int range>`: [default: 1344; 64&lt;=x&lt;=4096]
* `--height <int range>`: [default: 768; 64&lt;=x&lt;=4096]
* `--steps <int range>`: [default: 4; x&gt;=1]
* `--cfg <float>`: [default: 1.0]
* `--guidance <float>`: [default: 3.5]
* `--sampler <str>`: [default: euler]
* `--scheduler <str>`: [default: simple]
* `--negative <str>`: For a checkpoint whose workflow takes one (FLUX&#x27;s do not)
* `--as-is`: Send the prompt as given, without &#x27;no people, no text, no logos&#x27;
* `--tint <str>`: The scene&#x27;s light, for the rim lights (#rrggbb)  [default: #ffffff]
* `--drift <float range>`: [default: 0.5; 0&lt;=x&lt;=1]
* `--sway <float range>`: [default: 0.0; 0&lt;=x&lt;=1]
* `--dapple <float range>`: [default: 0.0; 0&lt;=x&lt;=1]
* `--pulse <float range>`: [default: 0.0; 0&lt;=x&lt;=1]
* `--soft <float range>`: How far out of focus the plate is  [default: 0.4; 0&lt;=x&lt;=1]
* `--exposure <float range>`: [default: 0.8; 0.1&lt;=x&lt;=2]
* `--depth / --no-depth`: Ask darkroom for a depth map (needs its /depth route)  [default: depth]
* `--darkroom <str>`: argus-darkroom&#x27;s URL; default: ARGUS_MASK_DARKROOM_URL, then ARGUS_DARKROOM_URL, then http://localhost:8106
* `--help`: Show this message and exit.

### `argus-mask plate depth`

Add darkroom&#x27;s depth map of the plate&#x27;s record to a plate that has none.

**Usage**:

```console
$ argus-mask plate depth [OPTIONS] {directory}
```

**Arguments**:

* `directory <path>`: A darkroom plate made with --no-depth  [required]

**Options**:

* `--darkroom <str>`: argus-darkroom&#x27;s URL; default: ARGUS_MASK_DARKROOM_URL, then ARGUS_DARKROOM_URL, then http://localhost:8106
* `--help`: Show this message and exit.

### `argus-mask plate check`

Check plates: the manifest, every file, its size and sha256, and provenance.

**Usage**:

```console
$ argus-mask plate check [OPTIONS] {directories}...
```

**Arguments**:

* `directories... <list[Path]>`: Plate directories  [required]

**Options**:

* `--help`: Show this message and exit.
