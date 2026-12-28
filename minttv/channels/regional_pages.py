"""Approved public players outside the tv.cctv.com directory."""

from __future__ import annotations

from typing import NamedTuple


class RegionalPage(NamedTuple):
    name: str
    url: str
    provider: str
    choice: str

    @property
    def entry_url(self) -> str:
        # Chengdu serves its live player via the public homepage channel list.
        return "https://www.cditv.cn/" if self.provider == "chengdu" else self.url


def _satellite(name: str, pid: int) -> RegionalPage:
    return RegionalPage(name, f"https://www.yangshipin.cn/tv/home?pid={pid}", "yangshipin", name)


def _chengdu(index: int, title: str, page: int) -> RegionalPage:
    return RegionalPage(f"成都{title}", f"https://www.cditv.cn/show/4845-{page}.html",
                        "chengdu", f"CDTV-{index} {title}频道")


# CCTV's web schedule can exclude a programme that is live on Yangshipin.
# Match the exact station label shown by the selected player, e.g. CCTV1 vs CCTV10.
CCTV_PLAYERS = {
    1: _satellite("CCTV1", 600001859),
    6: _satellite("CCTV6", 600001802),
    8: _satellite("CCTV8", 600001803),
}


# Match both number and name, including on older installs with empty slots.
# Keep the list separate from the remotely refreshed CCTV links.
REGIONAL_PAGES = {
    20: _satellite("四川卫视", 600002516),
    21: _satellite("湖南卫视", 600002475),
    22: _satellite("浙江卫视", 600002520),
    23: _satellite("江苏卫视", 600002521),
    24: _satellite("东方卫视", 600002483),
    25: _satellite("北京卫视", 600002309),
    27: _satellite("贵州卫视", 600002490),
    28: _satellite("云南卫视", 600190402),
    33: _chengdu(1, "新闻综合", 563),
    34: _chengdu(2, "经济资讯", 562),
    36: _chengdu(4, "影视文艺", 560),
    37: _chengdu(5, "公共", 559),
    38: _chengdu(6, "少儿", 558),
}

PLAYER_PAGES = {**REGIONAL_PAGES, **CCTV_PLAYERS}
