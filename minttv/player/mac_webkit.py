"""macOS WKWebView adapter, embedded in the same native Qt layers as video."""

from __future__ import annotations

from ctypes import c_void_p
import json
from pathlib import Path
from time import monotonic

from minttv.player.webview2 import EmbeddedBrowser

_AUDIO = Path(__file__).with_name("webkit_audio.js").read_text(encoding="utf-8")
_HOLD = "document.querySelector('video[data-minttv-main]')?.[Symbol.for('minttv.hold')]?.()"


class _Page:
    def __init__(self, view, parent):
        self.view = view
        self.parent = parent
        self.muted = True
        self.pending = None
        self.result = None
        self.generation = 0


class WebKitAdapter:
    """Use public WebKit APIs on the GUI thread. No browser window or HTTP bridge."""

    def __init__(self):
        import AppKit
        import WebKit
        import objc

        self.cocoa, self.webkit, self.objc = AppKit, WebKit, objc
        self.store = WebKit.WKWebsiteDataStore.nonPersistentDataStore()
        # A native WebKit child must never take the remote's keyboard focus.
        try:
            self.player_class = objc.lookUpClass("MintTVPlaybackView")
        except objc.nosuchclass_error:
            class MintTVPlaybackView(WebKit.WKWebView):
                def acceptsFirstResponder(self):
                    return False

                def hitTest_(self, point):
                    return None

            self.player_class = MintTVPlaybackView

    def create(self, view, profile, url):
        try:
            return self._create(view, url)
        except (self.objc.error, AttributeError, TypeError, ValueError) as exc:
            # Publish a normal playback failure, allowing the next official
            # source or a direct channel to take over after a bridge error.
            raise OSError("Cannot initialize the WebKit player") from exc

    def _create(self, view, url):
        wk = self.webkit
        parent = self.objc.objc_object(c_void_p=c_void_p(int(view.winId())))
        config = wk.WKWebViewConfiguration.alloc().init()
        config.setWebsiteDataStore_(self.store)
        config.setMediaTypesRequiringUserActionForPlayback_(wk.WKAudiovisualMediaTypeNone)
        config.preferences().setJavaScriptCanOpenWindowsAutomatically_(False)
        if hasattr(config.preferences(), "setInactiveSchedulingPolicy_"):
            config.preferences().setInactiveSchedulingPolicy_(wk.WKInactiveSchedulingPolicyNone)
        gate = wk.WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(
            _AUDIO, wk.WKUserScriptInjectionTimeAtDocumentStart, False)
        config.userContentController().addUserScript_(gate)
        surface = self.player_class.alloc().initWithFrame_configuration_(parent.bounds(), config)
        if surface is None:
            raise OSError("Cannot create WKWebView")
        surface.setAutoresizingMask_(self.cocoa.NSViewWidthSizable | self.cocoa.NSViewHeightSizable)
        parent.addSubview_(surface)
        request = self.cocoa.NSURLRequest.requestWithURL_(self.cocoa.NSURL.URLWithString_(url))
        if not surface.loadRequest_(request):
            surface.removeFromSuperview()
            raise OSError("WebKit rejected the official player URL")
        return _Page(surface, parent)

    @staticmethod
    def resize(page):
        if page.view is not None:
            page.view.setFrame_(page.parent.bounds())

    @staticmethod
    def mute(page, muted):
        if page.view is None:
            return False
        page.muted = bool(muted)
        switch = 'window[Symbol.for("minttv.audio")]?.(' + ("false" if muted else "true") + ")"
        page.view.evaluateJavaScript_completionHandler_(switch, None)
        return True

    @staticmethod
    def pause_picture(page):
        page.view.evaluateJavaScript_completionHandler_(_HOLD, None)

    @staticmethod
    def poll(page, script):
        if page.view is None:
            raise OSError("WKWebView has been released")
        if page.pending is not None:
            if monotonic() - page.pending > 8:
                raise OSError("WebKit stopped responding")
            return None
        result, page.result = page.result, None
        generation = page.generation
        page.pending = monotonic()

        def completed(value, error):
            if page.generation != generation:
                return
            page.pending = None
            if error is not None or not isinstance(value, str) or len(value) > 1024:
                return  # The site may still be navigating to its player.
            try:
                page.result = json.loads(value)
            except ValueError:
                pass

        # JSON preserves integer frame counters and null audio status across
        # PyObjC's NSNumber bridge. Each poll also covers player replacement.
        enable = "false" if page.muted else "true"
        expression = ('(() => {const sample = (\n' + script + '\n);'
                      'window[Symbol.for("minttv.audio")]?.(' + enable + ');'
                      'return JSON.stringify(sample);})()')
        page.view.evaluateJavaScript_completionHandler_(expression, completed)
        return result

    @staticmethod
    def close(page):
        page.generation += 1
        surface, page.view = page.view, None
        if surface is not None:
            surface.stopLoading()
            surface.removeFromSuperview()
            surface.loadHTMLString_baseURL_("", None)
        page.parent = page.result = page.pending = None


class MacBrowser(EmbeddedBrowser):
    def __init__(self, host, *, native=None):
        super().__init__(host, None, native=native if native is not None else WebKitAdapter())

    def open(self, url, request):
        super().open(url, request)
        slot = self.active
        if slot is not None and slot is not self.held and slot.shown_at is None:
            # WebKit can defer video progress for hidden views. Map a cold
            # selection below the startup cover or previous frame immediately,
            # still muted. Only the normal frame acknowledgement raises it.
            slot.map_behind()
