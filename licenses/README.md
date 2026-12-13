# Third-party license texts

These files retain third-party terms independently of Kapp's GPL-3.0-or-later
license. Copyright notices in the code remain intact.

| Files | Origin |
| --- | --- |
| UVR-MIT.txt | Ultimate Vocal Remover model notice; see the model manifest |
| mpegts-Apache-2.0.txt | xqq/mpegts.js v1.8.0 LICENSE |
| es6-promise-MIT.txt | es6-promise 4.2.8 LICENSE |
| events-MIT.txt | events 3.3.0 LICENSE |
| process-MIT.txt | process 0.11.10 LICENSE |
| webpack-MIT.txt | webpack v4.47.0 LICENSE, covering the embedded runtime |
| webworkify-MIT.txt | webworkify's upstream MIT notice, retained for attribution |
| webworkify-webpack-MIT.txt | MIT declared in xqq/webworkify-webpack at 24d1e719b4a6cac37a518b2bb10fe124527ef4ef; attribution plus standard MIT terms, not a claimed verbatim upstream license file |
| qrcode-MIT.txt | qrcode 1.5.4 license |
| dijkstrajs-NOTICE.txt | dijkstrajs 1.0.3 LICENSE.md, retained verbatim |
| dijkstrajs-MIT.txt | Standard MIT permission text accompanying dijkstrajs's upstream copyright and MIT declaration |
| FFmpeg-LGPL-2.1.txt | FFmpeg 38b88335f99e76ed89ff3c93f877fdefce736c13 COPYING.LGPLv2.1 |
| yt-dlp-Unlicense.txt | yt-dlp nightly 2026.10.29.232701 LICENSE |
| yt-dlp-THIRD-PARTY.txt | yt-dlp b77c9304e THIRD_PARTY_LICENSES.txt; preserves its platform-specific applicability notes |

The installed `compliance/` directory also contains the actual Electron
distribution's LICENSE and LICENSES.chromium.html, the release source archive
name/checksum, and inspection metadata. The unmodified Microsoft redistributable
retains its own embedded terms. `compliance/npm-licenses.txt` collects notices
for all installed runtime npm dependencies, including transitive dependencies.
Managed Python packages and micromamba are
downloaded from their upstream locations at first run, with their package
metadata; they are not included in Kapp's installer or source archive.

The generated source archive includes pinned dependencies and their build
instructions. See `packaging/release-sources.json` for URLs and checksums and
`docs/building.md` for the manual release procedure.
