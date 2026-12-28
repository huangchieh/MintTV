# <img src="assets/logo/minttv-logo.svg" width="368" alt="MintTV">

**打开就能看，用普通键盘换台。** MintTV 是一款全屏网络电视播放器，内置 39 个频道入口，覆盖央视、四川卫视、成都台和其他地方台。首次使用无需准备播放列表。

## 下载 MintTV 0.1.8

按电脑系统选择一个安装包。也可以查看[完整发布说明](https://github.com/huangchieh/MintTV/releases/tag/v0.1.8)。

| 系统 | 安装包 | 校验文件 | 安装说明 |
|---|---|---|---|
| Windows 10（1809 起）或 Windows 11 · x64 | **[下载 EXE](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/MintTV-0.1.8-windows-x64-Setup.exe)** | [SHA-256](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/MintTV-0.1.8-windows-x64-Setup.exe.sha256) | [安装指南](docs/windows.md) |
| Linux Mint 22.x · Cinnamon X11 · amd64 | **[下载 DEB](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/minttv_0.1.8_amd64.deb)** | [SHA-256](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/minttv_0.1.8_amd64.deb.sha256) | [安装指南](docs/installation.md#deb) |
| macOS 15 及以上 · Apple 芯片 | **[下载 DMG](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/MintTV-0.1.8-macOS-arm64.dmg)** | [SHA-256](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/MintTV-0.1.8-macOS-arm64.dmg.sha256) | [安装指南](docs/macos.md) |

Windows 安装包未签名，Mac 应用使用本地签名，未经 Apple 公证。校验方法见各平台的安装指南。直播可用性受网络、地区、时段和节目授权影响。

## 第一次看电视

输入 `13` 再按回车看央视新闻，输入 `20` 看四川卫视，输入 `33` 看成都新闻综合。直接按回车可打开频道菜单。

- 启动即全屏。按一次 `Esc` 回到窗口继续看，再按一次 `Esc` 保存并退出。点最大化按钮或双击标题栏即可全屏。
- `↓` 增大台号，`↑` 减小台号，数字键直达频道，`← / →` 每次调节 1% 音量，`M` 静音，`Ctrl+Q` 退出。
- 换台时，上一台静音并定格，等新台出画后再切过去。左上角立即显示目标台号和名称，[字号为普通提示的 1.2 倍](docs/preview-channel-0.1.1.png)。画面出现后保留 15 秒，按 `I` 可以再看一次。
- 平时静音准备前后各一台。连续朝同一方向翻台时，按实际加载速度和电脑负载决定是否再多准备一台。卡顿时优先保证当前台。
- 退出后再次打开，自动回到上次成功播放的频道，并恢复音量和静音状态。
- 直播源失效时自动重试并切换备用源，重试期间仍可立即换台或退出。
- 支持导入用户自己提供的合法 M3U/M3U8 频道列表，也支持把单个 HLS 流附加到频道。

[完整按键表](#keys) · [默认频道](#channels) · [常见问题](docs/troubleshooting.md) · [开发与测试](DEVELOPMENT.md)

---

## 1. 快速开始

### macOS 磁盘映像

在 Apple 芯片 Mac 上双击 `MintTV-0.1.8-macOS-arm64.dmg`，将 **MintTV** 拖到右边的 **应用程序** 文件夹。推出磁盘映像，再从“应用程序”打开 MintTV。也可以用 `⌘Q` 退出。

0.1.8 修复了 Mac 左上角频道提示消失后残留阴影的问题。升级时先退出旧版，再替换应用，保留原有频道和设置。

应用自带播放器和运行库，使用本地签名，未经过 Apple 公证。首次打开提示、校验方法、实机验证范围和 `./build-macos.sh` 打包步骤见 [Mac 安装与打包指南](docs/macos.md)。

### Windows 安装包

双击下载好的 `MintTV-0.1.8-windows-x64-Setup.exe`，按向导安装。需要观看央视、四川卫视和成都台时，若安装程序提示缺少 WebView2，请选择联网补装。更新前按 `Ctrl+Q` 退出旧版，直接覆盖安装即可。

全屏时自动隐藏鼠标。按 `Esc` 返回窗口或用 `Alt+Tab` 切到其他程序时，鼠标会恢复。首次返回窗口时居中显示，最大为 1280×720，小屏幕会自动缩小。之后恢复本次打开时最后调整的大小和位置。再次启动时仍然全屏。

在 Linux Mint 开发机上运行 `./build-windows.sh` 可以重新生成安装包。详细步骤见 [Windows 安装、打包与验证](docs/windows.md)。下文的 deb、X11、Firefox 和 Bash 命令适用于 Linux 版。

### Linux Mint 安装包

在安装包所在目录运行以下命令，APT 会处理缺少的系统依赖。

```bash
sudo apt install ./minttv_0.1.8_amd64.deb
minttv
```

从旧版升级时，先按 `Ctrl+Q` 退出旧程序，再执行上面的安装命令。原有自选频道、音量和静音状态会保留。原 26 台重庆卫视从默认台表移除，其他台号不变。

也可以从应用菜单打开 **MintTV 电视**。如需自行打包，在项目根目录运行 `./build-deb.sh`，输出文件名中的版本号取自当前源码。打包过程不需要 `sudo`，不会安装程序或复制个人设置。
自定义输出位置、从源码版切换和卸载见[打包与安装](docs/installation.md#deb)。

### 获取源码与打包

```bash
git clone https://github.com/huangchieh/MintTV.git
cd MintTV
```

在 Linux Mint 22.x x86_64 开发机上，按上方安装指南准备对应平台的依赖。运行 `./build-windows.sh`、`./build-deb.sh` 或 `./build-macos.sh`，即可在本地 `dist/` 目录生成对应的安装包和 SHA-256 校验文件。

<a id="run-from-source"></a>
### 在 Linux Mint 上从源码运行

在项目根目录执行以下命令。

```bash
bash install.sh
bash run.sh
```

- `install.sh`：检测 Linux Mint / Python 3.12，安装缺失的 `mpv`、`libmpv2`、
  `fonts-noto-cjk`、Python venv 等系统依赖（需要管理员权限时通过 `sudo apt-get`），
  在项目内创建 `.venv`，安装 PySide6 与 python-mpv，初始化用户配置，生成桌面启动项并检查环境。
  重复运行不会覆盖已有频道列表或个人设置。
- 使用 `run.sh` 可以从任意工作目录全屏启动，支持包含空格的路径。

首次运行会生成用户配置：

- 配置目录：`~/.config/minttv/`（遵循 `XDG_CONFIG_HOME`）
  - `channels.json`：频道目录与直播源
  - `settings.json`：音量、超时、重连等设置
  - `keybindings.json`：按键映射
- 日志保存在 `~/.local/state/minttv/minttv.log`（遵循 `XDG_STATE_HOME`）。运行 `minttv --playback-stats` 或 `bash run.sh --playback-stats` 可查看最近一次的[切台和缓冲统计](docs/troubleshooting.md#playback-stats)。
- 随包默认配置位于项目的 `config/`，与个人运行数据分离。

旧版默认步长 5% 会自动改为 1%。原先自定义的其他步长仍保留。旧版按键文件中即使写着 `Escape` 退出，也会自动使用新操作。旧的 `F` 全屏切换绑定仍停用，无需重置文件。详见[安装与预加载说明](docs/installation.md#playback)和[0.1.7 退出操作测试](docs/test-report-0.1.7.md)。

**看四川台**　按 `2`、`0`、`Enter` 看四川卫视，按 `3`、`3`、`Enter` 看成都新闻综合。按 `↓` 接着看成都经济资讯。再次按 `Enter` 打开节目单，按 `↑` 或 `↓` 让高亮跟着方向移动，按 `Enter` 确认。

**看央视**　按 `1`、`Enter` 看综合频道，按 `1`、`3`、`Enter` 看新闻频道。用 Cinnamon X11 登录并装好依赖后，官网视频在 MintTV 内播放。切台时尽量保留上一帧，等目标频道的完整画面和声音就绪再显示。官网冷启动仍取决于网络和网站响应速度。按 `Esc` 回到窗口，再按一次退出。

在电视电脑上运行 `bash install.sh --autostart`，可以让 MintTV 在登录 Cinnamon 后自动启动并开始预加载。

所有频道共用同一档音量。轻按 `←` 或 `→` 调一格，按住半秒后每 0.25 秒再调一格，松开即停。默认每格 1%。按 `M` 静音或恢复。应用会平滑补偿频道响度差异，静音或低于门限的声音保持原有动态。

---

<a id="keys"></a>
## 2. 键盘操作

| 按键 | 正常播放 | 菜单 / 数字输入期间 |
|---|---|---|
| `↑` / `↓` | 台号减小 / 增大（首尾循环，跳过没有节目的台号） | 菜单内上移 / 下移高亮，不立即换台 |
| `PageUp` / `PageDown` | 台号减小 / 增大 | 清除数字输入、关闭菜单后换台 |
| `→` / `←` | 音量加 / 减 1%，按住可连续调节 | 保持调音功能 |
| `0–9`（主键盘及数字小键盘） | 输入频道号，右上角以大字显示；1.5 秒无输入后自动确认 | 追加数字，重启 1.5 秒计时器 |
| `Enter` / 小键盘 `Enter` | 打开频道列表 | 有数字时优先确认数字，否则播放高亮频道 |
| `Backspace` | 切回上一成功观看的频道 | 有数字时删除末位；无数字时切回上一频道 |
| `M` | 静音 / 恢复 | 同左 |
| `Space` | 暂停 / 继续（直播源支持时生效） | 同左；不支持时提示“当前直播源不支持暂停” |
| `I` | 显示当前台号和台名（左上角，15 秒后消失） | 同左 |
| `R` | 立即重连当前频道 / 重试失败的频道 | 同左 |
| `Esc` | 全屏时回到窗口，窗口中保存并退出。长按只算一次 | 关闭列表并取消未确认的台号，保持当前窗口模式 |
| `Ctrl+Q` 或右上角 `×` | 保存并退出程序 | 同样退出，未确认的台号不会生效 |

数字输入示例：

- 按 `1` 等待 1.5 秒 → 选择 1 台。
- 快速按 `1`、`3` → 选择 13 台（或按 `Enter` 立即确认）。
- 按 `3`、`8`、`Enter` 看成都少儿，按 `↓` 跳到 51 台兰州新闻综合，按 `↑` 回到 38 台。
- 输入已移除的台号（例如 39）时，台名右边会显示“39 台不存在”，原频道继续播放。禁用或无可用源的台会显示对应台号和“暂不可用”。

换台时，台号、台名与右侧的换台、缓冲、重连或重试提示使用相同字号。画面就绪后状态提示消失，台名保留 15 秒。按 `I` 可再次查看。音量、暂停提示仍在下方，输入的数字仍在右上角。

![1080p 下的左上角频道提示](docs/preview-status-0.1.1.png)

---

<a id="channels"></a>
## 3. 频道与直播源

### 3.1 直接选台

首次安装不需要找清单。已安装的电脑退出后重新运行 `bash run.sh`。按 `Enter` 看频道菜单，数字加 `Enter` 立即选台。下表为默认台号，个人已占用的号码保留。

| 台号 | 节目 |
|---|---|
| 20 四川卫视 | [央视频官方直播](https://www.yangshipin.cn/tv/home?pid=600002516) |
| 33、34、36–38 成都 | 33 新闻综合、34 经济资讯、36 影视文艺、37 公共、38 少儿。来自[成都广播电视台](https://www.cditv.cn/) |
| 27–28、31、51–52 周边 | 27 贵州卫视、28 云南卫视、31 西藏卫视、51 兰州新闻综合、52 兰州文旅 |
| 21–25 | 21 湖南卫视、22 浙江卫视、23 江苏卫视、24 东方卫视、25 北京卫视 |
| 32、60–63 | 32 广州综合、60 宜昌三峡综合、61 宜昌三峡旅游生活、62 东莞新闻综合、63 浙江国际 |
| 66 吉林 | 吉林影视 |
| 1 综合、6 电影、8 电视剧 | 优先使用央视频的[一套](https://www.yangshipin.cn/tv/home?pid=600001859)、[六套](https://www.yangshipin.cn/tv/home?pid=600001802)和[八套](https://www.yangshipin.cn/tv/home?pid=600001803)。首次加载失败或 18 秒内未就绪时，自动改试央视网同一频道。 |
| 9 纪录、14 少儿 | 使用央视网的[纪录频道](https://tv.cctv.com/live/cctvjilu/)和[少儿频道](https://tv.cctv.com/live/cctvchild/)。旧版的数字地址在加载时自动纠正。 |
| 其他央视台 | 通过[央视网](https://tv.cctv.com/live/)官网播放器播放。直播可用性受网络、地区和节目安排影响。 |

[0.1.7 退出操作验证](docs/test-report-0.1.7.md)覆盖快速按两次、长按和退出后的设置恢复。[0.1.6 窗口与升级验证](docs/test-report-0.1.6.md)记录了全屏、返回窗口、直播和台表迁移结果。[0.1.5 Windows 换台验证](docs/test-report-0.1.5.md)记录了延迟出画、方向键连按和官网直播暂停测试。[0.1.4 六套实播及台表升级验证](docs/test-report-0.1.4.md)记录了六套的播放、切台和时段限制处理。[0.1.3 央视实播与升级验证](docs/test-report-0.1.3.md)覆盖 1、8、9 和 14 台的画面、声音、静音恢复和旧目录兼容。

[0.1.0 地区台实测](docs/test-report-0.1.0.md)中，26 个直连台有 25 个测到画面变化和音频输出，32 台未起播。0.1.1 重点实测了央视一套、央视新闻、四川卫视、成都新闻综合和湖南卫视。个别台起播慢，直播可用性随网络和时段变化。详见[画面、切台和实播测试报告](docs/test-report.md)。

默认目录有 39 个台号。四川保留 20 台四川卫视和 33、34、36、37、38 台成都频道。升级后原 26 台重庆卫视从默认目录移除，其他台号保持原样。按 `↓` 从 25 台北京卫视到 27 台贵州卫视，从 34 到 36，从 66 回到 1。官网首次加载可能需要几十秒，也可能受网络和节目版权限制。按 `R` 可重试，或直接换台。成都各频道由成都广播电视台提供，与四川广电的省级频道分开。

### 3.2 自动更新与网络

启动时先使用本地配置和缓存，后台检查[央视官网目录信息](https://github.com/iptv-org/api)和[iptv-org 频道目录](https://github.com/iptv-org/iptv)。只接受与原有频道和服务地址匹配的更新，补充备用地址，保留个人选台和排序。成功后每 24 小时更新，失败保留缓存并按小时重试。台方换域名或停止服务时可能仍需更新程序。公开目录不代表节目授权，请遵守台方使用条件。

默认在播放器进程内让已验证的国内播放域名直连。GitHub 目录沿用环境代理，不更改系统或其他应用的代理设置。需要全部沿用系统代理时用 `MINTTV_USE_SYSTEM_PROXY=1 bash run.sh`。更多细节见[部署说明](docs/installation.md)。

### 3.3 导入 M3U / M3U8 频道列表

支持本地文件或 HTTP(S) URL，自动区分：

1. **多频道 M3U 列表**：按频道名称和常见电视台标识匹配目录，保留央视与地方卫视的已有编号。新频道优先使用清单中未占用的编号，其余使用空闲编号。频道号范围为 1–9999。
2. **单一 HLS 清单**：HTTP(S) 主清单或媒体清单作为一路流交给播放器。
   - 使用 `--channel N` 可把该流附加到指定频道；
   - 不指定 `--channel` 时创建一个独立名称的测试/导入频道（如“导入流 stream”），不会冒用 CCTV-1 等名称。

```bash
# 退出 MintTV 后，一次合并两份清单，优先使用本次导入的媒体地址
bash run.sh --import-playlist ~/下载/央视.m3u --import-playlist ~/下载/地方台.m3u --prefer-imported

# 把单一 HLS 流附加到 1 号频道
bash run.sh --import-playlist https://example.com/live/index.m3u8 --channel 1

# 用多频道列表替换现有频道列表（会先备份旧 channels.json）
bash run.sh --import-playlist ~/下载/频道.m3u --replace

# 查看当前频道及直播源数量
bash run.sh --list-channels
bash run.sh
```

只导入一份时写一次 `--import-playlist`。重复导入同一份清单会合并已有频道和源。
“已启用且有源”表示已配置媒体地址，能否起播以当前网络和节目时段为准。
观看时按 `↑`/`↓` 切台，`Enter` 打开频道列表，输入频道号后按 `Enter` 直达。

也可以直接编辑 `~/.config/minttv/channels.json`：

```json
{
  "channels": [
    {
      "number": 1,
      "name": "CCTV-1 综合",
      "category": "央视",
      "enabled": true,
      "sources": [
        "https://example.com/legal-cctv1-live.m3u8"
      ],
      "official_page": "https://tv.cctv.com/live/cctv1/"
    }
  ]
}
```

`sources` 是按优先级排列的媒体 URL 数组；仅接受 `http://` 或 `https://` 地址。
请只使用明确允许第三方播放、合法且可访问的直播源，遵守版权和各平台服务条款。
不要在播放列表中放入自己的私密凭据；日志中不会记录 URL 查询参数或访问令牌。

### 3.4 没有可用源时

当没有任何可播放频道时，应用会显示中文引导，说明配置文件位置和导入命令，
按 `Esc` 返回窗口，再按一次退出。也可以点 `×` 或按 `Ctrl+Q` 退出。

---

## 4. 常见问题与文档

- [docs/installation.md](docs/installation.md)：安装、重复安装、桌面启动项、可选开机自启动。
- [docs/architecture.md](docs/architecture.md)：架构与模块边界（英文技术文档）。
- [docs/troubleshooting.md](docs/troubleshooting.md)：黑屏、无声、直播源失效、配置恢复、日志。
- [docs/test-report.md](docs/test-report.md)：测试环境、命令、逐项验收结果与限制。
- [DEVELOPMENT.md](DEVELOPMENT.md)：开发阶段记录、技术决策、已知问题和路线图。

日志：`~/.local/state/minttv/minttv.log`（包含轮转，最多约 4 MB）。
遇到问题时先查看日志，并确认 `bash run.sh --check-env` 全部通过。

---

## 5. 项目结构

```text
MintTV/
  README.md / DEVELOPMENT.md / LICENSE / NOTICE
  pyproject.toml / requirements.txt
  install.sh / run.sh / main.py
  build-deb.sh / build-windows.sh / build-macos.sh
  debian/ / windows/ / macos/  # 各平台打包工具与依赖清单
  minttv/
    application.py          # CLI 与启动流程
    controller.py           # 状态机、切台、重试、数字输入、菜单、OSD 事件
    player/                 # 直连播放器和各平台的官网播放器
    channels/               # 频道模型、管理器、M3U/M3U8 解析与导入
    input/                  # 键值到内部动作的映射
    ui/                     # 主窗口、透明 OSD 叠加层、频道菜单、主题
    core/                   # 设置、路径、日志与脱敏
  config/                   # 随包默认配置（不随运行修改）
  assets/                   # 图标与 Logo
  tests/                    # pytest 自动化测试（模拟播放器 + 虚拟时钟）
  docs/                     # 安装、架构、故障排查、测试报告
```

---

## 6. 许可证与商业使用

MintTV 自有代码采用 [GNU GPL 第 3 版](LICENSE)（`GPL-3.0-only`，仅第 3 版）。[授权声明](NOTICE)同样覆盖 [v0.1.8](https://github.com/huangchieh/MintTV/releases/tag/v0.1.8) 的源码及三个平台安装包中的 MintTV 自有代码，取代该版本原有的许可待定说明。

- **允许商用和收费。** 任何人都可以按协议销售软件、提供安装、定制和技术支持。接收者仍有权按协议修改和再分发。
- **分发时保留开源权利。** 对外分发基于 MintTV 的修改版时，须保留相关声明、注明改动和日期，并按同一协议授权整个受覆盖的作品。分发二进制时，须按协议第 6 条向接收者提供或安排其获取完整的对应源码，包括所需的构建脚本。仅在内部使用的修改无需公开。
- **软件与节目授权分开。** 第三方组件各自适用原许可证。MintTV 的软件授权不授予电视节目、直播信号或第三方品牌的使用权。

完整条款见 [LICENSE](LICENSE)。各平台的依赖和构建说明见 [Linux](docs/installation.md)、[Windows](docs/windows.md) 和 [macOS](docs/macos.md) 指南。
