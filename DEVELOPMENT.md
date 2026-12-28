# MintTV Development Notes

Version 0.1.8 includes the macOS overlay fix. All three packages use the version in `pyproject.toml`.
Targets include Linux Mint 22.x Cinnamon and Windows x64. The Apple silicon build targets macOS 15+. See [Mac verification](docs/macos.md) for test coverage.
MintTV's own code is licensed under [GNU GPL version 3 only](LICENSE) (`GPL-3.0-only`).
The [grant](NOTICE) also covers the original MintTV code in the v0.1.8 source and packages.

## Phase status

| Phase | Result | Notes |
|---|---|---|
| 0. Verify live sources | Partial | Earlier regional playback checks are recorded in the 0.1.0 report. The 0.1.1 live checks cover CCTV-1, CCTV-13, Sichuan, Chengdu News and Hunan. Network stalls still occur. |
| 1. Fullscreen PySide6 + embedded mpv | Done | `QMainWindow` + native video container `wid` + libmpv `vo=gpu`; verified video, audio, fullscreen on X11. |
| 2. JSON channels, M3U import, multi-source failover | Done | Validation, sorting, gaps/wrap, M3U/M3U8 parsing, single-HLS detection, merge/replace/attach import, source priority and backup source failover. |
| 3. Keyboard actions, numeric input, history | Done | Qt key events -> internal `Action` -> controller; main row + numpad digits; 1.5s timer; history updated only after first frame. |
| 4. OSD, channel menu, focus, resolutions | Done | Transparent always-on-top Qt overlay; channel info / volume / numeric / menu / status / guide; scales from 1280×720 through 3840×2160. |
| 5. Settings persistence / recovery | Done | Atomic JSON writes, XDG paths, corrupt-file backup, volume, mute and last-channel restoration. Launch fullscreen. `Esc` cancels pending input, restores a fullscreen window or closes a normal window. `Ctrl+Q` and the native close button save and quit. |
| 6. Retries, timeouts, rapid switching, error handling | Done | Per-request ids, cancellable timers, load timeout, 2/5/10s retries, software-decoding fallback, stale callback rejection, startup fallback. |
| 7. Installer, tests, docs, handover | Done | `install.sh`, `run.sh`, `build-deb.sh`, desktop entry, automated tests, installation/architecture/troubleshooting/test report docs. |

## Building the Apple silicon disk image

Run `./build-macos.sh` on Linux Mint x86_64. Use `--offline` to reuse the verified
downloads. The builder compiles the arm64 launcher, bundles the Qt Multimedia
and WebKit adapters, signs the app ad hoc and checks the recovered HFS+ payload.
See [macOS packaging and checks](docs/macos.md) for dependencies, test boundaries,
installation and the native verification steps.

## Building the Linux Mint package

Run `./build-deb.sh` as a normal user. The builder stages a private runtime under
`/usr/lib/minttv` and creates `dist/minttv_<version>_amd64.deb`. Keep the version in
`pyproject.toml` and `minttv/__init__.py` in sync. When changing Qt or python-mpv,
update the wheel pins and hashes in `debian/requirements.txt`, the runtime file list in
`debian/build.py` and the system dependencies in `debian/control.in` together.

Use `/usr/bin/python3 tests/check_deb.py dist/minttv_0.1.8_amd64.deb` for a local unpacked
smoke test. Add `--live` to exercise both playback backends on a private X display.
This requires the system `python3-xlib` package.
Use `apt-get -s install ./dist/minttv_0.1.8_amd64.deb` to simulate dependency resolution.
The builder writes an adjacent `.deb.sha256` file. Run `sha256sum -c minttv_0.1.8_amd64.deb.sha256`
from the output directory to check a copy. The CLI command `minttv --playback-stats`
summarizes the last session without running Qt, starting network services or writing to disk.

## Key technical decisions

### Embedded video and OSD stacking

- Each native player is bound to a child window. A new stream uses
  `loadfile <url> replace`. `input-vo-keyboard=no`, `input-default-bindings=no`, `osc=no` keep
  keyboard input in Qt.
- On X11/Cinnamon the native mpv child window would cover ordinary Qt sibling widgets. Instead
  of relying on child-widget stacking, all OSD/menu drawing lives in a separate frameless,
  translucent, mouse-transparent, no-focus top-level `OsdOverlay` window
  (`WindowStaysOnTopHint`, `WindowTransparentForInput`, `WindowDoesNotAcceptFocus`).
- The fullscreen overlay follows `screen.geometry()` to avoid a 30 px vertical offset observed
  with always-on-top utility windows over a fullscreen Mutter window on X11.
- The outer Qt window hides the cursor on the active fullscreen player.
  Each private Xvfb runs with `-nocursor`. XFixes checks the desktop cursor while a
  solid test patch reveals any pointer embedded in the video.
- Each `CaptureThread` owns a separate X11 connection and a shared back buffer. It waits
  for the MIT-SHM reply before sending immutable bytes to the video widget. XGetImage
  handles fallback. The standby refresh timer is stopped. An arrow key primes the requested
  picture while the previous frame is still visible.
- The desktop launcher and Qt window use `assets/icons/minttv.svg`. The initial cover draws
  `assets/logo/minttv-logo.svg` until the first video reveal. There is no added splash timer.
  Keep the television paths and colours in sync across both standalone SVGs.
- `Esc` restores the normal window during fullscreen playback. Maximizing the window
  returns to fullscreen. Pressing `Esc` in the normal window saves settings and exits. In the menu, Up moves to the preceding row and Down to the next row. With the
  menu closed, Up selects a lower number and Down a higher number. PageUp and PageDown follow the same numbering.

### Controller / threading model

- All mpv callbacks run on python-mpv's event thread. `MPVPlayer` only updates guarded state
  and emits Qt signals (`playback_started`, `load_failed`, `end_of_file`,
  `buffering_changed`); Qt queues them to the GUI thread where `AppController` runs.
- Every load attempt gets a new monotonically increasing `request_id`. Signals/timers with a
  stale id are ignored. `start-file` / `end-file` `playlist_entry_id` filtering in
  `MPVPlayer` also drops events from a replaced file that arrive before the new `start-file`.
- All delays (load timeout, retry delays, numeric input, menu timeout) use a tiny `Clock`
  abstraction. Production uses `QtClock` (single-shot `QTimer`); tests use `FakeClock` and
  advance virtual time. This makes timeout/reconnect tests deterministic and fast.

### Switching and retry state machine

- States include idle, loading, native playback, official web playback and failure. Target channel is tracked separately from
  the last successfully played channel. History/current/previous/last-channel persistence are
  updated after native promotion or a verified official player becomes ready.
- For each source: initial attempt plus up to `reconnect_attempts` (3) retries with
  `retry_delays_ms` (2000/5000/10000). Any retry switches mpv `hwdec` to `no` (software
  fallback); the next source starts again with the configured `hardware_decoding`.
- After a source's retries are exhausted the next source is tried immediately. After all
  sources fail, state becomes `failed` and the persistent message
  “频道暂不可用，按 R 重试或按上下键换台” is shown.
- At first start (or when last/default fails), candidate order is: remembered last channel
  (when enabled), default channel, then playable channels in ascending order. User input
  cancels pending retries immediately.
- `R` cancels timers and restarts the current/target channel from source 1 without disturbing
  menu/numeric modes unless the channel actually changes.

### Channel model and import

- `ChannelManager` validates/sorts/dedups channels, selects enabled channels with direct sources or approved official pages, and implements gap-aware next/previous with wrap-around.
- Playlist parser detects HLS master/media manifests by `#EXT-X-*` tags before treating a file
  as a channel list. It supports `#EXTINF` attributes (`tvg-id`, `tvg-name`, `group-title`,
  `tvg-chno`), `#EXTGRP`, BOM, comments, and skips invalid URLs without dropping valid entries.
- Import copies channel objects (does not mutate in-memory caller lists), merges matching
  entries by CCTV number or normalized name/English aliases, dedupes URLs, and creates new
  channels with independent names/next free numbers. Single HLS without `--channel` gets an
  independent name such as “导入流 …”, never a catalog name like CCTV-1.
- `--replace` backs up the existing channels file before writing.
- Catalogue v4 filters 15 retired number/name pairs from older lists in memory. It fills the new regional
  slots while respecting occupied numbers, disabled entries and matching names or URLs.
  Satellite and Chengdu player controls require an approved page and matching station.

### Configuration, logging and failure handling

- Packaged defaults (`config/`) are copied to `~/.config/minttv/` only when a file is missing;
  repeated installs never overwrite user channels/settings. XDG config/state paths are
  respected.
- JSON is written atomically (same-directory temp file, `fsync`, `os.replace`, directory
  `fsync`). Corrupt settings/keybindings/channels are copied to `*.corrupt-<timestamp>` before
  defaults are restored. One bad channel entry never discards the rest.
- In the GUI, one worker commits independent settings snapshots. A new change
  supersedes any pending write. Shutdown waits for the last revision. The synchronous
  `ConfigStore` API remains available for CLI and non-GUI callers.
- Logs rotate at 1 MB (3 backups) under `$XDG_STATE_HOME/minttv/minttv.log`. `sanitize_url()`
  strips userinfo/query/hash and shortens long path tokens; `safe_text()`/`redact_tokens()` mask
  common token parameters before anything reaches the log. Uncaught exceptions go to the log
  via excepthook rather than the UI.

### UI details

- Theme baseline 1920×1080: Noto Sans CJK SC, menu 36 px, channel label 38 px (1.2× the 32 px general OSD size, rounded to the nearest pixel), numeric input 84 px
  (56 px minimum at small windows), menu panel left 30% dark translucent, white text, blue
  `#1976D2` highlight with slim scroll indicator. List auto-scrolls to keep selection visible.
- The channel label shows on selection. A precise timer restarts after reveal or `I`,
  defaulting to 15 seconds via `channel_info_timeout_ms`. The label shifts right of the menu
  and down if needed to avoid the numeric entry. Loading, buffering, errors and retries use the same font and baseline to its right. Pause, volume and numeric input keep their own positions and timers.
- The app accepts `--windowed` only for old launchers and always opens fullscreen. The default `F` toggle is retired. `Esc` dismisses pending input first. With no pending input, it restores the normal window from fullscreen or saves and closes from the normal window. Repeated key events from one hold are ignored. Maximize and title-bar double-click enter fullscreen without changing the playback request.
- Only channel navigation uses keyboard auto-repeat. `VolumeKeys` applies an immediate one-point change, waits 500 ms and then repeats every 250 ms until release, another command or loss of focus. The Qt window and the X11 Firefox fallback use the same timer logic.

## Tests

Run:

```bash
.venv/bin/python -m pytest -q
.venv/bin/python tests/desktop_controls.py --timed-osd
.venv/bin/python tests/desktop_controls.py --single-browser
.venv/bin/python tests/desktop_switch.py --fixture
.venv/bin/python tests/desktop_switch.py --fixture --benchmark
.venv/bin/python tests/desktop_switch.py --fixture --benchmark --pactl-delay-ms 60
.venv/bin/python tests/desktop_tearing.py
.venv/bin/python tests/desktop_tearing.py --fallback
.venv/bin/python tests/desktop_tearing.py --no-server-shm
.venv/bin/python tests/desktop_osd.py
.venv/bin/python tests/desktop_preload.py --limited
.venv/bin/python tests/desktop_browser_preload.py
```

Add `--deb dist/minttv_0.1.8_amd64.deb` to the switch benchmark or tearing check to test
the package without installing it. Pass the old 0.1.0 deb for the baseline. The tearing
check counts mixed frames in the old reader and requires zero with the new one.
The optional `--pactl-delay-ms 60` inserts 60 ms before each audio control command in the test player. It leaves the test monitor and system audio settings alone. Each warm switch checks for the selected tone at least 20 dB above the other two test tones.
The four-browser test requires idle CPU and spare memory to activate prediction.
For an offline two-hour 1080p stability run use
`.venv/bin/python tests/desktop_browser_soak.py --deb dist/minttv_0.1.8_amd64.deb --seconds 7200`.
It loops three local Firefox videos through the packaged player, checking the selected
picture once per second and audio, routing, process-tree RSS and proportional memory
every 30 seconds. It writes the measurements to `soak.csv` inside its printed temporary
directory. The separate `desktop_soak.py` script uses real stations.

To test installation and upgrades without changing system packages, use `/usr/bin/python3 tests/check_deb_upgrade.py dist/minttv_0.1.8_amd64.deb --previous dist/minttv_0.1.7_amd64.deb`. This needs `fakeroot` and uses temporary dpkg directories and the host’s installed dependency versions.

The desktop checks use an isolated X11 display and a private audio sink. The optional
`.venv/bin/python tests/desktop_controls.py --live` uses real broadcasts to test the
v2 upgrade, menu navigation, numeric selection, native maximize, title-bar double-click, minimize and restore, and exit via `Ctrl+Q`.
The package check with `--local` uses `xset` on its dedicated Xvfb display to test a held volume key with accelerated keyboard repeat on Firefox and with keyboard repeat disabled on mpv. It also holds `Esc` over the menu and pending digits, checks video alignment after windowed channel changes, and verifies exit via the title bar and two physical presses of `Esc`. The `--single-browser` fixture exercises the fallback without changing desktop dependencies or the user's accessibility bus.

Tests cover settings/logging/paths, channel validation/manager logic, playlist parsing and
import, keyboard mapping, controller state machine (startup, cycling, numeric input, menu,
history, retries/timeouts, stale callbacks, 50 rapid switches, persistence, menu and number input, quit), mocked MPVPlayer event ordering/redaction, OSD timers/painting/theme scaling
and MainWindow key forwarding/fullscreen geometry. Qt tests use the `offscreen` platform. See the [0.1.7 Esc and exit checks](docs/test-report-0.1.7.md), [0.1.6 window and upgrade checks](docs/test-report-0.1.6.md), [0.1.5 Windows frame handoff checks](docs/test-report-0.1.5.md), [0.1.4 CCTV-6 and channel migration checks](docs/test-report-0.1.4.md), [0.1.3 CCTV playback and upgrade checks](docs/test-report-0.1.3.md),
[0.1.2 controls and upgrade checks](docs/test-report-0.1.2.md) and [0.1.1 playback tests](docs/test-report.md).

## Known issues / limitations

- Official CCTV pages depend on Firefox, X11, accessibility controls, the audio server and live network conditions. Startup can take tens of seconds. The broadcaster can interrupt an individual programme. Some direct sources are HTTP. Review broadcaster terms before distribution.
- Some regional feeds have long startup delays or silent stretches. Input checks detect a missing track and a suspended browser input. They cannot reconstruct missing programme audio.
- The private display test does not verify a physical HDMI or speaker connection. See the [test report](docs/test-report.md) for playback duration and test scope.
- Only X11/Cinnamon was tested. Wayland embedding/stacking needs separate verification.
- Real remote control (G20S PRO BT) is out of scope for 0.1.7. Keyboard mapping is the base
  for adding raw key mappings later.
- No EPG, recording, local media, favorites or network radio yet (roadmap only).

## Licensing releases

Keep the [license text](LICENSE) and [grant](NOTICE) together in source archives and installers.
For each binary release, identify the exact source revision and provide the complete
corresponding source, including required build and installation scripts, in accordance
with section 6 of the GPL. Keep each bundled component's notices and provide
its source and build instructions wherever its license requires them.

The original v0.1.8 tag and installers predate the grant. Their hashes remain
unchanged. The [release notes](https://github.com/huangchieh/MintTV/releases/tag/v0.1.8)
link to the grant that supersedes the pending notices for MintTV's own code.

## Next steps

1. Verify the household network, GPU, HDMI output and recovery after physical link interruption.
2. Check official access for Sichuan and Chongqing satellite channels as services change.
3. Assess G20S PRO BT button values for v0.2.

## Regional catalog and updates

- The v6 catalog contains 39 entries, 11 with direct media URLs. It retires the previous default channel 26 without renumbering the lineup. Sichuan keeps number 20 and Chengdu keeps 33, 34 and 36–38. Removed stations no longer supply addresses for the updater. Legacy starter catalogs receive a read-only merge, preserving conflicting numbers, names and URLs. Explicit replacements remain independent.
- Batch import validates every list before saving. `--prefer-imported` controls source order. Background updates add provider-matched fallback addresses in memory. The remote catalogs cannot enable arbitrary new channels.
- Refreshing the official CCTV directory and the iptv-org stream catalog runs on a worker thread. The cache survives partial network failure. Successful checks have a 24-hour lifetime. The process keeps the environment proxy for GitHub, and adds explicit media hosts to the no-proxy list. `MINTTV_USE_SYSTEM_PROXY=1` opts out of these defaults.

## Mixed playback

- `PreloadPolicy` gives one shared budget to both backends. Start with the selected channel and both adjacent stations. If two steps in the same direction within 10 seconds outrun preloading, an additional station can be prepared while resources and playback are healthy. Stop predicting after 20 seconds or a direction change. Repeated stalls suspend competing loads. See the [architecture](docs/architecture.md#channel-switching) for thresholds and recovery.
- Stable selection starts background preparation after 160 ms. Repeated cold selections are coalesced for 90 ms. Previously loaded adjacent slots can promote immediately.
- Native slots have separate event generations. They keep decoding while muted. When an audio output disappears they allow 1.3 seconds for recovery, then try a backup if available. A prepared backup is reused when promoted. The stereo filter uses a bounded peak, a noise gate and a 0.14 RMS target.
- The official site runs in a temporary Firefox profile on an authenticated Xvfb display with its own window manager and accessibility bus. A browser can be retired without tearing down the display. A black frame, a suspended audio input or an unconfirmed fullscreen state blocks promotion.
- Browser audio uses a dedicated standby sink and independent stream restore groups. The mixer reads the actual output device index after a move and unmutes only after the selected input reaches the foreground device. Per-stream RMS measurements are discarded after use. A stalled selected player receives one restart per request.
- Test the three-channel switch path with `.venv/bin/python tests/desktop_switch.py --fixture`. Omit the flag to use live television. `tests/desktop_regional.py` measures real direct stations. `tests/desktop_soak.py` monitors motion and process tree memory over an extended session.
