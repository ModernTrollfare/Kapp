# Kapp modifications to mpegts.js

Upstream: xqq/mpegts.js 1.8.0, commit
`524ffedfe975fe1b4b59ec7a4531a9880a41d85b`.

Kapp changed the following files for multi-audio-track selection and local
stream/playback handling. Each file retains its upstream Apache-2.0 notice.

- `src/config.js`
- `src/core/media-info.js`
- `src/core/mse-controller.js`
- `src/core/transmuxer.js`
- `src/core/transmuxing-controller.js`
- `src/demux/pat-pmt-pes.ts`
- `src/demux/ts-demuxer.ts`
- `src/io/io-controller.js`
- `src/player/mse-player.ts`
- `src/player/player-engine-dedicated-thread.ts`
- `src/player/player-engine-main-thread.ts`
- `src/player/player-engine.ts`

The dependency lockfile is generated for Kapp's patched build.
The packaged `../1.8.0/mpegts.js` is the corresponding modified bundle.
Modification notices added 2026-11-16.

Embedded modules: es6-promise 4.2.8, events 3.3.0, process 0.11.10,
webworkify-webpack 2.1.5 (24d1e719b4a6cac37a518b2bb10fe124527ef4ef),
and the webpack 4.47.0 runtime. Full notices are in the top-level licenses directory.
