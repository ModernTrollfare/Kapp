# Licensing

Copyright (C) 2026 Kapp contributors.

Except where a file or component carries a separate notice, Kapp's original
source code and documentation are licensed under the GNU General Public License,
version 3 or (at your option) any later version (`GPL-3.0-or-later`).

Kapp is free software: you can redistribute it and/or modify it under the terms
of the GNU General Public License as published by the Free Software Foundation,
either version 3 of the License, or (at your option) any later version.

Kapp is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
PURPOSE. See [LICENSE](LICENSE) for the full GNU General Public License.

## Third-party components

This grant applies to Kapp's own work. It does not replace the licenses of
third-party code, model weights, runtime packages, artwork or other resources.
Preserve their copyright notices, license texts and applicable conditions.
See [THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt).

The unmodified `UVR_MDXNET_KARA_2.onnx` and `UVR-MDX-NET-Inst_HQ_3.onnx`
weights are included in application installers under MIT, retaining the UVR
copyright notice and [MIT text](licenses/UVR-MIT.txt). Kapp's GPL license does
not replace their MIT terms. Model identities, hashes and upstream licensing
references are recorded in [the model manifest](packaging/model-manifest.json).

## Distributing a release

- Include LICENSE, this licensing overview, THIRD-PARTY-NOTICES.txt, the
  licenses directory and the model manifest with the installed application.
- Provide the complete corresponding source for the exact Kapp binary under
  GPL-3.0-or-later, including build/install scripts and changes. For GitHub
  releases, attach or clearly link the matching source archive beside the binary.
- Satisfy the separate source and notice obligations of the exact bundled
  GPL/LGPL dependencies, including FFmpeg and the official yt-dlp executable.
  A link to an unrelated upstream revision is not a substitute for matching source.
- Retain the patched mpegts.js source, its Apache-2.0 license and change notices.
- Check installed/downloaded runtime dependencies as well as installer contents.
  The macOS runtime lock includes a GPL FFmpeg package in addition to Kapp's
  separately built LGPL media executables.
- Preserve any applicable artwork and platform-redistributable terms. Selecting
  Kapp's license does not establish rights in unrelated third-party assets.

The Mac build handoff helper is a platform-specific developer convenience; its
filtered archive is not the complete source archive for a Windows release.
License/notice configuration does not by itself certify a binary release's full
dependency compliance. Existing binaries must be rebuilt or otherwise supplied
with all required notices and corresponding source before public distribution.

The packaging hooks now prepare a matching platform source archive and inspect
the packaged notices and code. Installed `compliance/SOURCE-ACCESS.txt` records
that archive's filename and SHA-256. Publish that exact archive beside its
installer, following [the manual release procedure](docs/building.md#preparing-a-release-and-its-corresponding-source).
The hooks stop on version/hash mismatches; they do not upload release files.
