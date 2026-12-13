# 适配器说明

每个 `*.json` 描述一个站点的抓取规则，`cleanplay.py` 不认识具体站点。

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 是 | 站点标识，用于缓存目录 |
| `base` | 是 | 站点根地址，`Referer` 也用它 |
| `video_path` | 是 | 视频页路径模板，`{id}` 占位 |
| `list_regex` | 是 | 从列表页链接抽视频 ID 的正则，第 1 个捕获组是 ID |
| `player_regex` | 否 | 定位播放器容器并捕获属性串，默认 `<div id="player"([^>]*)>` |
| `sources_attr` | 否 | 容器上装着 `{"720":"url"}` 的 `data-*` 名，默认 `sources` |
| `tags_attr` | 否 | 装着标签 JSON 的 `data-*` 名（取 `k` 字段） |
| `categories` | 否 | 分类表文件名，相对 `sites/` |
| `sorts` | 否 | `[["", "推荐"], ["trending", "热门"]]` |
| `quick_links` | 否 | 首页快捷入口 `[["束缚", "/category/bondage/"]]` |
| `prewarm` | 否 | 启动时后台预取的路径 |
| `headers` / `ua` / `lang` | 否 | 覆盖默认请求头 |
| `cache_dir` | 否 | 缓存根目录，默认 `.cache` |

新增站点请只提交**配置与解析规则**，不要提交抓下来的页面、封面或视频。
