# Kapp

Kapp is a local karaoke playback app with local ML vocal separation, video
playback, original/processed audio switching, a queue, and phone controls over
a trusted local network. Processing runs on the computer; online sources and
first-run runtime provisioning require network access.

[Explore Kapp](https://moderntrollfare.github.io/Kapp/) · [Windows alpha and matching source](https://github.com/ModernTrollfare/Kapp/releases/tag/v1.0.1)

The unsigned Windows x64 installer includes both vocal removal models.
Stay online during installation and first launch while Kapp sets up the
local runtime. Lyrics availability varies by track.

## Build from source

See the [build and model guide](docs/building.md) for prerequisites, model files,
Windows and macOS build instructions, Python development setup and local checks.

## Documentation

- [Build and model guide](docs/building.md)
- [Desktop controls](docs/control-ui.md)
- [Phone control contract](docs/mobile-control-contract.md)
- [User configuration](docs/user-configuration.md)

Use only media you are authorized to access and process. Kapp uses upstream
source resolver defaults and supports explicit deployment configuration.

## Licensing

Kapp's original source code and documentation are licensed under
**GNU GPL version 3 or later** (`GPL-3.0-or-later`). See [LICENSE](LICENSE)
and [licensing and release requirements](LICENSING.md).

Third-party components retain their own licenses; see
[third-party notices](THIRD-PARTY-NOTICES.txt) and
[model licensing and attribution](docs/building.md#model-attribution-and-terms).

Binary releases must include the applicable notices and provide corresponding
source where required. Kapp is provided without warranty, as described in LICENSE.
