# MintTV 安装与部署指南

使用 Apple 芯片 Mac 的用户请参阅 [Mac 安装与打包指南](macos.md)。使用 Windows 10 / 11 的用户请参阅 [Windows 安装与打包指南](windows.md)。

目标系统：**Linux Mint 22.x Cinnamon，x86_64**（优先 X11 会话），Python 3.12。
本指南覆盖安装、重复安装、启动项、可选开机自启动以及卸载/重置。

<a id="deb"></a>
## 打包和安装 deb

可以直接[下载 DEB 安装包](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/minttv_0.1.8_amd64.deb)和[校验文件](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/minttv_0.1.8_amd64.deb.sha256)。

如需自行打包，在开发电脑的项目根目录执行 `./build-deb.sh`。默认输出到项目的 `dist/`，文件名中的版本取自
`pyproject.toml`，脚本会检查它和程序版本是否一致。也可以指定目录。

```bash
./build-deb.sh --output-dir "$HOME/Downloads"
```

- 目标是 Linux Mint 22.x、amd64 和系统 Python 3.12。构建需要 `dpkg-deb`，不需要管理员权限。
  脚本优先复用项目 `.venv` 中版本匹配的运行库。没有这些库时会用 pip 在临时目录按
  `debian/requirements.txt` 的固定版本和哈希安装，首次可能需要联网。若缺少 pip，可安装 `python3-pip`。
- 包内包含播放器、默认频道、图标、桌面入口及所需的 Qt、PySide6、Shiboken 和 python-mpv 文件。
  不打包开发环境、个人频道、用户设置或日志。新包通过检查后才替换同名安装包。
- 安装包旁边同时生成 `.deb.sha256` 校验文件。若两个文件一起复制到电视电脑，可在该目录执行
  `sha256sum -c minttv_0.1.8_amd64.deb.sha256` 检查复制是否完整。
- 只需将 `.deb` 文件复制到电视电脑。在该文件所在目录运行以下命令。APT 可能需要联网安装
  Firefox、mpv、Xvfb、中文字体等依赖。官网播放器请使用 Cinnamon 的 X11 会话。

```bash
sudo apt install ./minttv_0.1.8_amd64.deb
minttv --check-env
minttv
```

如果在开发电脑上直接安装，可使用脚本最后打印的完整安装命令。本机已安装相同版本时，命令会自动加上 `--reinstall`。在另一台电脑更新相同版本时，
在安装包所在目录用 `sudo apt install --reinstall ./minttv_0.1.8_amd64.deb` 更新。

**从旧版升级**　先按 `Ctrl+Q` 退出旧程序，安装新包后从菜单重新打开。无需卸载旧版、删除配置或重新导入频道。执行 `minttv --version` 应显示 `MintTV 0.1.8`。如果需要回退，退出播放器后用 APT 安装保留的旧版 deb，确认版本再启动。系统包和每位用户的配置分别存放。

安装后可从应用菜单启动。下文的 `bash run.sh` 在 deb 版中换成 `minttv`，其余参数不变。
若之前用过 `install.sh`，个人菜单项可能仍指向源码目录。运行 `minttv --generate-desktop`
将它更新到已安装的版本。需要登录自启动时再运行 `minttv --enable-autostart`。

卸载用 `sudo apt remove minttv`，个人频道和设置会保留。若手动生成过个人启动项，按下文第 7 节清理。

<a id="tv-check"></a>
### 在电视电脑上快速验收

1. 从应用菜单打开 MintTV。确认自动全屏、鼠标不挡画面，声音从接好的音箱输出。
2. 输入 `20` 并按 `Enter` 看四川卫视。画面出现后，左上角的台名应在约 15 秒后消失。按 `I` 可以再看一次。
3. 等相邻台预热后按 `↓` 到 21 湖南卫视，用 `↑` 返回。再用数字选 `1`、`13` 和 `33`，分别看央视综合、央视新闻和成都新闻综合。留意滚动字幕有没有上下错位，换台后应只听到当前台。
4. 轻按 `→`，确认音量只增加 1%。按住 `←` 两秒，确认音量平稳下降，松手后不再变化。按两次 `M` 检查静音和恢复。
5. 打开频道菜单，按 `Esc` 关菜单，再按 `Esc` 返回窗口。点最大化按钮或双击标题栏，确认画面全屏、节目继续播放。按住 `Esc` 一秒，应回到窗口继续播放。松开后再按一次退出，重新启动确认已恢复全屏、频道和音量。若遇到卡顿，可以用 `minttv --playback-stats` 查看[本机记录](troubleshooting.md#playback-stats)。

## 1. 从源码一键安装

在项目根目录（例如 `/home/用户名/MintTV`，路径可以包含空格）执行：

```bash
bash install.sh
```

脚本会依次完成：

1. 检测发行版（Linux Mint / Ubuntu / Debian）、架构和 Python 版本（要求 ≥ 3.12，优先
   `/usr/bin/python3.12`）。
2. 检查并安装系统依赖：
   - `mpv`、`libmpv2`（播放器与 libmpv 库）
   - `fonts-noto-cjk`（Noto Sans CJK SC 中文字体）
   - `python3.12-venv`（项目内虚拟环境）
   - 必要时安装 `libegl1`、`libgl1` 等图形库

   缺少系统软件包时，脚本会说明需要的管理员权限，并使用 `sudo apt-get update` /
   `sudo apt-get install -y ...` 安装。也可以提前手动执行脚本提示的命令。
3. 在项目内创建 `.venv`，用 `.venv/bin/python -m pip` 安装 `requirements.txt`
   （PySide6、python-mpv、python-xlib、pytest），**不会使用全局 pip**。
4. 调用 `python main.py --init-config` 初始化 `~/.config/minttv/` 下的个人配置。
   只在文件不存在时复制 `config/` 默认配置，**不会覆盖已有频道和个人设置**。
5. 调用 `python main.py --generate-desktop` 在
   `~/.local/share/applications/minttv.desktop` 生成桌面启动项，其中 `Exec=`、`Path=`、
   `Icon=` 使用项目绝对路径（含空格时按 Desktop Entry 规则加引号）。
6. 调用 `python main.py --check-env` 检查 Python、PySide6、python-mpv/libmpv、mpv、
   中文字体、图形会话、配置与频道数量；存在失败项时脚本返回非零。

安装完成后启动：

```bash
bash run.sh                 # 全屏启动
```

`run.sh` 会解析脚本自身所在目录，可以在任意工作目录下通过绝对路径启动，也能处理包含
空格的路径，例如：

```bash
bash "$HOME/我的 应用/MintTV/run.sh"
```

## 2. 重复安装 / 升级

可以安全地再次运行 `bash install.sh`：

- 已有的 `.venv` 会复用并更新 Python 依赖；
- 已存在的 `settings.json`、`channels.json`、`keybindings.json` 不会被覆盖；
- 桌面启动项会按当前项目路径重新生成；
- 环境检查会读取现有频道数量并报告。

安装脚本默认**不修改**系统自动登录、电源策略、安全设置或开机自启动。

## 3. 可选：用户级开机自启动

在电视电脑上安装并设为登录后启动：

```bash
bash install.sh --autostart
```

已安装时也可运行 `bash run.sh --enable-autostart`。Cinnamon 登录后，MintTV 恢复上次成功的频道，再静音准备相邻两台。

取消自启动：

```bash
rm -f ~/.config/autostart/minttv.desktop
```

如果桌面启动项路径变化（例如移动了项目目录），请重新运行 `bash install.sh` 并重新复制。

## 4. 配置与数据位置

| 内容 | 默认路径 | 遵循的环境变量 |
|---|---|---|
| 个人配置 | `~/.config/minttv/` | `XDG_CONFIG_HOME` |
| 设置 | `~/.config/minttv/settings.json` | 同上 |
| 频道与直播源 | `~/.config/minttv/channels.json` | 同上 |
| 按键映射 | `~/.config/minttv/keybindings.json` | 同上 |
| 日志 | `~/.local/state/minttv/minttv.log` | `XDG_STATE_HOME` |
| 桌面启动项 | `~/.local/share/applications/minttv.desktop` | `XDG_DATA_HOME` |

随包默认配置位于项目的 `config/` 目录，运行时应只修改用户配置目录。
配置文件使用 UTF-8 JSON，写入采用临时文件 + 原子替换；损坏的配置会先备份为
`*.corrupt-YYYYmmdd-HHMMSS` 再恢复默认值。

## 5. 频道导入

央视官方直播入口随包提供，无需导入清单。Linux Mint 的安装脚本在缺少 Firefox 时会安装它。请用 Cinnamon X11 登录，启动 MintTV 后输入 `1` 或 `13` 并按 `Enter`。

1 综合、6 电影和 8 电视剧优先用央视频。播放器报告失败或 18 秒内未就绪时，自动尝试央视网的同一频道。9 纪录、14 少儿使用央视网的 `cctvjilu` 和 `cctvchild` 入口。升级时会自动识别旧版使用的数字网址，无需编辑或删除频道文件及缓存。个人导入的可用直连源依旧优先。

**直接选台**　按 `2`、`0`、`Enter` 看四川卫视。33、34、36、37、38 是成都台。按 `↓` 向更大的台号换台，按 `↑` 向更小的台号换台，首尾循环。周边有 27 贵州卫视、28 云南卫视和 31 西藏卫视。完整列表见 [README](../README.md)。运行 `bash run.sh --list-channels` 能看到本机实际台号和播放方式。

**旧版升级**　先按 `Ctrl+Q` 退出，安装新版或从源码目录重新运行 `bash run.sh`。无需重置配置。启动始终全屏。旧启动项中的 `--windowed` 会被忽略。按 `Esc` 可回到普通窗口。首次居中显示，最大为 1280×720。移动或调整窗口后，点最大化按钮或双击标题栏进入全屏，再按 `Esc` 会回到此前位置。在普通窗口再按一次 `Esc` 会保存并退出。两次按键没有时间限制，按住只算一次。也可点 `×` 或按 `Ctrl+Q` 退出。

- 第 6 版内置目录共 39 台。原 26 台重庆卫视已移除，其他频道保持原号。上次停在原 26 台时，将尝试默认频道和其他可播频道。按 `↓` 时从 25 跳到 27，从 34 跳到 36，从 38 跳到 51，从 66 吉林影视回到 1。按 `↑` 反向切换。升级自第 1 至 4 版目录时，仍会移除原 35 台成都都市生活和 67 台吉林乡村。升级自第 1 至 3 版目录时，仍会移除原内置的 39–50、53、64 和 65 台。
- 升级只在内存中过滤旧版默认台号与台名均匹配的条目。改作其他用途的同号自选台保持原样。初始及第 2 版清单若保留 1、13、20、21 原台名，会继续补入缺少的地区台，跳过同号、同名或同地址的条目。`--replace` 替换的新版清单独立管理。
- 旧版默认的上下键与翻页键分别自动更新。菜单里 `↓` 下移、`↑` 上移，`Enter` 确认换台。观看时 `↓` 和 `PageDown` 增大台号，`↑` 和 `PageUp` 减小台号。`Esc` 优先关闭菜单或取消数字输入，正常播放时先从全屏回到窗口，再按一次退出。旧的全屏切换绑定停用，其他自定义快捷键保留。若要保留手动指定的反向绑定，在 `keybindings.json` 中加入 `"keybindings_version": 2`。
- 程序不改写原频道表和按键文件。运行 `minttv --list-channels` 查看生效的频道。已移除的台不会被自动更新或旧缓存加回。

<a id="playback"></a>
### 音量与按键

轻按 `←` 或 `→` 立即调节一格。按住 0.5 秒后每 250 毫秒再调一格，松开、按 `M` 静音或切到其他应用都会停止。连按时每次点按都会生效。系统键盘的连发速度不影响音量调节。

自 0.1.2 起默认音量步长为 1%。首次读取旧版自动保存的 `volume_step` 值 5 时会改用 1，其他自定义步长和当前音量保留。退出时会将 `settings_version` 更新到 3。之后如需自定义步长，可在退出后编辑 `settings.json` 中的 `volume_step`。

### 频道提示与预加载

左上角把台号、台名和右侧的换台、缓冲、重连及失败提示排在同一条深色半透明背景上，统一使用原来 1.2 倍的字号。按屏幕尺寸缩放并取整，1080p 下从 32 px 调为 38 px。刚换台时就能看到目标台，画面出现后再完整显示 15 秒。再按 `I` 可重新显示。右上角的数字输入和下方的音量、暂停提示保持原位。详见[左上角预览](preview-status-0.1.1.png)。

已有 `settings.json` 缺少 `channel_info_timeout_ms` 时自动采用 15000 毫秒。使用过早期 0.1.1 测试包的用户，原先自动保存的 30000 毫秒会在下次启动时改为 15000 毫秒，其他自定义时长保留。要改时长，先退出应用，只改个人设置中的这个正整数。普通消息使用 `osd_timeout_ms`，默认 3000 毫秒。音量提示使用 `volume_osd_timeout_ms`，默认 2000 毫秒。三个选项互不影响。

程序每秒读取一次本机 CPU 和可用内存。无需跑测速或选择预加载档位。相邻台按可播放编号循环，跳过禁用、无入口或暂时失败的频道。数字键仍可直接重试。没有固定常驻的央视台。

| 看电视时的情况 | 当前台以外准备哪些台 |
|---|---|
| 平时观看 | 上一台和下一台，各一路 |
| 10 秒内连续两次同方向换台 | 优先准备前方相邻台，保留回退台。邻台加载赶不上翻台速度且资源允许时，再多准备前方第二台 |
| 反向、数字跳台或停止翻台 20 秒 | 重新计算方向或恢复普通范围 |
| 负载高、掉帧、缓冲 | 先撤回第四路，持续吃紧时只保留换台方向的相邻台。长时间或反复卡顿时暂停所有后台流，稳定后恢复 |

第四路要求 CPU 利用率低于 70%，可用内存超过 2 GiB 且至少占总内存的 20%，近期播放稳定，且有实际加载耗时或邻台未命中的依据。读不到系统指标时关闭第四路。所有后台节目静音，官网台预热后停止连续取图。切入时重新获取完整画面，等待期间尽量保留上一帧。网络或平台冷启动较慢时仍可以继续选台。

官网视频优先通过 X11 MIT-SHM 取完整帧。若不可用，程序在后台自动改用 XGetImage 快照。直连台继续使用 mpv。用户无需更改桌面合成器、显卡、代理或共享内存权限。日志查看方法见[故障排查](troubleshooting.md#playback-stats)。

**官方播放器环境**　`install.sh` 在 Linux Mint 检查 Firefox、Python GI、AT-SPI、dbus-daemon、pulseaudio-utils、Xvfb 和 xfwm4。央视网、央视频和成都台在独立的虚拟屏幕中运行。屏幕有访问控制，关闭了虚拟鼠标显示，最高 1080p。新台先在专用静音设备上准备。切台时立即请求旧台静音，保留它的音频连接约两秒，方便快速切回。仍在后台的旧台随后移回专用设备。只有选中的频道出声。按 `M` 静音后，切台仍保持静音。无法启用官网频道的隔离预加载时，MintTV 会尝试将单个 Firefox 播放器嵌入同一个电视窗口。此时官网邻台无法预加载，切换可能稍慢。建议先运行 `bash run.sh --check-env` 并核对预加载依赖。

四川卫视使用[央视频节目页](https://www.yangshipin.cn/tv/home?pid=600002516)。成都台在[看度新闻首页](https://www.cditv.cn/)的电视直播区按名称选中对应频道，复用同一个标签页，避免首页预览继续出声。地区播放器入口随应用维护，公开目录更新不能改写它们。

**自动更新**　每次启动读取状态目录中的 `official-pages-cache.json` 与 `bundled-streams-cache.json`，后台每小时检查。成功缓存有效 24 小时。失败保留上次内容。公开目录只更新匹配的官方页面、固定主机和指定节目路径的备用地址，不写回用户的清单。默认给 MintTV 进程追加部分国内媒体主机到 `no_proxy`，央视临时 Firefox 配置使用直连，GitHub 更新沿用环境代理。若家庭网络需要代理，启动时指定 `MINTTV_USE_SYSTEM_PROXY=1 bash run.sh`。

自管目录可将可信 HTTPS JSON 地址写入用户配置目录的 `official-catalog-url`，或通过 `MINTTV_OFFICIAL_CATALOG_URL` 指定。格式与 `config/official_channels.json` 相同，每项须匹配频道号及对应的央视官方直播页。

```bash
bash run.sh --import-playlist 频道列表.m3u
bash run.sh --import-playlist 央视.m3u --import-playlist 地方台.m3u --prefer-imported
bash run.sh --import-playlist https://example.com/legal-list.m3u
bash run.sh --import-playlist https://example.com/live/index.m3u8 --channel 1
bash run.sh --import-playlist 频道列表.m3u --replace
bash run.sh --list-channels
```

- 重复指定 `--import-playlist` 可在一次操作中合并多份频道清单，支持本地文件和 HTTP(S) 地址。任一清单读取或解析失败时，本次合并不会写入已有频道配置。
- 多频道 M3U 按名称及常见电视台标识匹配目录频道。新频道优先使用清单中的空闲编号，最高 9999。带 `--prefer-imported` 时，本次导入的源按清单顺序优先播放，较旧的作为备用。
- 单一 HLS 主/媒体清单：作为一路流；带 `--channel N` 附加到已有频道，否则创建独立名称的
  导入频道。
- `--replace` 会先备份旧 `channels.json` 为 `channels.json.bak-时间戳` 再替换。
- 仅接受 `http://` / `https://` 直播源；请使用合法、明确允许第三方播放的源。
- 导入后执行 `bash run.sh --list-channels` 查看编号，再重启 MintTV，按编号和 `Enter` 确认起播。含有账号或访问令牌的清单请保存在自己的电脑上。

## 6. 音频、显示会话与环境检查

- 音视频输出使用系统 PipeWire 或 PulseAudio（通过 mpv 默认音频输出），音量/静音先在系统
  声音设置中确认输出设备和音量合适；MintTV 默认只控制应用内音量。
- `←`/`→` 和 `M` 共用于所有频道。mpv 用 FFmpeg 动态响度均衡和立体声输出，央视网页通过自己的 Firefox 音频流平滑调节响度。频道切入时检查音频输出，波动大的节目可能仍有音量差异。响度测量只计算当下音频电平并保存在内存中。
- 目标会话优先 **X11**（`echo $XDG_SESSION_TYPE` 应为 `x11`）。当前版本在 Cinnamon X11
  上验证；Wayland 下的 mpv 嵌入与叠加层尚未验证。
- 硬件解码默认 `auto-safe`（mpv 自动选择，失败时自动回落；重试时应用会显式切到软件解码）。
- 查看环境检查结果：

```bash
bash run.sh --check-env
```

- 如使用虚拟环境/自定义配置目录（仅测试或高级用途），可加 `--config-dir DIR`。

## 7. 卸载与恢复默认

- 移除源码版程序：删除整个 MintTV 项目目录（包括 `.venv`），并删除
  `~/.local/share/applications/minttv.desktop`；如配置了自启动，同时删除
  `~/.config/autostart/minttv.desktop`。
- 仅恢复默认设置/频道：退出 MintTV，备份并移走 `~/.config/minttv/settings.json` 或
  `channels.json`，然后运行 `bash run.sh --init-config` 或在下次启动时自动生成默认文件。
- 日志位于 `~/.local/state/minttv/`，可直接删除；下次运行会重新创建。

## 8. 许可证

MintTV 自有代码采用 [GNU GPL 第 3 版](../LICENSE)（`GPL-3.0-only`）。[授权声明](../NOTICE)也适用于 v0.1.8 原始安装包内的 MintTV 代码。该包中早期的许可待定说明已由这份声明取代。

从当前源码打包后，可在 `/usr/share/doc/minttv/` 中查看 `NOTICE` 和 `copyright`。第三方组件适用各自的许可条件。
