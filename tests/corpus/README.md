# 回归语料

`tests/test_corpus.py` 会把这里的每个用例回放给匹配器，要求：没有任何一行被错误地自动勾选；每个用例的召回率不低于它声明的 `min_recall`（默认 1.0）。调整评分规则或阈值前后，先跑：

```bash
python scripts/eval_corpus.py -v
```

## 用例格式

专辑用例（默认）：一组本地文件对一张候选专辑，走 `build_rows` 和扫描器的弱匹配判定。

```json
{
  "note": "这个用例要守住什么",
  "base_confidence": 0.9,
  "threshold": 0.6,
  "min_recall": 1.0,
  "album": {
    "name": "叶惠美", "artist": "周杰伦", "source": "曲目表出处",
    "tracks": [{"cd": 1, "no": 3, "name": "晴天", "duration": 269.75, "aliases": ["Sunny Day"]}]
  },
  "files": [
    {"name": "03 - Qing Tian.flac",
     "tags": {"title": "Qing Tian", "artist": "Jay Chou", "tracknumber": "3"},
     "duration": 269.9,
     "expect": [1, 3]}
  ]
}
```

- `expect` 是这个文件真正对应的曲目 `[碟号, 曲号]`；专辑里没有它对应的曲目（或整张专辑就是错的）时写 `null`，表示这一行不该被自动勾选。
- `duration` 可以是 `null`；`tags` 可以为空，此时只有文件名可用。
- 可选的 `"disc_folder": 2` 表示文件位于 `CD2` 之类的子文件夹，此时 `name` 带着子文件夹（`CD 02/01 xx.flac`）。
- 可选的 `"ids"` 是文件内嵌的标识（`{"isrc": "…", "barcode": "…"}`），曲目上可选的 `"isrcs"` 是曲库给出的 ISRC 列表。

逐曲用例（`"kind": "songs"`）：一个文件对一组搜索结果，走 `find_top_song`。`expect` 是正确结果在 `hits` 里的下标，或 `null`。

## 现有用例的来源

- 《叶惠美》《七里香》的曲目名、时长和各发行版上的别名取自 MusicBrainz（`album.source` 里有 release group ID），经过本程序的归一化。
- 除下面的真实用例外，本地文件的标签和文件名是按常见写法构造的，不是真实音乐库的快照；标注 `synthetic` 的专辑也是构造的。它们是照着已经修过的问题写的，只能防止回退。
- `note` 以“真实音乐库”开头的用例（方大同、张敬轩、汤令山、李荣浩）由 `scripts/snapshot_album.py` 从真实下载的专辑生成：标签、文件名、时长和内嵌标识原样保留，曲目表取自 MusicBrainz（`album.source` 里是 release ID），`base_confidence` 是扫描时专辑解析的得分，每个 `expect` 都逐条核对过。

## 添加真实用例

```bash
python scripts/snapshot_album.py "D:\Music\某张专辑" --source musicbrainz --id <release id> --confidence <扫描时的专辑得分> -o tests/corpus/某张专辑.json
```

脚本读取文件夹里的标签和时长，取回指定专辑的曲目表，并按当前匹配结果预填 `expect`。预填值只是起点：逐个核对后再提交，尤其是匹配器出错的那几行——那正是值得收进语料的用例。文件名和标签会原样写进仓库，提交前确认其中没有不想公开的内容。
