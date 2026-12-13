# Building Kapp

Local build prerequisites, model inputs, platform build commands, runtime
setup and validation are maintained in this guide. All commands run from the
repository root, not from the `docs/` directory.

- [Prerequisites](#local-build-prerequisites)
- [Models and attribution](#models)
- [Windows build](#build-on-windows)
- [Direct macOS build](#build-directly-on-macos)
- [Python development environment](#optional-python-development-environment)
- [Local checks](#local-checks)
- [Windows runtime and release notes](#windows-runtime-and-release-notes)
- [macOS build and validation](#macos-build-and-validation-details)
- [Release licensing](#release-licensing)

## Local build prerequisites

Build on the operating system and architecture you intend to run: Windows x64
or Apple Silicon macOS. Intel Macs and Linux do not have a supported build
flow in this repository. Run all commands below from the repository root.

| Requirement | Windows | macOS |
| --- | --- | --- |
| Operating system | Windows 10 22H2 or Windows 11, x64 | macOS 13 or newer, Apple Silicon; use a native arm64 terminal |
| Source tools | Git for Windows | Git from Xcode Command Line Tools |
| JavaScript tools | Node.js 22.12 or newer, with npm on PATH | Native arm64 Node.js 22.12 or newer, with npm on PATH |
| Shell | Windows PowerShell 5.1 or PowerShell 7 | System Bash and standard Unix utilities |
| Native compiler/toolchain | MSYS2 at `C:\msys64`; setup below | Xcode Command Line Tools; setup below |
| Model inputs | Both ONNX files listed below | Both ONNX files listed below |
| Network | Access to GitHub/release assets, npm, MSYS2 mirrors and Microsoft's redistributable download | Access to GitHub/release assets and npm |

Use a writable checkout path without spaces for the native build scripts.
Allow disk space for npm dependencies, FFmpeg sources/build outputs, staged
components, the app, and the Python/ML runtime installed on first launch.
Build and first-run downloads are not offline workflows.

Electron, electron-builder and JavaScript libraries are installed from
`package-lock.json`; do not install them globally. The scripts build FFmpeg
and ffprobe and download/check the official yt-dlp binary. The existing
platform locks are build inputs: do not regenerate them for a normal build.

A separate Python, Conda or CUDA installation is not required to create the
app. On first launch, the built app downloads checksum-verified micromamba and
provisions Python 3.12 with the committed platform locks. That step also needs
access to conda-forge and `files.pythonhosted.org`. See the optional Python
development setup below if you want to run backend tests independently.

## Models

Before building, download both MIT-licensed model files into `models/` using
the URLs in the model manifest:

| Model file | Selection |
| --- | --- |
| `UVR-MDX-NET-Inst_HQ_3.onnx` | strong |
| `UVR_MDXNET_KARA_2.onnx` | standard |

Their upstream download URLs and expected SHA-256 values are recorded in
[`packaging/model-manifest.json`](../packaging/model-manifest.json). Compare each
file's hash with its matching manifest entry; the build requires both files,
not just the currently selected model. The weights are ignored by Git to keep the source repository small; this is
not a redistribution restriction. However,
both installers bundle them unchanged with the [UVR MIT notice](../licenses/UVR-MIT.txt).
End users do not need a separate model download; first launch still downloads
the Python runtime. See [model attribution and terms](#model-attribution-and-terms).

Windows verification:

```powershell
Get-FileHash models\UVR-MDX-NET-Inst_HQ_3.onnx -Algorithm SHA256
Get-FileHash models\UVR_MDXNET_KARA_2.onnx -Algorithm SHA256
```

macOS verification:

```bash
shasum -a 256 models/UVR-MDX-NET-Inst_HQ_3.onnx models/UVR_MDXNET_KARA_2.onnx
```

### Model attribution and terms

Credit: Ultimate Vocal Remover (UVR), Anjok07, aufr33 and the UVR developers;
MDX-Net architecture by KUIELab and Woosung Choi; python-audio-separator by
Andrew Beveridge and contributors.

Copyright (c) 2022 Ultimate Vocal Remover. Preserve the
[full MIT license](../licenses/UVR-MIT.txt) when redistributing these weights.
Kapp's GPL-3.0-or-later license applies to Kapp's own code, not as a replacement
for the model licenses.

Source-only archives may omit the ignored model binaries; developers retrieve
them using the manifest before building. Direct CLI development also needs
local model files.

### Model license basis

UVR's [README](https://github.com/Anjok07/ultimatevocalremovergui#license)
applies an MIT-and-credit statement to third-party use of its models. Its
[application notice](https://github.com/Anjok07/ultimatevocalremovergui/blob/master/gui_data/constants.py)
contains the UVR copyright, MIT text and a credit request covering models or code.
Both filenames appear in UVR's
[public catalog](https://github.com/TRvlvr/application_data/blob/main/filelists/download_checks.json).
Kapp applies that general model statement to these weights; it does not claim
that the authors issued a separate license confirmation for either weight file.

## Build on Windows

1. Install Git for Windows and Node.js/npm, then open PowerShell in the checkout.
2. Install MSYS2 at `C:\msys64`, or run the repository's checksum-verified
   bootstrap script below. Installing to that location may require elevation.
   If MSYS2 is already installed, keep its package database/toolchain updated
   using its normal update procedure before building.
3. Supply and verify the model files above.
4. Run:

```powershell
node --version
npm --version
git --version
.\packaging\bootstrap_msys2.ps1
npm ci
.\packaging\build_ffmpeg_msys2.ps1
.\packaging\build_windows.ps1
```

If PowerShell blocks local scripts, use an execution policy permitted by your
machine's policy; on a personally managed machine, a session-only setting is
`Set-ExecutionPolicy -Scope Process RemoteSigned`.

The FFmpeg build uses MSYS2's MINGW64 environment and installs these packages
through `pacman`: `make`, `git`, `diffutils`, `nasm`,
`mingw-w64-x86_64-gcc`, and `mingw-w64-x86_64-pkgconf`. For a nondefault MSYS2
location, pass `-MsysBash 'D:\msys64\usr\bin\bash.exe'` to
`build_ffmpeg_msys2.ps1`, using your actual path.

The final build stages FFmpeg/ffprobe, downloads yt-dlp and the pinned Microsoft
Visual C++ x64 Redistributable, verifies the native tools, and runs
electron-builder. The NSIS installer includes the redistributable; you do not
need Visual Studio C++ Build Tools for this build flow. If Microsoft's download
changes and checksum/version verification fails, the prerequisite manifest
must be reviewed and repinned; do not bypass verification.

Outputs:

- `dist/Kapp Setup <version>.exe`
- `dist/release-manifest.json`

Install the generated executable and launch Kapp. The installer is unsigned;
first launch installs the managed Python runtime. See
[Windows runtime and release notes](#windows-runtime-and-release-notes) for validation and limits.

## Build directly on macOS

Check out the repository on the Mac itself. No Windows machine or transferred
source archive is needed.

1. Install Apple's Command Line Tools, then wait for installation to complete:

   ```bash
   xcode-select --install
   ```

2. Install native arm64 Node.js 22.12 or newer with npm. Verify the local tools:

   ```bash
   uname -m
   xcode-select -p
   node --version
   node -p 'process.arch'
   npm --version
   git --version
   ```

   Both architecture checks should report `arm64`. The toolchain must provide
   `clang`, `make` and `xcrun`. The scripts also use the macOS-provided `bash`,
   `curl`, `codesign`, `ditto`, `sips`, `iconutil`, `file`, `otool`, `shasum`,
   `sysctl`, and standard shell utilities. Homebrew is not a build requirement.

3. Supply and verify the two model files, then build from the repository root:

   ```bash
   npm run package:mac
   ```

   This invokes `bash packaging/build_macos.sh`. It runs `npm ci`, generates
   the app icon, builds the pinned arm64 FFmpeg/ffprobe, downloads and verifies
   yt-dlp, checks native dependencies, builds Kapp, and applies an ad-hoc signature.

4. Launch the locally built application:

   ```bash
   open dist/mac-arm64/Kapp.app
   ```

   First launch provisions the managed Python runtime under
   `~/Library/Caches/Kapp/runtime`. A preinstalled Python or Conda environment
   is not needed. Kapp uses CoreML when available, with CPU fallback.

The build also writes `dist/Kapp-<version>-macOS-arm64.zip` and its `.sha256`
file. A paid Apple Developer account is not required for the local ad-hoc build.
The app is not notarized; downloaded copies may require approval through
**System Settings > Privacy & Security** after the first launch attempt.

## Optional Python development environment

For backend work and Python smoke tests, install native Miniforge/Conda for
your platform. Create the environment from the committed explicit lock, then
install the matching hash-locked Python wheels. Do not use the other platform's
lock or pass `environment.yml` directly to `conda env create`: that file is the
cross-platform input to the lock-generation tool, including platform selectors.

Windows, in a Conda-enabled PowerShell:

```powershell
conda create --name audio-separator --file packaging/locks/runtime-win-64.conda.lock --yes
conda run -n audio-separator python -m pip install --no-deps --require-hashes -r packaging/locks/runtime-win-64.pip.lock
```

Apple Silicon macOS, in a Conda-enabled shell:

```bash
conda create --name audio-separator --file packaging/locks/runtime-osx-arm64.conda.lock --yes
conda run -n audio-separator python -m pip install --no-deps --require-hashes -r packaging/locks/runtime-osx-arm64.pip.lock
```

The locks install Python 3.12, NumPy, SciPy, librosa, PyTorch/torchvision,
python-audio-separator, ONNX Runtime and their dependencies. Windows uses
ONNX Runtime DirectML; macOS uses ONNX Runtime with CoreML/CPU support.
Miniforge is also needed if you intentionally regenerate runtime locks using
`packaging/generate_locks.ps1` on Windows; that is a dependency-maintenance
operation, not a normal application build step.

## Local checks

After `npm ci`:

```text
npm run typecheck
npm run test:mobile-gateway
```

With the optional Python environment installed:

```text
conda run -n audio-separator python scripts/smoke_source_resolver.py
conda run -n audio-separator python scripts/smoke_app_config.py
conda run -n audio-separator python scripts/smoke_control_ui_offline.py
conda run -n audio-separator python scripts/generate_test_audio.py
```

See [test audio](../testAsset/README.md) for the generated fixture. These checks
are model-free; full playback tests require the models, native media tools and
authorized media. `npm run build` and `test:e2e` currently run syntax checks
only; the platform build commands above create the runnable application.

## Windows runtime and release notes

`packaging/environment.yml` is the shared dependency source for `win-64` and
`osx-arm64` runtimes. Each platform produces a unified audit lock, an explicit
conda URL lock, and a pip requirements lock containing direct wheel URLs and
SHA-256 hashes.

On first launch Electron downloads pinned micromamba 2.8.1-0 from its official
release, verifies SHA-256, installs the conda lock, and then invokes that
environment's pip with `--no-deps --require-hashes` for the wheel lock. The
runtime is installed under the Kapp-managed root. Windows defaults to
`%LOCALAPPDATA%\Kapp\runtime`. `KAPP_RUNTIME_ROOT` overrides this location.
The environment directory is keyed by the lock hash, and the package cache is
removed after successful import verification. Later launches reuse the verified
environment. First setup requires internet access and may take several minutes.

The FFmpeg verifier rejects GPL/nonfree configuration and missing AAC/MPEG-TS
features. The model manifest pins the bundled model SHA-256. yt-dlp is downloaded
from the reviewed nightly pinned in `packaging/release-sources.json`, checksum-verified, and launch tested
before staging.

### Windows release limits

- The public Windows x64 alpha installer is unsigned. Windows may show a publisher warning.
- First setup requires access to GitHub, conda-forge, and the pinned Python
  wheel URLs recorded in the lock.
- The installer itself must not exceed 1 GB.
- Windows compatibility is not certified until clean Windows 10 and Windows 11
  installation tests are completed.
- Kapp has no general automatic updater. The managed yt-dlp component checks
  its configured stable or nightly channel asynchronously after startup.


## macOS build and validation details

The build script performs these operations in order:

1. Validates the Mac architecture, OS, Xcode tools, Node, and Apple utilities.
2. Runs `npm ci` from the Electron lock.
3. Generates `assets/app-icon.icns` from the checked-in 1024px PNG.
4. Builds FFmpeg `n8.1.2` at commit
   `38b88335f99e76ed89ff3c93f877fdefce736c13` with a minimal LGPL arm64
   configuration, pthreads, and Secure Transport.
5. Downloads the official unpackaged `yt-dlp_macos.zip` onedir release,
   verifies it against `SHA2-256SUMS`, marks its launcher executable, and
   launch-tests it. The onedir build avoids PyInstaller's per-process onefile
   extraction delay.
6. Verifies architecture, FFmpeg capabilities, licensing flags, and native
   library portability.
7. Builds `Kapp.app`, applies an ad-hoc recursive signature, verifies the
   signature, and creates the release ZIP with `ditto`.

### macOS runtime and model cache

First launch provisions the hash-locked Python 3.12 runtime under
`~/Library/Caches/Kapp/runtime`. This avoids spaces in the native compiler
prefix while preferences and diagnostics remain in the normal Application
Support directory. Tester provisioning uses binary wheels only; Kapp excludes
the unused Demucs-only `diffq` source package. The official arm64
`onnxruntime==1.23.2` wheel contains both
`CoreMLExecutionProvider` and `CPUExecutionProvider`. Kapp prefers CoreML on
Mac using the MLProgram format and all available Apple compute units, with a
persistent compiled-model cache and CPU fallback if CoreML session creation or
warmup fails. Diagnostics report the registered session providers, provider
options, fallback reason, warmup latency, and per-window inference latency.
The cache is stored under `~/Library/Caches/Kapp/coreml`, not under
`Application Support`: ONNX Runtime 1.23.2 rejects whitespace in the generated
CoreML model path before compilation.
Kapp manages yt-dlp updates and rollback as complete onedir version folders;
the upstream archive's lack of self-update support does not affect Kapp's
component updater.

### macOS acceptance checklist

1. Build from a fresh checkout with the documented model inputs.
2. Confirm `file` reports arm64 for Kapp, FFmpeg, ffprobe, and yt-dlp.
3. Launch with Python, conda, FFmpeg, ffprobe, and yt-dlp absent from `PATH`.
4. Complete first provisioning and verify diagnostics report CoreML first and
   CPU second as active, with CoreML plus CPU available and no fallback error.
   Record first-launch and cached-relaunch warmup latency separately.
5. Play an authorized test video to natural EOF with video, cleaned
   audio, and original audio.
6. Exercise queue, automatic next, pause, skip, reload, lyrics, thumbnail,
   audio switching, and yt-dlp rollback.
7. Close Kapp while idle, provisioning, and playing. Confirm no Kapp backend,
   Python worker, FFmpeg, ffprobe, yt-dlp, FIFO, or temporary media remains.
8. Repeat launch from a quarantined downloaded ZIP and record the Privacy &
   Security approval behavior for the tested macOS version.

This build is not Developer ID signed or notarized and targets Apple Silicon only.

## Release licensing

Application builds include Kapp's GPL license, the model MIT notice, third-party
notices and the model manifest. Follow the
[release licensing requirements](../LICENSING.md#distributing-a-release) when
distributing binaries and their corresponding source.

### Preparing a release and its corresponding source

Packaging runs compliance hooks automatically. They check the staged model
hashes, FFmpeg source revision, Electron version and pinned yt-dlp executable.
They download the source archives in `packaging/release-sources.json`, verify
their SHA-256 values, and create:

- `dist/Kapp-<version>-win32-x64-sources.tar.gz`, or
  `dist/Kapp-<version>-darwin-arm64-sources.tar.gz`;
- its `.sha256` file;
- `dist/compliance-inspection-<platform>.json` after inspecting the app.

Source preparation also uses codeload.github.com, chromium.googlesource.com and
files.pythonhosted.org. Allow additional disk space for the cached archives.
Later builds reuse `packaging/downloads/sources/`; a cached checksum mismatch
fails the build. The system `tar` command is required (included with supported
Windows and macOS versions). Both models remain unchanged in the installer.

The archive includes Kapp's source/build scripts, the patched mpegts.js source,
dependency locks, exact standalone FFmpeg source, Electron source and its
Chromium FFmpeg revision, and yt-dlp source/build recipes plus the pinned Python
dependency source distributions. A manifest identifies every archive and its
checksum. The build uses a neutral FFmpeg installation prefix to keep local account paths out of the binaries and build flags.
Electron's complete upstream license notices are included with the installed app.

The Windows app is inspected before NSIS packaging. For a separate check:

```powershell
node packaging/release_compliance.cjs inspect win32-x64 dist/win-unpacked/resources
```

On macOS the build checks exact resources before signing, then verifies the
ad-hoc signature and records signature-related Mach-O changes in the external
inspection report. Installed manifest binary hashes describe the pre-signing
files. Complete the macOS acceptance checklist on an Apple Silicon Mac.

Manual publication procedure:

1. Build from the intended release checkout and retain its version. Do not use
   an older installer with a newly generated source archive.
2. Review the inspection report and run the platform installation/playback checks.
3. Create a GitHub Release and upload the installer/application ZIP, matching
   platform source archive, its checksum file and inspection report. Also upload
   `release-manifest.json` for Windows and the application ZIP checksum on macOS.
4. Put the source download link beside the binary download link, with no additional
   charge or access restriction. Mention FFmpeg's LGPL-2.1-or-later use and point
   to the source archive. Keep these files available for as long as the binary is
   offered. No paid CI service is needed.

Dependency updates are deliberate: repin the binary and all applicable source
archives/notices together, regenerate the artifacts, and re-run inspection.
The application may still fetch component updates directly from upstream after
installation; those downloads are separate from Kapp's pinned installer payload.
