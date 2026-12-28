# MintTV Architecture (v0.1.8)

MintTV is a keyboard-driven TV player for Linux Mint Cinnamon (X11), Windows x64
and Apple silicon Macs running macOS 15 or later.
PySide6 provides the video window and OSD. Playback uses libmpv and either isolated
Firefox displays on Linux or embedded WebView2 views on Windows.
On macOS, Qt Multimedia uses FFmpeg for direct channels. Each official page runs
inside a WKWebView attached to its own native Qt child. WebKit and WebView2 share
the embedded player pool, frame acknowledgement, health checks and switch logic.

## Module boundaries

```text
main.py
  └─ minttv.application            CLI, config bootstrap, wiring, desktop entry, env check
       ├─ minttv.core.preload      Measured load, direction, cost and playback budget
       ├─ minttv.core.settings     XDG paths, validation, atomic JSON, corrupt backups
       ├─ minttv.core.logger       rotating log, URL/token sanitisation, excepthook
       ├─ minttv.channels
       │    ├─ channel.py          Channel model + URL/schema validation
       │    ├─ manager.py          JSON load, dedup/sort/lookup, gap-aware cycling, history
       │    ├─ bundled_streams.py   Provider-pinned fallback addresses and cache
       │    ├─ official_catalog.py  Approved CCTV links and metadata refresh
       │    ├─ regional_pages.py    Regional stations and their official player pages
       │    └─ playlist.py         M3U/M3U8 parser, HLS detection, catalog merge/import
       ├─ minttv.input
       │    ├─ actions.py          ActionType + Action(digit/page metadata)
       │    ├─ keyboard.py         Qt key event / config keybindings -> Action
       │    └─ volume_keys.py      Press, release and paced volume changes
       ├─ minttv.player
       │    ├─ base.py             QObject signals + backend interface
       │    ├─ rolling_player.py    Native slots and request generations
       │    ├─ mac_media.py         Qt Multimedia player and retained video frames
       │    ├─ mac_webkit.py        Nonpersistent WKWebView and media mute gate
       │    ├─ webview2.py          Embedded player pool and WebView2 adapter
       │    ├─ frame_capture.py     Private X11 snapshots and native transition stills
       │    ├─ preloaded_browser.py Private displays, health and promotion
       │    ├─ official_browser.py  Firefox lifecycle and verified fullscreen
       │    ├─ cctv_fullscreen.py   AT-SPI station, player and geometry checks
       │    ├─ browser_audio.py     Per-process routing and RMS meter
       │    └─ mpv_player.py       libmpv embedding, event filtering, controls, release
       ├─ minttv.controller        AppController state machine + signals
       └─ minttv.ui
            ├─ main_window.py     QMainWindow, video container, overlay sync, key forwarding
            ├─ osd.py             transparent top-level overlay (OSD/menu/guide painting)
            ├─ channel_menu.py    menu state model + painter
            └─ theme.py           Noto CJK font resolution, scaling, colours
```

Data flows in one direction: Qt key event -> `keyboard` -> `Action` -> `AppController` ->
controller signals -> `MainWindow`/`OsdOverlay`; player events flow back as Qt signals from
`MPVPlayer` to the controller on the GUI thread.

## Channel switching

One budget covers all native and browser routes. The controller normally assigns the selected channel and both adjacent tunable entries. It wraps at the ends, deduplicates small lists and briefly excludes confirmed failures from arrow navigation. Digits remain available. It holds the last rendered frame while a new selection loads. A cold selection in a rapid sequence waits 90 ms. From the third rapid selection onward, warm promotions wait 55 ms to avoid repeated audio moves while the viewer holds an arrow key. Each slot filters events by generation before the controller checks the foreground request ID. Backups and the official page can take over the same slot.

Two arrow steps in the same direction within 10 seconds qualify for prediction. Use the second station ahead only when the foreground has started, another playable station exists, and the viewer can benefit. Compare the step interval with the measured cost of that backend plus the 160 ms preparation delay. The cost is an exponentially weighted mean with a 40% weight on the latest sample, capped at 10 seconds. A recent miss on an adjacent station also qualifies. A reverse step starts a new run. A digit jump clears the run. Prediction expires after 20 seconds of inactivity.

Linux CPU deltas and MemAvailable are sampled once a second. A fourth stream requires CPU below 70%, available memory above 2 GiB and at least 20% of total memory. Missing or stale readings disable it. Drop notices or pressure remove prediction for at least 10 seconds. Continuing pressure restricts the pool to the requested station and the next one in the viewing direction. Severe overload lasting four seconds can remove all neighbours. Normal capacity returns after five healthy seconds. Logs include requested routes, key-to-ready delay, warm hits among completed user switches, predicted hits, CPU, available memory, foreground buffer time and cumulative drop estimates.

Neighbour preparation normally starts after 160 ms. Each backend limits cold background starts on the same host to two. The selected stream bypasses this limit. A cold foreground Yangshipin player gets priority over new neighbours on that service. Two cold Yangshipin neighbours start up to six seconds apart. An explicit selection always takes priority. The installed desktop browser profile and proxy settings are left alone.

The helper runs with the system Python and AT-SPI on the private display. It checks the Firefox process, document and expected player. Yangshipin also requires a matching selected station. For Chengdu, the helper follows the named link from the official homepage in the same tab, checks the resulting document URL and title, then activates the video fullscreen control. The homepage preview cannot keep playing in a second tab. Only approved regional pages from the packaged code are eligible. An imported media source retains priority.

CCTV-9 and CCTV-14 use the official `cctvjilu` and `cctvchild` routes. Catalogue validation maps older numeric aliases to those routes at both cache read and metadata refresh. The same number must match the route. The network catalogue only supplies CCTV website links. After merging, MintTV selects the packaged Yangshipin players for CCTV-1, CCTV-6 and CCTV-8. If the primary player fails or takes more than 18 seconds to start, the controller tries the corresponding CCTV website once under a new request ID. The active route stays in the tuning window during resource changes. A new tune or manual retry starts with the preferred player again. A visible CCTV notice about scheduling or mobile-only viewing prevents promotion. After a sustained audio loss on a previously ready CCTV page, Linux checks again without clicking a control. Explicit notices stop same-page retries and produce a channel status message.

Native playback uses one child window per libmpv instance. On departure a one-shot copy of that child keeps the old OSD out of the held frame. On warm promotion a decoded frame from mpv can replace the old picture immediately. It stays visible for 95 ms to keep the outgoing surface from briefly flashing through when X11 remaps a slow video. Without a preview, the regular 45 ms redraw timer applies. A request check prevents late previews from replacing newer choices. Promotion checks the decoded audio output and restores the global volume and mute choice. A missing track has a short grace period. An FFmpeg dynamic normalizer works before volume and mute.

A dedicated worker owns a separate Xlib connection for each embedded view. XShmGetImage fills a private System V segment (mode 0600) that is marked for deletion while attached. After the reply, immutable bytes become the Qt front buffer. A generation check discards replies after a retune. With no MIT-SHM, the worker uses XGetImage. Where available, DAMAGE events on the fullscreen window guard against reads during Firefox's tiled uploads. Only one capture request is outstanding. Standbys stop the 40 ms refresh after readiness. Promotion primes a fresh snapshot while the cover is painted.

Each official channel has its own X11 display, browser profile, accessibility bus and window manager. With a private accessibility bus, the Firefox process gets `GNOME_ACCESSIBILITY=1` to expose the player controls even when desktop accessibility is off. Every browser starts on a private sink. On leaving the foreground, the mixer requests mute immediately and holds the old route for two seconds. A quick return cancels that move. If the channel remains hidden, the muted input moves back to the private sink. The mixer coalesces volume and route changes, reuses the list of known sinks, and queries the default device again on promotion. A failed move invalidates the cached indices. An owned active input, verified video fullscreen and sampled picture are required before presentation. An acknowledged move is checked against the actual sink index before unmuting. When Firefox replaces an input, the mixer mutes the older one before unmuting the newer one. The browser meter samples half-second windows of the selected player’s stereo audio, with a +2.6 dB starting trim and bounded automatic gain.

A suspended browser input invalidates readiness. The active view retains its last frame and posts a buffering notice after 850 ms. On either backend buffering suppresses the optional prediction immediately. After three seconds only ready neighbours remain. At six seconds all background streams stop. After five seconds of stable playback neighbours normally resume. If another stall occurs within four seconds after a stall of at least 800 ms, give the foreground exclusive access for 20 seconds, then allow one neighbour for another 10 seconds. A user selection always takes priority. The selected player can reopen once after a sustained stall. A previously healthy neighbour can retry once before normal backoff.

When a suspended standby input resumes, the player requires active audio observations at least 400 ms apart before promoting it. Healthy slots and initial loads keep the usual fast path. During a foreground interruption, a mute change applies to the previously confirmed track on its verified output without making a paused track eligible for presentation.

Native slots use mpv's default buffering. A smaller cache trial used less
memory but did not pass the regional playback stability check.

## Player interface and event safety

`PlayerBase` exposes:

- `load(url, request_id)`, `stop()`, `release()`
- `set_volume(int)`, `set_muted(bool)`, `set_hardware_decoding(mode)`
- `set_paused(bool)`, `toggle_pause() -> bool | None`, `is_paused()`

and signals:

- `playback_started(request_id)`
- `load_failed(request_id, detail)`
- `end_of_file(request_id)`
- `buffering_changed(request_id, buffering)`

`MPVPlayer` runs one `mpv.MPV` with `wid`, `vo=gpu`, `idle=yes`, `keep-open=no`,
`input-default-bindings=no`, `input-vo-keyboard=no`, `osc=no`, `osd-level=0`. It registers
`start-file`, `end-file` and `playback-restart` callbacks plus a `paused-for-cache` property
observer. Callbacks run on mpv's event thread and only emit Qt signals; Qt queues delivery to
the controller's GUI thread.

Staleness is guarded at two levels:

1. `AppController` assigns a new monotonically increasing request id for every load attempt
   (new channel, retry, backup source, reload). Every signal and timeout checks the current id
   and ignores mismatches.
2. `MPVPlayer` ignores `end-file` events while a new load is awaiting `start-file`, and checks
   `playlist_entry_id` against the active file's entry id. Events emitted for a replaced file
   therefore cannot fail or steal the new channel. `start-file`/`END_FILE` state transitions
   also guard against duplicate `playback_started` emission (e.g. pause/unpause restarts).

`release()` stops playback and calls `mpv.terminate()` (joins the event thread), idempotently,
from the GUI thread during window close / `aboutToQuit`.

## Controller state machine

The controller tracks idle, loading, native playback, browser playback and failure.
Data: `target_channel` (being attempted), `manager.current_number` / `previous_number` (last
successful channel and zapping toggle history), `_source_index`, `_attempt`, `_had_success_for_target`.

Switching to a channel:

```text
_begin_switch(channel, startup_fallbacks?)
  cancel timers, clear numeric/menu and demote the previous player
  target = channel; source_index = 0; attempt = 0; state = loading
  prepare the selected channel and its neighbours
  show status, promote an existing player or load the selected source

_try_load_source()
  request_id = ++counter
  desired hwdec = settings.hardware_decoding, or "no" on retry attempts > 0
  arm the timeout before loading, since promotion can finish synchronously
  player.load(source[source_index], request_id)
```

Failure handling:

```text
_handle_source_failure(reason)
  if attempt < reconnect_attempts:
      delay = retry_delays_ms[min(attempt, len-1)]
      attempt += 1
      invalidate current request; schedule retry after delay
      status "播放中断/加载失败，<delay>后重试（attempt/attempts）…"
  elif next source exists:
      source_index += 1; attempt = 0; try next source immediately
      status "主源失败，正在尝试备用源…"
  elif an approved official page exists:
      request official playback
  else:
      _fail_target()
```

During startup, `_startup_fallbacks` keeps remaining candidate channel numbers (last →
default → playable channels ascending). Failure of all sources for a startup candidate tries
the next candidate silently; once all candidates fail, `state=failed` and the persistent
message “频道暂不可用，按 R 重试或按上下键换台” is emitted. For manual switches no automatic
channel change happens.

On `playback_started(request_id)` matching the active request:

- cancel load/retry timers, `attempt = 0`, `state = playing`, paused/buffering reset;
- if this is the first success for the target: `manager.commit_success(channel)` (sets current
  and previous), update `settings.last_channel` when `remember_channel` and persist atomically,
  emit `channel_activated`;
- clear persistent status; emit `playback_state_changed("playing")`.

`end_of_file` while playing enters the same failure/retry path and shows “播放中断，2 秒后重试
（1/3）…”. Brief buffering shows “缓冲中…”. A sustained cache stall on an unpaused
native player starts recovery after the configured load timeout. On `failed`, `R`
restarts the target from source 1.

## Input modes and precedence

`keyboard.key_event_to_action()` maps Qt key codes/modifiers using `keybindings.json`:

- digits 0–9 (main row and keypad) always produce `Action(DIGIT, n)` (Shift+symbol is not a
  digit; KeypadModifier is ignored); `Esc` and `Ctrl+Q` map to `ESCAPE` and `QUIT` respectively even if bindings were
  edited;
- `PageUp`/`PageDown` produce `channel_previous`/`channel_next` with `page=True` so the
  controller can distinguish them from `Up`/`Down` inside the menu.

The controller tracks number entry in `numeric_digits` and menu visibility in `menu_open`.

- `Esc` clears pending digits, cancels the number timer and closes the menu if either is active. Otherwise it emits `escape_requested`. The main window uses its current state. Fullscreen and a pending maximize return to normal bounds without stopping playback. In a normal window, `Esc` calls `close()` and follows the same save and shutdown path as the title-bar button. There is no double-tap deadline. `Ctrl+Q` emits `quit_requested` in any mode.
- Digits: append (max 4), show top-right, restart numeric timeout; any handled key while menu
  is open restarts the 10s menu timer.
- `Confirm`: digits present → commit number (closes menu first); else menu open → play
  highlighted playable channel; else open menu positioned at current channel. Invalid number
  keeps current playback and reports the requested number, e.g. “39 台不存在” or “39 台暂不可用”.
- In the menu, `Up` moves to the preceding row and `Down` to the following row, with wrapping.
  During viewing, `Down` goes to a higher channel number and `Up` to a lower one.
  The loader migrates old factory pairs in memory. Version 2 profiles can explicitly reverse them.
- `PageUp`/`PageDown`: clear numeric, close menu, cycle playable channels.
- `Backspace`: numeric digits present → delete last digit; else close menu and switch to
  previous successful channel (zapping toggle; only updated after success).
- `R`: cancel timers, restart target/current from source 1; menu/numeric state retained.
- `M`, `Space`, `I` and the volume keys work in all modes. Volume is clamped to 0–100. Adjusting the volume while muted restores audio.
- `VolumeKeys` emits one action immediately. Its single-shot Qt timer waits 500 ms and then repeats every 250 ms. A release, another command, loss of focus, minimization or closing stops the timer. The Qt handler ignores native volume repeats and the X11 fallback filters synthetic release/press pairs. Channel keys still use the system repeat rate.
- `Space` on mpv toggles the `pause` property (live network streams stay buffered while
  paused).

Menu state: `manager.playable_channels()` in ascending order, selection wraps, `scroll_offset`
is clamped during painting to keep the highlighted row visible (`ChannelMenuState.ensure_visible`).

## Windows channel switching

The outgoing video stays under the live channel label. Only startup needs the logo. A direct channel leaves its final buffer in a shared native Qt `VideoDisplay`. Each decoder detaches before going to standby or being recycled. The next decoder renders into its own buffer and publishes the image before signalling playback and opening its audio gate. A cancellable zero-interval timer lets pending key events replace a selection before it reaches the display.

For official channels the WebView2 controller mutes and pauses the outgoing video in place. The poll loop skips the held page so that it stays paused. A new page is mapped under the outgoing surface and stays muted until a [video frame callback](https://developer.mozilla.org/en-US/docs/Web/API/HTMLVideoElement/requestVideoFrameCallback) confirms a frame for this selection. Older engines check time progression after a browser repaint. A stale request cannot raise a window or enable audio. The 16 ms poll is limited to the handoff. A missing frame acknowledgement triggers normal failure handling after eight seconds. On success, a retained neighbour resumes hidden and muted, while a page outside the preload window closes. Switching back or exiting releases the hold.

## UI and X11 overlay

When private displays or the standby sink are unavailable, the single Firefox
player uses the same video container. On X11 the player verifies the Firefox
process ID before reparenting its window. Page fullscreen applies to the child.
The native host handles sizing, window state and the cursor. No other desktop
windows are attached. Official channels have no background slots in this mode.

`MainWindow`:

- central native `QWidget` video container (black background) whose `winId()` is passed to mpv;
- key presses are mapped and forwarded to the controller (auto-repeat filtered as noted above);
- `OsdOverlay` is a separate top-level window with flags Tool / FramelessWindowHint /
  WindowStaysOnTopHint / WindowTransparentForInput / WindowDoesNotAcceptFocus and
  `WA_TranslucentBackground`, `WA_ShowWithoutActivating`, `WA_TransparentForMouseEvents`. It
  never takes focus, so keys stay on the main window. It is repositioned on main
  show, move, video container resize and window state changes to follow the client area or fullscreen display.
- On macOS the overlay uses `NoDropShadowWindowHint` before its first show.
  [Qt's Cocoa backend](https://github.com/qt/qtbase/blob/6.11/src/plugins/platforms/cocoa/qcocoawindow.mm#L680)
  maps this flag to the panel's native shadow setting. An empty overlay stays hidden
  across browser geometry updates. The owner shows it again as soon as it has
  content and the player is in the foreground. The main window keeps its shadow.
- Launch uses `showFullScreen()` even for older shortcuts containing `--windowed`. The native maximize command enters fullscreen after the window state change. Normal bounds are kept in memory once geometry settles. X11 can report maximized dimensions before notifying Qt of the change. Minimize and activation preserve the selected mode. Only fullscreen hides the pointer. Xvfb runs with `-nocursor` to keep its own cursor out of the framebuffer.
- On Windows, restoring a window can produce a stale work-area-sized resize. MintTV timestamps the resize when Qt delivers it. This keeps the 250 ms restore check accurate even if painting delays the geometry timer.
- A cancellable cover lets a newly mapped mpv surface redraw after an X11 Expose. The next channel selection cancels the timer and ignores late previews.

Overlay painting (`OsdOverlay.paintEvent`):

- channel menu: left 30% panel `rgba(24,24,24,228)`, white text, rounded `#1976D2`
  highlight, slim scroll indicator, elided labels; item height 74 px baseline; menu font 36 px;
- The top-left channel label uses a dark translucent rounded panel with white Noto Sans CJK SC text. Its size is `round(1.2 × osd_font_px)`, or 38 px at 1080p. It moves right of the menu and avoids numeric input. Selection shows the target immediately. Reveal and `I` restart the independent 15-second timer (`channel_info_timeout_ms`).
- numeric input: top-right 84 px bold digits (min 56 px) in a dark panel, no timer in overlay
  (controller owns the 1.5s timeout);
- volume: bottom-center panel with “音量 60%” + blue bar or “已静音” with grey track; 2s timer;
- Loading, retry, buffering and error messages use the same font as the channel label. They appear to its right with a vertical divider. A late message brings the current label back until it clears. Long messages may wrap within their own area. A new label clears the previous status. Pause and resume remain at the bottom with an independent timer.
- guide: centered dark panel with configuration path, import instructions and window / exit hints for
  the no-playable-sources case, hidden when a channel starts playing.

All sizes derive from `Theme.scale = min(width/1920, height/1080)` clamped to 0.5..4.0, so
1366×768, 1920×1080 and 3840×2160 keep the same proportions and text fits.

## Channels, playlists and import

`Channels` JSON:

```json
{"channels": [
  {"number": 1, "name": "CCTV-1 综合", "category": "央视", "enabled": true,
   "sources": ["https://..."], "official_page": "https://tv.cctv.com/live/cctv1/"}
]}
```

- number: unique integer 1..9999; name: non-empty string; category: string; enabled: bool;
  sources: list of http(s) URLs (invalid entries skipped individually, duplicates removed);
  official_page: http(s) URL or null. Duplicate numbers keep the first entry.
- Parse errors skip only the offending channel; a completely corrupt file is backed up and
  replaced from packaged defaults.
- Catalog v6 filters the former default channel 26 (Chongqing Satellite) from v1–5 and removes its regional player mapping. It also filters former default pairs 35 (Chengdu Urban Life) and 67 (Jilin Rural) from v1–4. It also applies the v4 retirements to v1–3 and augments recognized v1/v2 installations in memory. A disabled station still
  reserves its number, name and URL. Replaced lists saved by this version stay independent.

Playlist import (`parse_playlist_source` → `parse_playlist_text` →
`merge_playlist_into_channels`):

- Reads local file or HTTP(S) URL (5 MB cap, UTF-8 with BOM support).
- If `#EXT-X-*` tags are present → `single_stream`; the playlist's own URL is handed to mpv
  as one stream. (A local HLS manifest file is rejected with a clear message because mpv
  needs its HTTP(S) location.)
- Otherwise parses `#EXTINF` entries (attributes + `#EXTGRP`; bare URLs allowed), validates
  each URL, skips invalid ones with warnings.
- Merge: matching catalog channels (CCTV by numeric identity, provincial channels by normalized
  name or common English tvg aliases) get URL appended if new; unmatched entries become new
  channels numbered after the current maximum. Single stream with `--channel N` appends to
  that channel; without it creates an independent channel named “导入流 <label>” in category
  “导入”. `--replace` builds a fresh numbered list and backs up the previous file.

## Settings, paths, logging

- Paths: config `$XDG_CONFIG_HOME/minttv` (default `~/.config/minttv`), state/logs
  `$XDG_STATE_HOME/minttv` (default `~/.local/state/minttv`), desktop entry
  `$XDG_DATA_HOME/applications/minttv.desktop`.
- `ConfigStore.initialize()` copies packaged defaults only for missing files. Corrupt files
  are backed up with `*.corrupt-YYYYmmdd-HHMMSS` before defaults are written back.
- `Settings.from_dict()` validates every field and falls back/clamps bad values. `remember_*`
  flags are honoured when persisting by writing the loaded snapshot values for disabled fields.
- `atomic_write_json()` writes `.name.*.tmp` in the target directory, `fsync`s, replaces, and
  fsyncs the directory. Temporary files are removed on failure.
- Reading an unversioned profile from the early 0.1.1 build maps its 30000 ms
  channel-label default to 15000 ms. Other intervals are preserved. After the
  next save, users can opt back into 30000 ms as well.
- Profiles from before settings version 3 migrate the old default `volume_step` of 5 to 1 once. Other explicit steps survive. Legacy fullscreen bindings and old Escape overrides are ignored in memory. Only explicit close or quit requests end playback.
- The GUI takes a copy of the settings at the point of a successful channel selection
  or preference change. A single worker commits these copies in order, replacing
  any queued copy with the newest one. Changing station never waits for a disk flush.
  The final save completes before the controller finishes shutting down.
- Logger: rotating file + stderr warning console; `sanitize_url()` strips credentials, query,
  fragment and truncates long path tokens; `safe_text()` masks token query parameters/Bearer
  values in arbitrary error strings; `install_excepthook()` sends uncaught exceptions to log.

The read-only `--playback-stats` command reads the rotating log from oldest to
newest and resets at the most recent player launch. It reports aggregate figures
only. Latency samples count a completed user selection when its corresponding
success counter goes up by one. Initial startup and automatic retries are excluded.
The displayed values reflect available log samples, including system memory and
CPU at the time of logging. They do not measure the connection speed.

## Extension points

- Official pages use a separate controller branch and a dedicated Firefox kiosk process.
  MintTV keeps keyboard focus during embedded playback. The web directory caches public channel links
  separately from user-configured media sources.
- Remote control (v0.2): replace/extend `input/keyboard.py` mapping with raw key values from
  the G20S PRO BT USB receiver; actions/controller need no change.
- Favorites, EPG, local media, radio (v0.3–0.5): extend channel fields/manager and menu
  rendering; avoid changing controller request/timer invariants.
