# Mobile Control Contract

Kapp exposes its mobile portal only after the user opens the phone-pairing
dialog. Electron main owns the selected private-LAN listener, static mobile
assets, pairing sessions, command validation, and SSE fan-out. Python remains
bound to loopback and its control token is never shared with a phone.

## Pairing

- The QR URL uses `http://<private-ip>:<dynamic-port>/mobile/#pair=<secret>`.
- The multi-use secret rotates every two minutes while the dialog is open and
  is invalidated when the dialog closes.
- A successful claim creates an in-memory, app-lifetime session with an
  HttpOnly `SameSite=Strict` cookie and a matching CSRF cookie.
- Reclaiming from an already paired browser reuses its session.

## Commands And State

Phones submit allowlisted commands to `POST /mobile/api/commands`. Electron
main acknowledges accepted work with a command ID, routes it to the renderer,
and later returns `applied`, `noop`, or `rejected` through the originating
session's SSE connection.

The renderer is the sole playback-state authority. Desktop and mobile actions
use the same ordered renderer dispatcher. Meaningful state changes produce a
full `snapshot` event, while active playback produces a compact `clock` event
twice per second. Mobile clients interpolate progress locally and never poll
the Python backend.

## Security And Capacity

- The LAN API excludes shutdown, diagnostics, component updates, local paths,
  backend URLs, stream URLs, and launch tokens.
- Mutation requests require matching cookie and `X-Kapp-CSRF` values.
- Request bodies, command rates, queue resolution, and SSE buffers are bounded.
- Four concurrent phone sessions are the acceptance target. The gateway has no
  user-facing device cap and retains a protective ceiling of 64 SSE sockets.
- Private-LAN HTTP assumes a trusted local network. HTTPS and persistent device
  trust remain future work.
