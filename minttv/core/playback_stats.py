"""Read-only report of the latest playback session in the local rotating log."""

from __future__ import annotations

from collections import defaultdict
from math import ceil
from pathlib import Path
import re
from statistics import median


_START = re.compile(r" INFO minttv: MintTV [^ ]+ starting;")
_TUNE = re.compile(r" INFO minttv\.controller: Tune ready channel=\d+ backend=(official|mpv) "
                   r"elapsed_ms=(\d{1,12}\.\d) warm=([01]) predicted=[01]$")
_STATS = re.compile(r" INFO minttv\.controller: Playback stats streams=(\d) warm=(\d{1,12})/(\d{1,12}) "
                    r"hit_pct=[\d.]+ predicted_hits=(\d{1,12}) cpu_pct=(unknown|[\d.]+) "
                    r"available_MiB=(unknown|\d+) free_pct=(?:unknown|[\d.]+) "
                    r"buffer_events=(\d{1,12}) buffer_ms=(\d{1,15}) drops=(\d{1,12})$")


def _records(directory: Path):
    for suffix in (".3", ".2", ".1", ""):
        try:
            with (directory / ("minttv.log" + suffix)).open(encoding="utf-8", errors="replace") as log:
                yield from log
        except FileNotFoundError:
            continue


def playback_report(directory: Path) -> str:
    """Only report measured numbers, never playlist URLs, titles, or log text."""
    timings = defaultdict(list)
    pending = last = None
    peak_cpu = min_memory = None
    max_streams = 0
    for line in _records(directory):
        if _START.search(line):
            timings.clear()
            pending = last = peak_cpu = min_memory = None
            max_streams = 0
        elif tune := _TUNE.search(line):
            pending = tune.groups()
        elif stats := _STATS.search(line):
            streams, _, total, _, cpu, available, _, _, _ = stats.groups()
            # Only user selections advance the denominator. The first start,
            # an automatic retry or a periodic status line must not add a tune.
            if pending and last and int(total) == int(last[2]) + 1:
                backend, elapsed, warm = pending
                timings[backend, warm].append(float(elapsed))
            last, pending = stats.groups(), None
            max_streams = max(max_streams, int(streams))
            if re.fullmatch(r"\d{1,3}(?:\.\d+)?", cpu):
                peak_cpu = max(peak_cpu or 0, float(cpu))
            if available.isdigit() and len(available) <= 15:
                memory = int(available)
                min_memory = memory if min_memory is None else min(min_memory, memory)

    if last is None:
        return "尚无可用的播放统计。请使用新版观看并换台后再查看。"

    _, hits, total, predicted, _, _, count, duration, drops = last
    lines = ["MintTV 最近一次播放统计（本机）"]
    if int(total):
        lines.append(f"已完成换台 {total} 次，预加载命中 {hits} 次（{100 * int(hits) / int(total):.1f}%），"
                     f"其中预测命中 {predicted} 次。")
    else:
        lines.append("本次播放尚未完成手动换台。")
    if timings:
        lines.append("从选台到播放器就绪的耗时，不含开机和屏幕刷新")
        for backend, name in (("official", "官网"), ("mpv", "直连")):
            for warm, state in (("1", "已预热"), ("0", "未就绪")):
                values = sorted(timings.get((backend, warm), ()))
                if values:
                    p95 = values[ceil(.95 * len(values)) - 1]
                    lines.append(f"  {name} · {state}   {len(values)} 次，"
                                 f"中位数 {median(values):.1f} ms，P95 {p95:.1f} ms")
    cpu = "未知" if peak_cpu is None else f"{peak_cpu:.1f}%"
    memory = "未知" if min_memory is None else f"{min_memory / 1024:.2f} GiB"
    lines.append(f"计划同时播放最多 {max_streams} 路，记录中系统 CPU 峰值 {cpu}，最低可用内存 {memory}。")
    lines.append(f"前台缓冲 {count} 次，累计 {int(duration) / 1000:.2f} 秒，掉帧及错过的采集周期共 {drops}。")
    return "\n".join(lines)
