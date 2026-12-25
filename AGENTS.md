# CNTag 项目说明

CNTag 是 DiscTag 的姊妹应用，用于把现有中文音乐库中被音译（拼音）或英文填写的标签与文件名原位还原为中文。

## 测试
- `python -m unittest discover -s tests -v`
- `ruff check .`（规则见 `ruff.toml`，只检查真实错误）。
- 每个测试文件开头 `import _isolate`：把 `CNTAG_CONFIG_DIR` 指向临时目录，避免测试写入真实的设置、撤销记录、扫描会话和缓存，并关闭请求限速（`cntag.http.pacing_enabled`）。测试不得访问网络。
- 回归语料在 `tests/corpus/`（格式与来源见其中的 `README.md`），`tests/test_corpus.py` 要求没有任何一行被错误地自动勾选、各用例召回率不回退。改动匹配、评分或阈值前后运行 `python scripts/eval_corpus.py -v` 对比准确率与召回率；用 `scripts/snapshot_album.py` 把真实专辑文件夹做成新用例。
- `scripts/make_icon.py` 用 Pillow 生成 `assets/icon.png/.ico/.icns`。
- 打包自检：`python build_app.py` 构建后会运行 `<应用> --self-test`（`cntag/selftest.py`，离线、只用临时目录），任何一项失败构建即失败；从源码可用 `python main.py --self-test` 运行。打包后的程序与源码的差别主要在随包数据文件（图标、zhconv 字典、pypinyin 数据、CA 证书），缺失时程序能启动、扫描时才报错，单元测试发现不了。新增在运行时才读取数据文件的依赖时，在 `CNTag.spec` 的 `datas` 中收集（如 `collect_data_files("zhconv")`），并在 `selftest.py` 里加一项检查。

## 代码结构
- 无界面逻辑：`textutil`（CJK / 拼音 / 简繁 / `name_match_score` / 比较专辑名用的 `album_name_score` / `artists_match` / `looks_like_pinyin`）、`romanization`（离线华语艺人别名表、威妥玛拼音与粤语拼音匹配）、`tags`（`read_audio` 一次打开读出标签、时长与内嵌标识并按大小和修改时间缓存；`read_tags` 始终读盘；写标签与重命名分两步；WAV 用 ID3 帧）、`library`（遍历、多碟合并、同目录多专辑拆组与艺人单曲识别，支持进度回调与取消）、`resolve`（名称解析、艺人曲库与候选；`SOURCES` 是曲库注册表）、`matching`（文件对应曲目、文件名补位、时长指纹、单曲目录匹配、逐曲搜索结果打分、生成行与置信度；不联网；自动勾选规则只在 `auto_check` 一处）、`scanner`（`scan_album` / `scan_artist_singles` / 逐曲搜索 `scan_folder_per_track` / `candidate_rows` / `album_match_is_weak`）、`history`（应用与可重试撤销）、`session`（扫描会话的保存、恢复与增量重扫计划）、`workspace`（`Workspace`：专辑列表及其上不需要窗口的逻辑——已勾选的行、状态与筛选、待确认导航、文件夹重命名、应用与撤销后的结果同步、阈值回溯）、`models`。
- 曲库客户端：`catalog_musicbrainz`（ISRC / MBID / Barcode 直查、Release-Group 中文发行版曲目表、同组其他发行版的标题并入别名、Cover Art Archive 封面，缓存前先瘦身）、`catalog_qq`（QQ 音乐 `musicu.fcg`）、`catalog_kugou`（酷狗移动端接口；两者的专辑解析、候选和艺人曲目共用 `catalog_store`）、`catalog_discogs`（Discogs 官方 API、实体 CD/条码/多碟解析）、`catalog_itunes`（多区早停，按每分钟 20 次主动限速）、`encyclopedia`（MusicBrainz / Wikidata）+ `cache`（sqlite，`lookup` 区分有结果与空结果的有效期，每天清理一次过期记录）。请求层的共用部件在 `http`：`http_session()`、`RateLimiter`、`Cooldown`、`note_failure()`、`cancelled(cancel)`，以及 `fetch_cached()`（带缓存、冷却和一次重试的 JSON 请求，QQ / 酷狗 / Discogs 都用它；客户端只提供发送请求的闭包和把响应拆成结果的 `unwrap`）。
- 数据模型：`models.Row`（对比表的一行）和 `models.Track`（曲库曲目）是带 `slots` 的 dataclass。固定字段用属性访问（`row.apply`、`row.file`、`row.confidence`、`row.manual`）；按名字取的标签字段用下标（`row[f"new_{field}"]`、`track.get("duration")`），不存在的字段读写都会报 `KeyError`。从会话文件或测试数据构造用 `Row.from_dict` / `Track.from_dict`；由专辑和曲目表构造候选用 `Candidate.from_album`，曲目排序用 `track_order`。专辑信息（`Album`）仍是 dict。
- 新增曲库：写好客户端后在 `resolve.SOURCES` 里登记它支持的能力（解析专辑、曲目表、搜歌、候选、艺人曲目、按标识直查、艺人曲库候选），把键加入 `models.KNOWN_SOURCES`，在 `ui/options.py` 加预设和名称；其他地方不按曲库名分支。客户端在“没问成”（被拒、超时、冷却中）时调用 `note_failure()`，在“问了但没有”时照常返回空并缓存——扫描据此把专辑标成“待重试”而不是“未匹配”。瞬时失败不得写入缓存。
- 匹配与置信度：行的置信度由匹配方法决定；只凭曲号、顺序、时长的行在专辑本身未被文件佐证（过半文件有标识、标题或时长证据）时不高于专辑解析得分。`UNCONFIRMED_CONFIDENCE`（0.25）低于可选的最低阈值，用于“给出建议但绝不自动勾选”的情况（曲号与时长冲突、多碟曲号歧义、文件编号与曲目表不一致时只凭曲号、逐曲搜索缺少标题证据）。比较专辑名一律用 `album_name_score`：两边都写了年份但没有相同的年份，或本地的专辑名标明现场版（Live、演唱会）而曲库的专辑名没有，就当成不同的专辑。繁转简用 zhconv 的 `zh-hans`（只换字形），不要用 `zh-cn`（会改写词汇）。
- 撤销日志：`history/<时间>.jsonl`，一行一个事件，写文件之前先追加该文件的旧标签（预写），重命名、撤销等状态变化继续追加；`load_history()` 回放得到当前状态。旧版的单文件 JSON 日志仍可读取和撤销。标签写入成功但重命名失败的文件算已写入，同时列入失败清单。
- `cntag/app.py` 的 `CNTagApp` 只负责启动、线程调度（`_run_async` / `_post`，后台线程不得直接调用 Tk）、设置与退出；专辑列表、选中项、音乐库路径以及扫描 / 应用标志都放在 `self.workspace` 上（`app.albums` 等是转发到它的属性，`app.busy` 表示正在扫描或应用；取选中的专辑用 `workspace.selected()`），界面 mixin 只管控件，涉及结果列表的判断和更新委托给 `Workspace`，这部分逻辑在 `tests/test_workspace.py` 里不依赖 Tk 测试；界面按职责拆成 `cntag/ui/` 下的 mixin：`layout`、`theme`、`options`、`library`、`candidates`、`compare`、`apply`、`keyboard`、`session`、`updates`，共享常量与辅助函数在 `ui/common.py`。
- 扫描会话按音乐库保存在 `<设置目录>/sessions/`：扫描结束、应用或撤销之后以及每 20 秒有改动时保存，打开音乐库时恢复。每个结果带有其文件的签名（文件名、大小、修改时间），签名不符的结果被丢弃并重扫。`_start_scan(incremental=True)` 只扫新增、有变动、未匹配、出错和待重试的文件夹；用户入口是 `_request_scan()`（已有结果时先询问）。
- 非界面模块：`settings`（settings.json 路径、读取与保存）、`fsutil`（原子写文件、Windows 短暂文件锁重试、重名时加序号）、`updates`（GitHub Release 检查与安装包下载）、`i18n`、`windowing`（Windows 原生窗口样式）、`rounded_panel` / `rounded_style`（圆角控件样式）。
- 界面文字一律以中文原文写成 `tr("中文 {0}", 值)`，英文译文在 `cntag/locales/en.py`。新增或修改文案时同步更新译文；`tests/test_i18n.py` 会检查缺失、多余和占位符不一致。不要在模块级（导入时）调用 `tr()`，需要本地化的常量写成函数。语言在 `main.py` 导入界面模块之前确定，切换后需重启。
- 测试中 mock 界面模块时，patch 目标要指向实际使用该名称的模块。

## 版本号
- 唯一来源：`cntag/__init__.py` 的 `__version__`。`CNTag.spec`、`installer/CNTag.iss` 和各处 User-Agent 都从这里读取。
- README 中的版本文字（"当前版本"和安装包文件名）需要手动同步；`tests/test_release.py` 会在不一致时失败。

## 发布流程（本地构建 Windows）
1. 修改 `__version__` 和 README，跑通测试与 ruff，提交并推送 main，等待 `Tests` 工作流通过。
2. 本地构建统一用 Python 3.12（与 CI 一致，Tk 8.6）：`py -3.12 -m venv .venv312`，`.venv312\Scripts\python -m pip install -r requirements-dev.txt`，`.venv312\Scripts\python build_app.py`（输出 `dist/CNTag`），在 `dist` 下打包 `CNTag-Windows-x64.zip`（顶层为 `CNTag/`），`"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer\CNTag.iss` 生成 `dist/installer/CNTagSetup-v<版本>.exe`。本机已安装 CNTag 时不要运行安装包做验证（同一 AppId 会覆盖或卸载现有安装），直接验证 `dist/CNTag/CNTag.exe`。
3. 推送附注 tag `v<版本>`（tag 信息为 `CNTag v<版本>`），`gh release create v<版本> --draft` 上传以上 2 个 Windows 资产，按以往格式填写发布说明（只写 Windows 下载项即可）；核对后发布。草稿和预发布不会触发应用内更新。
4. 发布后 `Release` 工作流（`on: release: published`）自动在 macOS（Apple Silicon / Intel）上构建、ad-hoc 签名并生成 `CNTag-macOS-AppleSilicon.dmg` / `CNTag-macOS-Intel.dmg`，上传到该 Release，并在发布说明的下载列表中补上两项和签名提示。失败时可在 Actions 中手动运行 `Release`，输入标签重跑。
5. 自动更新要求 Release 资产带有 GitHub 的 `sha256` digest（上传后自动生成），发布后用 `check_for_updates("<旧版本>")` 验证。

## 许可
- 项目本身为 GPL-3.0-or-later（`LICENSE`）。
- Mutagen 为 GPL-2.0-or-later，打包后的应用整体须以 GPL 兼容方式分发。第三方声明见 `THIRD_PARTY_NOTICES.md`，许可文本在 `licenses/`，由 `CNTag.spec` 打包进应用。
