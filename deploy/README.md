# Running the editor as a service

The server runs in compose ([compose.yaml](../compose.yaml)) and restarts with Docker. The face editor runs on the
host, beside it, because it uses the host's Blender, starts LAM builds with `docker run`, records with Playwright's
Chromium and writes the assets directory the server reads. Run it as a systemd user service so it starts at boot and
restarts if it stops:

```sh
mkdir -p ~/.config/systemd/user ~/.config/argus
cp deploy/argus-mask-editor.service ~/.config/systemd/user/
cp deploy/editor.env.example ~/.config/argus/mask-editor.env   # then set the addresses, Blender and TTS
systemctl --user daemon-reload
systemctl --user enable --now argus-mask-editor
loginctl enable-linger "$USER"                                  # once: start at boot, not at first login
```

| To | Run |
| --- | --- |
| See whether it is up | `systemctl --user status argus-mask-editor` |
| Follow its log | `journalctl --user -u argus-mask-editor -f` |
| Restart it after an update | `systemctl --user restart argus-mask-editor` |
| Stop it | `systemctl --user stop argus-mask-editor` |

The unit expects the checkout at `~/argus-mask` with its venv: `make install`, and
`uv sync --extra dev --extra server --extra cli --extra record` if Broadcast should record to a file. Edit
`WorkingDirectory` and `ExecStart` in the unit if the checkout is elsewhere.

To serve the pages from another web server, and to ask for a token on every change, see
[docs/editor-ui.md](../docs/editor-ui.md).

When a page says "The editor at … does not answer", the service has stopped or is restarting: check it with the
commands above. When it says "no argus-mask server answers", start the server: `docker compose up -d` in the
checkout.
