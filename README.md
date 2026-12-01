# CNTag

CNTag 是一款 Windows 与 macOS 桌面工具，DiscTag 的姊妹项目，用于把现有中文音乐库中被音译（拼音）或英文填写的标签与文件名，原位还原为正确的中文。

当前版本：**v0.1.2**

> 状态：早期开发，尚未发布正式版本。

## 功能

- 扫描整个音乐库：自动合并 `CD1` / `Disc 2` / `第2碟` 多碟目录；若同一文件夹平铺了同一艺人的多张专辑或散落单曲，自动按专辑拆组或切换至**艺人单曲批量匹配模式**；支持状态筛选、关键词过滤、右键打开目录、单张重扫以及“按单曲 / 指定艺人批量匹配”。查找文件和读取标签阶段显示进度，随时可以取消。
- 扫描结果按音乐库保存，下次打开自动恢复，已做的确认和编辑都在；再次扫描时可以只处理新增、有变动、未匹配和待重试的文件夹。扫描还在进行时，已经扫完的专辑就可以单独应用。
- 名称解析与多曲库：优先读取文件内嵌 `ISRC` / `MusicBrainz ID` / 条码精确直达，否则通过内置离线华语艺人别名表 + MusicBrainz / Wikidata 别名与多音系匹配（普通话拼音 + 港台威妥玛拼音 + 粤语拼音，如 `Dan Dan You Qing` → 淡淡幽情、`Hoi Fut Tin Hung` → 海阔天空；带声调、`lv` / `lu` / `lyu` 写法和多音字读法都能识别），默认 **MusicBrainz 优先 + iTunes 兜底**，并可在“曲库”下拉中按需切换 **QQ 音乐**、**酷狗音乐**、**Discogs** 等优先或单源模式；所有查询结果本地缓存，支持勾选“跳过已中文”加速混合音乐库扫描。曲库暂时无法访问时，没查全的专辑标为“待重试”，不会被当成“未匹配”。
- 按 `ISRC` / 曲号、多音系拼音标题、同一专辑各发行版上的英文与拼音标题、**音频时长指纹**把本地文件一对一对应到曲目；标签为空时用文件名里的曲号和标题补位。只有证据充分的行才会自动勾选：解析到的歌手与预期不符、曲目时长大面积冲突、多数曲目对不上，或某一行只凭曲号而时长明显不符时，不会自动勾选，而是列出候选专辑等待确认。
- 候选专辑显示封面、曲目列表、曲目数和时长吻合数；选中候选即可在下方预览它会带来的修改，双击、回车或点“使用此专辑”才采用。也可手动输入专辑名 / 歌手回车搜索。
- 标签对比表逐项显示原值 → 新值（开启重命名时实时预览新文件名），支持单行编辑、整张专辑批量编辑、按置信度一键筛选，以及“应用当前专辑”或全库批量应用。调整置信度阈值会重新勾选没有手动改过的行。
- 写入标题、歌手、专辑、专辑歌手、流派、曲号和碟号，可同时把文件重命名为 `NN - 标题.ext`（同目录多碟自动加 `D-NN` 前缀），并支持勾选“重命名文件夹”将专辑文件夹一并重命名为中文专辑名（自动避开根目录与混放目录）；支持 MP3、FLAC、M4A、OGG/Opus、WAV。
- 每次应用都会在写入之前记下修改前的标签、文件名与文件夹名，可在“撤销…”中随时还原（支持部分撤销后重试）。
- 繁体自动转简体（可关闭，只转换字形，不改写用词），iTunes 地区可选台湾、中国大陆、香港、日本、美国。
- 支持中文和英文界面：默认跟随系统语言，可点击右下角的 “English / 中文” 切换，切换后自动重启。
- 启动时后台检查 GitHub 最新 Release，发现更新时显示圆点；Windows 可自动下载并安装更新，macOS 可跳转到发布页。

快捷键：`Ctrl+O` 选择文件夹，`F5` 扫描，`F6` / `Shift+F6` 跳到下一张 / 上一张待确认的专辑，候选列表里按回车选用，`Ctrl+Shift+Enter` 应用当前专辑（随后自动跳到下一张待确认的专辑），`Ctrl+Enter` 应用全部已勾选的行。macOS 上 `Ctrl` 换成 `Command`。

## 下载与运行

发布页提供 Windows 安装包与免安装压缩包，以及 Apple Silicon、Intel Mac 的 macOS 构建：

[下载 Releases](https://github.com/pretenderlu/CNTag/releases)

Windows 用户可运行 `CNTagSetup-v0.1.2.exe` 完成安装，默认安装到 `%LOCALAPPDATA%\Programs\CNTag`，不需要管理员权限。安装器会创建开始菜单快捷方式，也可选择桌面快捷方式。也提供免安装 ZIP，解压后运行 `CNTag.exe` 并保留 `_internal` 目录。

macOS 构建使用 ad-hoc 签名，未经过 Apple Developer ID 签名和公证，首次打开时 macOS 会提示无法验证开发者。放行方法（只需一次）：

1. 将 `CNTag.app` 拖入“应用程序”文件夹，双击打开，在提示框中点“完成”。
2. 打开“系统设置 → 隐私与安全性”，在页面下方找到 CNTag 的提示，点“仍要打开”，再输入密码确认。

也可以在终端执行 `xattr -dr com.apple.quarantine /Applications/CNTag.app` 后再打开。

## 从源码运行

需要 Python 3.12 或更高版本。

```bash
python -m pip install -r requirements.txt
python main.py
```

Windows 和 macOS 均可使用以下命令构建桌面应用。构建前安装构建依赖：

```bash
python -m pip install -r requirements-dev.txt
python build_app.py
```

Windows 构建输出到 `dist/CNTag/CNTag.exe`；安装包用 Inno Setup 编译 `installer/CNTag.iss` 生成。`dist` 和 `build` 不会提交到仓库。

## 测试

```bash
python -m pip install -r requirements.txt ruff
ruff check .
python -m unittest discover -s tests -v
```

调整匹配或评分规则前后，可用回归语料对比自动勾选的准确率与召回率（说明见 `tests/corpus/README.md`）：

```bash
python scripts/eval_corpus.py -v
```

## 许可

本项目以 GPL-3.0-or-later 发布（`LICENSE`）。第三方组件声明见 `THIRD_PARTY_NOTICES.md`，许可文本在 `licenses/`。
