# MintTV 0.1.8 · Mac 安装与打包

适用于 **Apple 芯片 Mac（arm64），macOS 15 或更新版本**，包括 macOS 26。安装包不包含 Intel 版本。应用内置 Python、界面和直连播放器，官网频道使用系统 WebKit。观看时需要联网，无需单独安装播放器、浏览器插件或导入频道清单。

0.1.8 修复了开机和换台后左上角的残留阴影。频道名称和深色底板仍显示 15 秒。若此时音量条或菜单还在，播放器只清除频道提示。所有提示消失后，整个提示窗口都会隐藏。

## 安装与首次打开

1. [下载磁盘映像](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/MintTV-0.1.8-macOS-arm64.dmg)，双击 `MintTV-0.1.8-macOS-arm64.dmg`。如需核对文件，可一并下载 [SHA-256 校验文件](https://github.com/huangchieh/MintTV/releases/download/v0.1.8/MintTV-0.1.8-macOS-arm64.dmg.sha256)。
2. 将左边的 **MintTV** 拖到右边的 **应用程序** 文件夹。更新时先退出旧版，再替换应用。
3. 复制完成后推出磁盘映像。从“应用程序”打开 MintTV。

本版使用本地临时签名（ad hoc），没有 Developer ID 签名，未经过 Apple 公证。若首次打开时系统提示无法验证开发者，请先确认文件来源和校验值。只有确认可信时，才在“系统设置 → 隐私与安全性”中为 MintTV 选择“仍要打开”。如果提示文件已损坏、会损坏电脑，或校验失败，请停止安装。详见 [Apple 关于在 Mac 上安全打开 App 的说明](https://support.apple.com/zh-cn/102445)。

若要检查传输后的文件，请将磁盘映像和同名的 `.dmg.sha256` 文件放在同一目录。打开终端，在该目录运行以下命令。看到 `OK` 代表文件和校验清单一致。

```bash
shasum -a 256 -c MintTV-0.1.8-macOS-arm64.dmg.sha256
```

## 日常观看

首次启动默认全屏。内置 39 个频道，台号与 Windows、Linux 一致。可以直接输入 `1` 看央视综合，`13` 看央视新闻，`20` 看四川卫视，`21` 看湖南卫视，`33` 看成都新闻综合。具体节目能否播放还取决于网络、节目时段和电视台对浏览器播放的支持。

| 操作 | 效果 |
|---|---|
| `↓` / `↑` | 按台号递增或递减换台，自动跳过空号 |
| 数字键、回车 | 输入台号，按回车立即切换。没有输入数字时回车打开频道菜单 |
| `←` / `→` | 每次调整 1% 音量，长按连续调整 |
| `M`、`I` | 切换静音、显示频道信息 15 秒 |
| `Esc` | 优先关闭菜单或取消数字输入。全屏时退回窗口，窗口中再按一次保存并退出 |
| 绿色窗口按钮 | 进入或退出系统全屏 |
| `⌘Q`、`Ctrl+Q`、红色关闭按钮 | 保存设置并退出 |

个人设置、按键和台表位于 `~/Library/Application Support/MintTV/`。日志和频道更新缓存位于 `~/Library/Logs/MintTV/`。替换应用不会覆盖这些文件。要卸载，先退出 MintTV，再将“应用程序”中的 MintTV 移到废纸篓。

## 排查问题

安装后可以在终端执行以下只读命令，检查版本、运行库、台表与换台统计。

```bash
tv=/Applications/MintTV.app/Contents/MacOS/MintTV
"$tv" --version
"$tv" --check-env
"$tv" --list-channels
"$tv" --playback-stats
```

如果直连台能看而官网台一直无法播放，先看 `--check-env` 的 WebKit 检查结果，再确认同一时段官网是否对 Mac 开放播放。程序沿用默认台表的备选入口，无法保证受限制的节目始终可看。

## 在 Linux Mint 上重新打包

构建机为 Linux Mint 22.x x86_64。使用已安装 PySide6 的 Python 3.12 或更新版本，默认选择项目的 `.venv/bin/python`。需要 `build-essential`、`zlib1g-dev`、`clang-16`、`llvm-16`、`lld-16`、`libarchive-tools`、`hfsprogs`、`7zip`、`curl`、`dpkg`、`tar` 和 `fonts-noto-cjk`。若已安装带 `rust-lld` 的 x86_64 Rust 工具链，可直接用它提供的 Darwin 链接器。确保 `mkfs.hfsplus` 和 `fsck.hfsplus` 在命令搜索路径中。

在项目根目录运行一次即可生成磁盘映像和校验文件。

```bash
./build-macos.sh
(cd dist && sha256sum -c MintTV-0.1.8-macOS-arm64.dmg.sha256)
```

- 首次运行按 [依赖清单](../macos/dependencies.json) 下载并校验文件，缓存到 `build/macos/cache/`。之后可用 `./build-macos.sh --offline` 离线重建。打包无需挂载磁盘或安装系统软件。
- 版本来自 `pyproject.toml`，并与 `minttv/__init__.py` 比对。包内只复制项目默认配置、程序和运行库。
- 脚本编译原生 arm64 启动器，从 Python、PySide6 与 PyObjC 安装包中提取需要的组件，生成橘色图标和 Finder 拖放界面。签名及打包工具不会复制进应用。
- 脚本校验 Mach-O 架构、最低系统版本、动态库依赖、签名数据与资源清单。生成压缩的 HFS+ 磁盘映像后，独立解码并比对整个分区，再逐文件比对解出的应用和符号链接。
- 如需保留构建过程中的应用，可用 `./build-macos.sh --offline --stage build/macos/review/MintTV.app`，目标目录须尚未创建。可用 `.venv/bin/python macos/verify.py build/macos/review/MintTV.app` 复核。

## 许可证

MintTV 自有代码采用 [GNU GPL 第 3 版](../LICENSE)（`GPL-3.0-only`）。[授权声明](../NOTICE)也适用于 v0.1.8 原始磁盘映像内的 MintTV 代码，取代其中的许可待定说明。

从当前源码打包后，可在 `MintTV.app/Contents/Resources/licenses/` 中查看 `MintTV-NOTICE.txt` 和 `MintTV.txt`。第三方组件的声明和来源见 [Mac 组件说明](../macos/notices.txt)和[依赖清单](../macos/dependencies.json)。

## 本次验证范围

2026-12-28 在 Linux 构建机上验证 0.1.8。下表将本次检查和沿用的 0.1.7 播放测试分开列出。

| 检查 | 结果 |
|---|---|
| 回归测试 | 397 项通过，含 12 项 Mac 专项测试 |
| 频道提示 | 对照 0.1.7 和 0.1.8 的提示窗口。模拟开机显示央视一套，再换到央视新闻和四川卫视。新版三次到期后均无可见像素，窗口已隐藏，定期同步位置也没有重新显示它。检查了 Qt 禁用投影的标志 |
| 同时显示多条提示 | 音量条显示期间，频道提示到期后的整幅提示图与只显示音量时逐像素一致。菜单、数字、暂停、缓冲等提示仍可单独显示和消失 |
| 磁盘映像 | 约 37.1 MiB，HFS+ 检查通过，解出的应用与打包前一致。106 个原生文件均为 arm64 |
| 0.1.7 启动器 | 用 Linux 版 CPython 3.14 和同一份 C 入口、包内标准库及业务代码，验证中文与空格路径、初始化和 39 个频道的读取 |
| 0.1.7 直连媒体 | 从镜像取出播放器代码，在 Linux Qt 离屏环境用本地 HLS、FLV 测试片完成 4 次预热切换。画面颜色、音轨、定格、暂停恢复正常，静音时测试输出为 −120 dBFS |
| 0.1.7 官网播放器脚本 | Linux WebKitGTK 本地视频测试通过，覆盖预加载静音、视频替换、全屏鼠标样式、滚动条、缩放及暂停恢复 |

当前构建环境没有 Apple 芯片 Mac，无法观察 macOS 合成器实际绘制的阴影，也没有在 Mac 上验证 0.1.8 的原生窗口和直播。开发环境中运行 `python3 tests/desktop_macos_osd.py` 可以复查三个频道的显示及隐藏。使用 Mac 原生 Qt 平台时，脚本还会读取提示窗口的 `hasShadow` 属性。该测试使用本地模拟频道，约需 47 秒。

在 Apple 芯片 Mac 上，可从项目根目录运行下列命令检查原始映像。脚本只读挂载磁盘，调用系统自带的 `hdiutil` 和 `codesign`，并使用单独的临时设置检查应用和频道。该脚本不会安装应用，也不会更改系统安全设置。

```bash
bash tests/check_macos.sh dist/MintTV-0.1.8-macOS-arm64.dmg
```

实机验收还需在安装后切换 1、13、20、21 和 33 台，检查画面、声音、后台静音、全屏鼠标、绿色按钮、两次 `Esc` 以及重新启动后恢复的频道和音量。
