"""Find the official video fullscreen control through Linux accessibility."""

from __future__ import annotations

from itertools import islice
import re
import sys
import time

from minttv.channels.regional_pages import PLAYER_PAGES, REGIONAL_PAGES

_FULLSCREEN_CONTROL = "player_fullscreen_player"
_OFFICIAL_TITLE = re.compile(r"CCTV-\d{1,2}.*CCTV节目官网_央视网")


def descendants(node, blocked_roles=()):
    """Fetch children lazily. Each accessibility call may cross D-Bus."""
    if blocked_roles and node.get_role_name() in blocked_roles:
        return
    yield node
    if blocked_roles and node.get_role_name() == "document web":
        # Look at sibling tabs without traversing an unrelated welcome page.
        return
    for index in range(node.get_child_count()):
        child = node.get_child_at_index(index)
        if child is not None:
            yield from descendants(child, blocked_roles)


def document_for_pid(desktop, pid, channel=None, *, choose=False, page=None):
    page = page or REGIONAL_PAGES.get(channel)
    for index in range(desktop.get_child_count()):
        application = desktop.get_child_at_index(index)
        if application is None or application.get_process_id() != pid:
            continue
        for node in descendants(application, ("menu", "menu bar", "tool bar")):
            if node.get_role_name() == "document web":
                title = node.get_name() or ""
                if page:
                    url = (node.get_document_attribute_value("DocURL") or "").split("#", 1)[0]
                    if url == page.url and (
                        (page.provider == "yangshipin" and title.startswith("央视频 - "))
                        or (page.provider == "chengdu" and title.startswith(page.choice))
                    ):
                        return node
                    if (choose and page.provider == "chengdu" and url == page.entry_url
                            and "成都广播电视台" in title):
                        link = _chengdu_link(node, page)
                        action = link.get_action_iface() if link else None
                        if action and action.get_n_actions() and action.do_action(0):
                            return "navigating"
                elif _OFFICIAL_TITLE.match(title) and (channel is None or re.match(rf"CCTV-{channel}(?![0-9])", title)):
                    return node
    return None


def _chengdu_link(document, page):
    for node in descendants(document):
        if node.get_role_name() != "link" or node.get_name() != page.choice:
            continue
        link = node.get_hyperlink()
        if link and link.get_uri(0) == page.url:
            return node
    return None


def _label(item):
    label = item.get_name() or ""
    if not label and item.get_text_iface():
        # Accessible.get_text() returns the interface, whereas the
        # Text method with the same name accepts a character range.
        from gi.repository import Atspi

        label = Atspi.Text.get_text(item, 0, -1) or ""
    return label.replace("\ufffc", "").strip()


def _selected_station(node, expected):
    return any(_label(item) == expected for item in descendants(node))


def _programme_unavailable(player, coordinates):
    # A programme notice replaces the video above the controls. Do not
    # search the schedule, which also contains notices about other shows.
    for node in islice(descendants(player), 20):
        element = node.get_attributes().get("id")
        if element == "control_bar_player":
            break
        if element == "error_msg_player":
            notice = "".join(_label(node).split())
            if not any(text in notice for text in ("暂不支持播放该时段", "本时段节目暂时无法播放")):
                continue
            component = node.get_component_iface()
            if component is not None:
                rect = component.get_extents(coordinates)
                return rect.width > 0 and rect.height > 0
    return False


def _satellite_control(document, fullscreen_size, coordinates, expected):
    """Check the selected station before pressing the player's full-screen control."""
    video = button = None
    width, height = fullscreen_size
    for item in descendants(document):
        attrs = item.get_attributes()
        classes = attrs.get("class", "").split()
        if attrs.get("tag") == "video" and "video-js" in classes:
            video = item.get_component_iface().get_extents(coordinates)
            if video.width >= width * .97 and video.height >= height * .97:
                # The sidebar is no longer present in fullscreen.
                return "fullscreen"
        elif "full" in classes and "full2" in classes:
            button = item.get_component_iface().get_extents(coordinates)
        elif "tvSelect" in classes:
            if not (video and button and _selected_station(item, expected)):
                return None
            x, y = button.x + button.width // 2, button.y + button.height // 2
            if (0 < button.width <= 100 and 0 < button.height <= 100
                    and video.x <= x < video.x + video.width
                    and video.y <= y < video.y + video.height):
                return x, y
            return None
    return None


def find_click_point(document, fullscreen_size, screen_coordinates, *, activate=False, page=None):
    if page and page.provider == "yangshipin":
        return _satellite_control(document, fullscreen_size, screen_coordinates, page.choice)
    provider = page.provider if page else "cctv"
    player_found = False
    for node in descendants(document):
        attrs = node.get_attributes()
        element_id = attrs.get("id")
        classes = attrs.get("class", "").split()
        if provider == "chengdu":
            player = "ck-video" in classes
            control = "ck-btn-full" in classes
        else:
            player = element_id == "player"
            control = element_id == _FULLSCREEN_CONTROL
        if player:
            if provider == "cctv" and _programme_unavailable(node, screen_coordinates):
                return "unavailable"
            component = node.get_component_iface()
            if component is not None:
                box = component.get_extents(screen_coordinates)
                width, height = fullscreen_size
                if box.width >= width * 0.97 and box.height >= height * 0.97:
                    return "fullscreen"
                player_found = box.width > 0 and box.height > 0
        if control and (player_found or provider == "cctv"):
            component = node.get_component_iface()
            if component is not None:
                box = component.get_extents(screen_coordinates)
                if 0 < box.width <= 200 and 0 < box.height <= 200:
                    if activate:
                        action = node.get_action_iface()
                        if action is not None and action.get_n_actions():
                            action.do_action(0)
                    return box.x + box.width // 2, box.y + box.height // 2
            return None
    return None


def main():
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib

    pid, width, height = map(int, sys.argv[1:4])
    verify_only = "--verify" in sys.argv[4:]
    activate = "--activate" in sys.argv[4:] and not verify_only
    channel = next((int(arg[10:]) for arg in sys.argv[4:] if arg.startswith("--channel=")), None)
    page = (PLAYER_PAGES if "--yangshipin" in sys.argv[4:] else REGIONAL_PAGES).get(channel)
    Atspi.init()
    Atspi.set_timeout(500, 1200)
    deadline = time.monotonic() + (2 if verify_only else 10)
    document = None
    choose = not verify_only
    while time.monotonic() < deadline:
        try:
            if document is None:
                document = document_for_pid(Atspi.get_desktop(0), pid, channel, choose=choose, page=page)
                if document == "navigating":
                    choose = False
                    document = None
            if document is not None:
                args = document, (width, height), Atspi.CoordType.SCREEN
                result = find_click_point(*args, activate=activate, page=page)
                if result in ("fullscreen", "unavailable"):
                    print(result)
                    return
                if result is not None and not verify_only:
                    if activate and (not page or page.provider != "yangshipin"):
                        for _ in range(4):
                            time.sleep(0.25)
                            state = find_click_point(*args, page=page)
                            if state in ("fullscreen", "unavailable"):
                                print(state)
                                return
                    print(*result)
                    return
        except GLib.Error:
            document = None
        time.sleep(0.25 if verify_only else 0.5)


if __name__ == "__main__":
    main()
