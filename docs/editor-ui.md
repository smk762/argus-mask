# An editor UI on another origin

The face editor's API runs on a host with Blender, Docker and Playwright. Its pages are static files, so another web
server can serve them, and another repo can replace them. This page says what such a UI can rely on. Why it is built
this way: [ADR-0011](adr/0011-serve-the-editor-contract-to-a-ui-on-another-origin.md).

## Set it up

On the editor's host, in the service's environment file ([deploy/README.md](../deploy/README.md) says where it is):

```sh
ARGUS_MASK_EDITOR_TOKEN=            # openssl rand -hex 32
ARGUS_MASK_EDITOR_UI_ORIGINS=https://mask-editor.example.org
ARGUS_MASK_EDITOR_PAGES=0           # optional: serve the API without the bundled pages
```

Restart it (`systemctl --user restart argus-mask-editor`). Then write the pages and put the directory on any web server:

```sh
argus-mask editor-ui site --editor https://mask.example.org:8111
```

`--editor` is the editor's address as a browser reaches it. Run the command again after each argus-mask update.

The first change a page makes asks for the token, and the tab keeps it until it is closed.

**Use the same scheme for both.** A browser stops an `https` page from calling an `http` editor, except on localhost.
Put the editor behind the TLS proxy that serves the screens.

### Work on a UI locally

```sh
ARGUS_MASK_EDITOR_TOKEN=dev ARGUS_MASK_EDITOR_UI_ORIGINS=http://127.0.0.1:8200 argus-mask editor --api-only
argus-mask editor-ui site --editor http://127.0.0.1:8111
python3 -m http.server 8200 --bind 127.0.0.1 -d site
```

Open `http://127.0.0.1:8200`. `localhost` and `127.0.0.1` are different origins: list the one you open.

## Who may do what

| Request | No token set, on loopback | Token set |
|---|---|---|
| Any `GET` | allowed | allowed: reads never need the token |
| A change from the editor's own pages, or a script (no `Origin`) | allowed | needs the token |
| A change from an origin in `ARGUS_MASK_EDITOR_UI_ORIGINS` | refused (403) | needs the token |
| A change from any other site | refused (403) | refused (403), token or not |

- With no token set and `--host` not loopback, every change is refused (503) until you set one.
- Send the token as `Authorization: Bearer <token>`. A missing or wrong one gets a 401.
- `GET /health` answers `api_token_required`, so a UI knows whether to ask.
- Reads stay open so that `<img>`, `<audio>` and model loads work, which cannot send a header. **Anyone who can reach
  the port can read** faces, portraits and voice clips: keep the port on a network you trust.
- `ARGUS_MASK_READ_ONLY` refuses every change, with or without the token.

## The API

[`schema/editor-api.openapi.json`](../schema/editor-api.openapi.json) names every route, what it takes and what it
answers. `GET /health` gives its version as `wire.editor_api`. A new minor version adds; a new major version removes or
changes something. Generate a client from the file, and accept fields you do not know.

## The viewer's modules

The editor serves the code its previews draw with under `/viewer/`: `look.js`, `motion.js`, `splat.js`, the vendored
three.js and splat renderer, and the scenes. Import them from the editor; do not copy them. A preview then draws a face the way
that editor's screens do.

`GET /viewer/modules.json` is the list to rely on: its `version`, the `imports` an import map needs, and what each
module exports. The version follows the API's rule. Files answer `Cache-Control: no-cache`, so a browser asks again and
never mixes two versions.

```html
<script type="importmap">
{ "imports": {
  "three": "https://mask.example.org:8111/viewer/vendor/three.module.js",
  "three/examples/jsm/": "https://mask.example.org:8111/viewer/vendor/",
  "jszip": "https://mask.example.org:8111/viewer/vendor/jszip.js"
} }
</script>
<script type="module">
  import { Look } from 'https://mask.example.org:8111/viewer/look.js';
</script>
```

Take the real entries from `imports` and put the editor's `/viewer/` in place of each leading `./`. `viewer.js` is the
screen's own page, not a shared module, and is not in the list.
