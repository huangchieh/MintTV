// Installed by WKWebView before the site's first script, including in subframes.
// Keep every element silent until the foreground player has a decoded frame.
(() => {
    const key = Symbol.for("minttv.audio");
    if (window[key]) return;
    const proto = HTMLMediaElement.prototype;
    const muted = Object.getOwnPropertyDescriptor(proto, "muted");
    const volume = Object.getOwnPropertyDescriptor(proto, "volume");
    let selected = null;
    let audible = false;
    function gate(element) {
        const silence = element !== selected || !audible;
        if (muted.get.call(element) !== silence) muted.set.call(element, silence);
    }
    function sync() {
        const previous = selected;
        selected = document.querySelector("video[data-minttv-main]");
        // A detached media element can keep playing if the site still owns it.
        if (previous && previous !== selected) gate(previous);
        document.querySelectorAll("audio,video").forEach(gate);
    }
    Object.defineProperty(proto, "muted", {
        ...muted,
        set(value) { muted.set.call(this, !audible || this !== selected || value); }
    });
    for (const name of ["loadstart", "play", "playing", "volumechange"]) {
        document.addEventListener(name, event => {
            if (event.target instanceof HTMLMediaElement) gate(event.target);
        }, true);
    }
    // New HTMLMediaElements and replacement players start muted too.
    const play = proto.play;
    proto.play = function(...args) {
        gate(this);
        return play.apply(this, args);
    };
    window[key] = (enable, level) => {
        audible = !!enable && window === window.top;
        if (audible && typeof level === "number") {
            const video = document.querySelector("video[data-minttv-main]");
            if (video) volume.set.call(video, level);
        }
        sync();
    };
})();
