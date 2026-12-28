"""Regional player selection never trusts a replacement list or another window."""

import json
from types import SimpleNamespace

import pytest

from minttv.application import _load_official_catalog
from minttv.channels.channel import Channel
from minttv.channels.manager import ChannelManager
from minttv.channels.official_catalog import official_number, parse_official_pages
from minttv.channels.regional_pages import CCTV_PLAYERS, REGIONAL_PAGES
from minttv.core.settings import CATALOG_VERSION, ConfigStore
from minttv.player.cctv_fullscreen import document_for_pid, find_click_point


def test_unrecognized_cctv_path_does_not_select_a_regional_player():
    assert official_number("https://tv.cctv.com/live/cctv20/") is None


@pytest.mark.parametrize("version", [None, 2, 3])
def test_retired_station_numbers_upgrade_without_renumbering_or_overwriting(tmp_path, version):
    store = ConfigStore(tmp_path / "config")
    store.initialize()
    raw = json.loads(store.channels_path.read_text())
    active = {c["number"]: c["name"] for c in raw["channels"]}
    retired = {
        26: "重庆卫视", 35: "成都都市生活", 67: "吉林乡村",
        39: "康巴卫视", 40: "广安新闻综合", 41: "广安公共频道", 42: "营山电视台",
        43: "泸县新闻综合", 44: "沐川综合频道", 45: "甘孜综合频道", 46: "黑水新闻综合",
        47: "金川新闻综合", 48: "金川乡村频道", 49: "松潘新闻综合", 50: "楚雄新闻",
        53: "西藏藏语卫视", 64: "吉林都市", 65: "吉林生活",
    }
    assert len(active) == 39 and active.keys().isdisjoint(retired)
    assert [active[n] for n in (31, 66)] == ["西藏卫视", "吉林影视"]
    raw["channels"].extend(Channel(n, name, sources=[f"https://test.invalid/{n}.m3u8"]).to_dict()
                           for n, name in retired.items())
    if version is None:
        raw.pop("catalog_version")
    else:
        raw["catalog_version"] = version
    store.channels_path.write_text(json.dumps(raw))
    before = store.channels_path.read_bytes()
    channels, errors = store.load_channels()
    assert not errors and {c.number: c.name for c in channels} == active
    assert store.channels_path.read_bytes() == before
    _, pages, _ = _load_official_catalog(store)
    manager = ChannelManager(channels, official_pages=pages)
    for left, right in ((25, 27), (34, 36), (38, 51), (52, 60), (63, 66), (66, 1)):
        assert manager.next_playable(left).number == right
        assert manager.previous_playable(right).number == left

    # User imports in the new catalogue remain independent of the old defaults.
    raw["channels"][-1]["name"] = "家庭自选"
    store.channels_path.write_text(json.dumps(raw))
    updated = active.copy()
    updated[65] = "家庭自选"
    assert {c.number: c.name for c in store.load_channels()[0]} == updated
    store.save_channels(raw["channels"])
    assert len(store.load_channels()[0]) == 57


def test_v4_retirement_keeps_personal_numbers_and_skips_both_gaps(tmp_path):
    store = ConfigStore(tmp_path / "tv")
    store.initialize()
    raw = json.loads(store.channels_path.read_text())
    raw["catalog_version"] = 4
    raw["channels"].extend([
        Channel(35, "成都都市生活", official_page="https://www.cditv.cn/show/4845-561.html").to_dict(),
        Channel(67, "吉林乡村", sources=["https://example.org/rural.m3u8"]).to_dict(),
    ])
    store.channels_path.write_text(json.dumps(raw))
    before = store.channels_path.read_bytes()
    channels, errors = store.load_channels()
    _, pages, _ = _load_official_catalog(store)
    manager = ChannelManager(channels, official_pages=pages)
    assert not errors and len(channels) == 39
    assert store.channels_path.read_bytes() == before
    for removed in (35, 67):
        assert manager.get(removed) is None and removed not in pages
    assert manager.next_playable(34).number == 36 and manager.previous_playable(36).number == 34
    assert manager.next_playable(66).number == 1 and manager.previous_playable(1).number == 66
    # Only the two former built-ins are retired from v4. Earlier removals
    # can have been re-imported intentionally since then.
    raw["channels"][-2]["name"] = "家人自选"
    raw["channels"][-1]["name"] = "自选纪录"
    raw["channels"].append(Channel(65, "吉林生活", sources=["https://example.org/live.m3u8"]).to_dict())
    store.channels_path.write_text(json.dumps(raw))
    custom = {c.number: c.name for c in store.load_channels()[0]}
    assert [custom[n] for n in (35, 65, 67)] == ["家人自选", "吉林生活", "自选纪录"]


@pytest.mark.parametrize("version", [4, 5])
def test_upgrade_removes_only_factory_chongqing_and_refresh_cannot_restore_it(tmp_path, version):
    store = ConfigStore(tmp_path / "profile")
    store.initialize()
    raw = json.loads(store.channels_path.read_text())
    assert raw["catalog_version"] == CATALOG_VERSION == 6
    raw["catalog_version"] = version
    previous = "https://www.yangshipin.cn/tv/home?pid=600002531"
    raw["channels"].append(Channel(26, "重庆卫视", official_page=previous).to_dict())
    store.channels_path.write_text(json.dumps(raw))
    original = store.channels_path.read_bytes()
    assert official_number(previous) is None
    for _ in range(2):
        channels, errors = store.load_channels()
        bundled, pages, _ = _load_official_catalog(store)
        assert not errors and len(channels) == 39 and 26 not in bundled and 26 not in pages
        manager = ChannelManager(channels, official_pages=pages)
        assert manager.get(26) is None and manager.next_playable(25).number == 27
        assert manager.previous_playable(27).number == 25
        assert store.channels_path.read_bytes() == original
    personal = Channel(26, "家庭自选", sources=["https://example.org/mine.m3u8"])
    raw["channels"][-1] = personal.to_dict()
    store.channels_path.write_text(json.dumps(raw))
    assert ChannelManager(store.load_channels()[0]).get(26) == personal
    # Newly imported custom lists can still explicitly use this number/name.
    store.save_channels([Channel(26, "重庆卫视", sources=personal.sources)])
    assert store.load_channels()[0][0].sources == personal.sources


def test_old_install_gets_local_tv_without_changing_personal_lineup(tmp_path):
    store = ConfigStore(tmp_path / "tv")
    store.initialize()
    raw = json.loads(store.channels_path.read_text())
    assert raw["catalog_version"] == CATALOG_VERSION
    # Simulate v2 plus one repurposed number, a disabled channel with a
    # different number, and a station the owner deliberately removed.
    raw["catalog_version"] = 2
    raw["channels"] = [c for c in raw["channels"] if c["number"] not in {28, *range(33, 41)}]
    for c in raw["channels"]:
        if c["number"] in REGIONAL_PAGES:
            c["official_page"] = None
    raw["channels"].extend([
        Channel(33, "家里自选", sources=["https://example.org/live.m3u8"]).to_dict(),
        Channel(88, "成都经济资讯", enabled=False).to_dict(),
    ])
    store.channels_path.write_text(json.dumps(raw))
    before = store.channels_path.read_bytes()
    channels, errors = store.load_channels()
    _, pages, _ = _load_official_catalog(store)
    manager = ChannelManager(channels, official_pages=pages)
    assert errors == [] and store.channels_path.read_bytes() == before
    assert manager.official_url(manager.get(20)) == REGIONAL_PAGES[20].url
    assert manager.get(33).name == "家里自选" and not manager.official_url(manager.get(33))
    assert not manager.get(34) and not manager.get(40) and not manager.get(88).enabled
    assert manager.get(35) is None and manager.get(67) is None
    assert manager.next_playable(33).number == 36
    assert manager.previous_playable(41).number == 38
    assert manager.next_playable(38).number == 51
    assert manager.official_url(manager.get(28)) == REGIONAL_PAGES[28].url
    assert manager.next_playable(17).number == 20


@pytest.mark.parametrize("number", REGIONAL_PAGES)
def test_only_known_channel_number_name_and_page_together_are_accepted(number):
    page = REGIONAL_PAGES[number]
    channel = Channel(number, page.name, official_page=page.url)
    manager = ChannelManager([channel], official_pages={number: page.url})
    assert official_number(page.url) == number
    assert manager.is_tunable(channel)
    with pytest.raises(ValueError):
        parse_official_pages({"channels": {str(number): page.url}})
    channel.enabled = False
    assert not manager.is_tunable(channel)
    channel.enabled = True
    channel.official_page = "https://example.org/replaced"
    assert not manager.is_tunable(channel)
    channel.official_page = page.url
    manager.official_pages[number] = "https://example.org/replaced"
    assert not manager.is_tunable(channel)


class Node:
    def __init__(self, *children, name="", role="section", url="", tag="div", classes="",
                 element_id="", rect=(120, 100, 800, 450)):
        self.children = children
        self.role, self.name, self.url = role, name, url
        self.attrs = {"tag": tag, "class": classes, "id": element_id}
        x, y, w, h = rect
        self.box = SimpleNamespace(x=x, y=y, width=w, height=h)
        self.activations = 0

    def get_role_name(self):
        return self.role

    def get_name(self):
        return self.name

    def get_document_attribute_value(self, key):
        assert key == "DocURL"
        return self.url

    def get_hyperlink(self):
        return self

    def get_uri(self, index):
        return self.url

    def get_attributes(self):
        return self.attrs

    def get_component_iface(self):
        return self

    def get_extents(self, _):
        return self.box

    def get_child_count(self):
        return len(self.children)

    def get_child_at_index(self, index):
        return self.children[index]

    def get_process_id(self):
        return 123

    def get_text_iface(self):
        return None

    def get_action_iface(self):
        return self

    def get_n_actions(self):
        return 1

    def do_action(self, index):
        self.activations += 1
        return True


@pytest.mark.parametrize(("number", "other"), [(1, "CCTV10"), (6, "CCTV16"), (8, "CCTV8K")])
def test_cctv_primary_must_match_pid_and_exact_selected_label(number, other):
    page = CCTV_PLAYERS[number]
    video = Node(tag="video", classes="video-js")
    button = Node(classes="full full2", rect=(880, 500, 32, 32))
    label = Node(name=other)
    doc = Node(video, button, Node(label, classes="tvSelect"), role="document web",
               name="央视频 - 有品质的视频社交媒体", url=page.url)
    backup = Node(role="document web", name=f"CCTV-{number}高清直播_CCTV节目官网_央视网")
    desktop = Node(Node(doc, backup))
    assert document_for_pid(desktop, 123, number, page=page) is doc
    assert document_for_pid(desktop, 123, number) is backup
    assert not find_click_point(doc, (1280, 720), 0, page=page)
    label.name = page.choice
    assert find_click_point(doc, (1280, 720), 0, page=page) == (896, 516)
    doc.url += "&pid=0"
    assert not document_for_pid(desktop, 123, number, page=page)


@pytest.mark.parametrize("message", [
    "由于播出安排变更，暂不支持播放该时段内容",
    "本时段节目暂时无法播放，请移至移动端观看",
    "本时段节目暂时\n无法播放，请移至移动端观看",
])
def test_cctv_visible_programme_notice_is_not_a_live_picture(message):
    notice = Node(element_id="error_msg_player", name=message)
    player = Node(notice, element_id="player", rect=(0, 0, 1280, 720))
    doc = Node(player)
    assert find_click_point(doc, (1280, 720), 0) == "unavailable"
    notice.box.height = 0
    assert find_click_point(doc, (1280, 720), 0) == "fullscreen"
    notice.box.height = 50
    player.children = [Node(tag="video"), Node(element_id="control_bar_player"), notice]
    assert find_click_point(doc, (1280, 720), 0) == "fullscreen"


def test_sichuan_satellite_checks_selected_station_and_video_dimensions():
    page = REGIONAL_PAGES[20]
    video = Node(tag="video", classes="video-js")
    button = Node(classes="full full2", rect=(880, 500, 32, 32))
    selected = Node(name="重庆卫视", classes="tvSelect")
    document = Node(video, Node(classes="videoFull"), button, selected, role="document web",
                    name="央视频 - 有品质的视频社交媒体", url=page.url)
    desktop = Node(Node(document))
    assert not document_for_pid(desktop, 321, 20)
    assert not document_for_pid(desktop, 123, 26)
    assert document_for_pid(desktop, 123, 20) is document
    assert not find_click_point(document, (1280, 720), 0, page=page)
    selected.name = "四川卫视 \ufffc"
    assert find_click_point(document, (1280, 720), 0, page=page) == (896, 516)
    button.box.x = 1000
    assert not find_click_point(document, (1280, 720), 0, page=page)
    video.box.width, video.box.height = 1280, 720
    assert find_click_point(document, (1280, 720), 0, page=page) == "fullscreen"


def test_chengdu_opens_only_named_station_link_on_the_official_homepage():
    page = REGIONAL_PAGES[33]
    link = Node(role="link", name=page.choice, url="https://example.org/unrelated")
    homepage = Node(link, role="document web", name="看度新闻网—成都广播电视台官方网站",
                    url=page.entry_url)
    desktop = Node(Node(homepage))
    assert not document_for_pid(desktop, 123, 33, choose=True)
    link.url = page.url
    assert not document_for_pid(desktop, 123, 33)
    assert link.activations == 0
    assert document_for_pid(desktop, 123, 33, choose=True) == "navigating"
    assert link.activations == 1
    homepage.name = page.choice + "-看度新闻网-成都广播电视台官方网站"
    homepage.url = page.url
    assert document_for_pid(desktop, 123, 33) is homepage


@pytest.mark.parametrize("number,player_id,classes,button_class", [
    (33, "", "ck-video", "ck-bar-btn ck-btn-full"),
    (38, "", "ck-video", "ck-bar-btn ck-btn-full"),
])
def test_local_player_control_only_activated_for_video(number, player_id, classes, button_class):
    page = REGIONAL_PAGES[number]
    player = Node(element_id=player_id, classes=classes)
    button = Node(classes=button_class, rect=(870, 512, 30, 30))
    assert not find_click_point(Node(button), (1280, 720), 0, page=page, activate=True)
    assert button.activations == 0
    doc = Node(player, button)
    assert find_click_point(doc, (1280, 720), 0, page=page, activate=True) == (885, 527)
    player.box.width, player.box.height = 1280, 720
    assert find_click_point(doc, (1280, 720), 0, page=page, activate=True) == "fullscreen"
    assert button.activations == 1
