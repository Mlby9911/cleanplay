# cleanplay · 本地纯净播放器

**绕开成人 tube 站点的点击广告劫持（tab-under），用你自己的浏览器原生播放器看片。**

单文件、零依赖（纯 Python 标准库）、移动端优先。服务端抓页面 → 抽出真实 `mp4` 直链 → 吐出一个干净的 HTML5 播放页；**不加载站点任何脚本**，所以没有弹窗、没有跳转、没有前贴片。

```
python3 cleanplay.py --site sites/kinktsy.json --port 8088
# 手机浏览器打开 http://127.0.0.1:8088/
```

---

## 它解决的问题

很多免费 tube 站（KVS 系 CMS + Adok/ExoClick/Adsterra 变现）在点击时做这样的事：

```js
// 伪代码，表达的是这类站的通用手法
el.addEventListener('click', function (e) {
  var w = window.open(el.href, '_blank');   // ① 先开一个广告新标签
  if (!w) return;                            // ② 弹窗被拦？那才走正常跳转
  e.preventDefault();
  setTimeout(function () { location.href = adUrl; }, 300);  // ③ 当前标签被导去广告
}, true);
```

广告落地页再用反向 tab-under 把原页面带回来（URL 上多个标记参数）。用户看到的现象就是：

- 点封面 →「页面刷新了一遍」，视频却始终没开始
- 播放按钮点下去像没反应，或者跳到一个完全无关的推广页
- 开了 VPN / 广告拦截之后更明显：拦截把脚本打成半死，播放器初始化失败，只剩黑屏

`cleanplay` 不去和广告脚本打架，而是**绕开整个前端**：直接读页面里的 `data-sources` / JSON-LD `contentUrl`，把 mp4 交给原生 `<video>`。

## 特性

| 功能 | 说明 |
|---|---|
| 分类首页 | 适配器里的分类表（含中文译名）渲染成卡片墙，点一下进列表 |
| 列表页 | 封面 + 时长 + 播放量，`page/N/` 翻页，`?sort=` 排序 |
| 播放页 | 原生 `<video>`、画质切换、`⬇ 下载 mp4`、标签可点 |
| 代理下载 | `/mp4?u=<base64>`，Range 透传，可断点续传 |
| 缓存 | 内存 + 磁盘双层，看过的页面 0 秒开（`.cache/`） |
| 抗抖动 | 并发竞速抓取（同时发 2 个请求取先成功的）、会话 Cookie、后台预取下一页、上游挂了退回旧页 |
| **搜索** | 站内搜索，分页、可翻页；**中文自动译成英文再搜**（词表 190+ 条） |
| 适配器 | 站点差异全在 `sites/*.json`，换站不改代码 |

## 路由

| 路径 | 作用 |
|---|---|
| `/` | 分类首页 |
| `/list?u=/category/bondage/` | 列表页 |
| `/list?u=/category/bondage/page/2/` | 翻页 |
| `/list?u=/category/bondage/&sort=trending` | 排序（上游慢会自动退回默认） |
| `/v/2184229` | 播放页 |
| `/mp4?u=<base64>` | 代理下载 |
| `/search?q=<词>&x=0\|1` | 搜索；`x=1` 强制先译成英文，`&p=N` 翻页 |
| `/terms` | 中文词表，点一条直接用对应英文搜 |
| `/go?q=<链接或ID>` | 跳转 |

## 中文搜索为什么需要一个按钮

大多数 tube 站只有英文标题和英文标签，中文查询基本等于没查。实测（2026-12）：

```
/search/业余亚洲束缚/  ->  24 条，和中文无关（就是一份默认兜底列表）
/search/amateur asian bondage/  ->  24 条，标题真的都对得上
两组结果 ID 交集 = 0
```

所以 `cleanplay` 在输入框旁边放了一个「译成英文再搜」：把中文按词表拆词、逐段替换成站内能命中的英文，结果页顶部会把映射过程摊开给你看，比如

```
业余亚洲束缚  ->  amateur asian bondage
中文映射：业余 → amateur · 亚洲束缚 → asian bondage
```

词表在 `sites/<name>.zh.json`，纯 JSON，加一行就多一个词：

```json
{ "map": { "束缚": "bondage", "熟女": "milf", "绳缚": "shibari" } }
```

匹配是**长词优先**：`亚洲束缚` 会整段命中，不会被拆成 `亚洲` + `束缚`。不认识的中文原样保留，不会把句子吞掉。

## 自己加一个站点

复制 `sites/kinktsy.json` 改字段即可，不用碰代码：

```json
{
  "name": "example",
  "base": "https://example.com",
  "video_path": "/video/{id}/",
  "player_regex": "<div id=\"player\"([^>]*)>",
  "list_regex": "/video/(\\d+)",
  "sources_attr": "sources",
  "tags_attr": "vast",
  "categories": "example.categories.json",
  "sorts": [["", "推荐"], ["trending", "热门"]],
  "quick_links": [["束缚", "/category/bondage/"]],
  "prewarm": ["/category/bondage/"]
}
```

- `sources_attr` —— 容器上哪个 `data-*` 属性装着 `{"720": "url", ...}` 的 JSON
- 找不到 `sources_attr` 时自动退回页面里的 JSON-LD `contentUrl`
- `categories` —— `[{"url": "/category/x/", "name": "X", "zh": "中文名", "count": 123}]`
- `search_path` / `search_page_path` —— 搜索 URL 模板，`{q}` 查询词、`{n}` 页码；不配就没有搜索
- `zh_dict` —— 中英词表文件名，相对 `sites/`；不配就只有英文搜索

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试只用 `fixtures/` 里的合成页面，**不联网**，也不含任何真实站点内容。

## 设计取舍

- **不内置任何媒体内容、不缓存视频**，只做一次性的 URL 解析与流式代理
- 默认串行低并发、缓存 15 分钟、翻页才预取一页 —— 不要把目标站当靶子刷
- 不解密 DRM、不绕过付费墙；只处理公开可播的 `<video>` / mp4 源
- 代码里没有站点凭据，也不收集任何使用数据

## 免责声明

本项目只做客户端渲染层的清理，不含、不托管任何第三方内容。使用者需自行确认目标站点的服务条款与所在地法律，并对自己的使用行为负责。

## License

MIT —— 见 [LICENSE](LICENSE)。
