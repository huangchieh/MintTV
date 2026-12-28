// Run only on a validated programme page. The original site's player owns
// decoding and authorization. Only its public controls and <video> are used.
((station, volume) => {
    const target = new URL(station.url);
    if (location.origin !== target.origin) return null;
    const simple = s => String(s || "").replace(/[\s\uFFFC]+/g, "");
    if (station.provider === "chengdu" && location.pathname === "/") {
        // CDTV expects the programme to be opened from its own live index.
        const link = Array.from(document.links).find(a =>
            a.href === target.href && simple(a.textContent) === simple(station.name));
        if (link && !link.dataset.minttvSelected) {
            link.dataset.minttvSelected = "true";
            link.target = "_self";
            link.click();
        }
        return null;
    }
    if (station.provider === "cctv") {
        // Python validates the station URL, including CCTV's named routes.
        const route = /^\/live\/(cctv(?:\d+|jilu|child))\/(?:m\/)?(?:index\.shtml)?$/;
        const page = route.exec(location.pathname);
        if (!page || page[1] !== route.exec(target.pathname)?.[1]) return null;
        const notice = document.getElementById("error_msg_player");
        if (notice && notice.offsetWidth && notice.offsetHeight &&
                /暂不支持播放该时段|本时段节目暂时无法播放/.test(simple(notice.textContent)))
            return {unavailable:true};
    } else if (station.provider === "yangshipin") {
        if (location.pathname !== target.pathname ||
            new URL(location.href).searchParams.get("pid") !== target.searchParams.get("pid")) return null;
        const selected = document.querySelector(".tvSelect");
        if (!selected) return null;
        const label = simple(selected.textContent);
        const expected = simple(station.name);
        if (expected.startsWith("CCTV") ? label !== expected : !label.includes(expected)) return null;
    } else if (station.provider === "chengdu") {
        if (location.pathname !== target.pathname ||
            !simple(document.title).startsWith(simple(station.name))) return null;
    } else return null;

    const players = Array.from(document.querySelectorAll("video"));
    const area = v => {
        const rect = v.getBoundingClientRect();
        return rect.width * rect.height;
    };
    const video = players.filter(v => area(v) > 0 && !v.ended)
        .sort((a, b) => area(b) - area(a))[0];
    if (!video) return null;

    // Some live sites restart a paused video by themselves. Keep only the
    // outgoing video paused until normal polling resumes after the swap.
    const hold = Symbol.for("minttv.hold");
    if (!video[hold]) {
        const pause = () => { if (!video.paused) video.pause(); };
        video[hold] = () => {
            video.addEventListener("play", pause);
            pause();
        };
        video[hold].resume = () => video.removeEventListener("play", pause);
    }
    video[hold].resume();

    // A site may replace its video or explicitly set a pointer on hover.
    // Match the native window even when the stream is still buffering.
    const cursor = __CURSOR__;
    for (const node of [document.documentElement, document.body, video]) {
        if (node && (node.style.cursor !== cursor || node.style.getPropertyPriority("cursor") !== "important"))
            node.style.setProperty("cursor", cursor, "important");
    }

    // The native WebView audio gate is already muted before navigation.
    // A selected station can then restore sound without a second user gesture.
    if (video.muted) video.muted = false;
    if (Math.abs(video.volume - volume) > .001) video.volume = volume;
    if (video.paused && !video.error && !video.dataset.minttvStarting) {
        video.dataset.minttvStarting = "true";
        video.play().catch(() => {}).finally(() => { delete video.dataset.minttvStarting; });
    }
    if (video.paused || video.readyState < 2 || video.videoWidth < 120 || video.videoHeight < 80)
        return null;

    // Keep both scroll axes closed. The player wrappers must allow a fixed
    // video to escape their boxes, but that rule must never reach html/body.
    if (!document.getElementById("minttv-theatre")) {
        const style = document.createElement("style");
        style.id = "minttv-theatre";
        style.textContent = [
            "html,body{margin:0!important;padding:0!important;border:0!important;background:#000!important;",
            "width:100%!important;height:100%!important;min-width:0!important;min-height:0!important;",
            "overflow:hidden!important;overscroll-behavior:none!important}",
            "*{cursor:inherit!important;scrollbar-width:none!important;scrollbar-gutter:auto!important}",
            "::-webkit-scrollbar{display:none!important;width:0!important;height:0!important}",
            "html,body,[data-minttv-host]{transform:none!important;filter:none!important;perspective:none!important;",
            "contain:none!important;clip-path:none!important;",
            "isolation:auto!important;z-index:auto!important;will-change:auto!important}",
            "body [data-minttv-host]{overflow:visible!important}",
            "video[data-minttv-main]{position:fixed!important;inset:0!important;display:block!important;",
            "width:100%!important;height:100%!important;max-width:none!important;max-height:none!important;",
            "min-width:0!important;min-height:0!important;box-sizing:border-box!important;",
            "margin:0!important;padding:0!important;border:0!important;background:#000!important;",
            "object-fit:contain!important;transform:none!important;z-index:2147483647!important}"
        ].join("");
        document.head.appendChild(style);
    }
    // Sites can reset inline styles during playback or after a resize.
    for (const root of [document.documentElement, document.body]) {
        if (!root) continue;
        for (const [key, value] of [["overflow-x", "hidden"], ["overflow-y", "hidden"],
                ["scrollbar-width", "none"], ["scrollbar-gutter", "auto"]]) {
            if (root.style.getPropertyValue(key) !== value || root.style.getPropertyPriority(key) !== "important")
                root.style.setProperty(key, value, "important");
        }
    }
    // A player can replace its video element on quality changes.
    if (!video.hasAttribute("data-minttv-main")) {
        for (const previous of players) previous.removeAttribute("data-minttv-main");
        for (let node = video.parentElement; node && node !== document.body; node = node.parentElement)
            node.setAttribute("data-minttv-host", "");
        video.setAttribute("data-minttv-main", "");
    }
    if (video.controls) video.controls = false;
    const rect = video.getBoundingClientRect();
    const centre = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
    if (document.documentElement.clientWidth < innerWidth - 1 ||
        document.documentElement.clientHeight < innerHeight - 1 ||
        Math.abs(rect.x) > 1 || Math.abs(rect.y) > 1 ||
        Math.abs(rect.width - innerWidth) > 1 || Math.abs(rect.height - innerHeight) > 1 ||
        (centre && centre !== video && getComputedStyle(centre).opacity !== "0")) return null;
    const quality = video.getVideoPlaybackQuality?.();
    // A healthy standby can have old samples queued before its HWND is
    // mapped. Acknowledge a frame submitted *after* this selection only.
    const request = station.presentation;
    const key = Symbol.for("minttv.presentation");
    if (request && video[key]?.request !== request) {
        const marker = video[key] = {request, ready:false};
        const presented = () => {
            if (video.isConnected && video.hasAttribute("data-minttv-main") &&
                    !video.paused && video.readyState >= 2)
                marker.ready = true;
            else if (video[key] === marker)
                delete video[key];
        };
        if (typeof video.requestVideoFrameCallback === "function") {
            video.requestVideoFrameCallback(presented);
        } else {
            // Older runtimes have no video callback. Check playback progress
            // across paints rather than relying on a fixed delay.
            const start = video.currentTime;
            requestAnimationFrame(() => {
                marker.afterPaint = true;
                marker.start = start;
            });
        }
    }
    const marker = video[key];
    const visibleFrame = marker?.ready || (marker?.afterPaint && video.currentTime > marker.start);
    return {
        presented: request && visibleFrame ? request : 0,
        time: video.currentTime,
        frames: quality?.totalVideoFrames || 0,
        drops: quality?.droppedVideoFrames || 0,
        audio: typeof video.webkitAudioDecodedByteCount === "number"
            ? video.webkitAudioDecodedByteCount > 0 : null
    };
})(__STATION__, __VOLUME__)
