#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cleanplay — 本地纯净播放器：绕开成人 tube 站的点击广告劫持。

单文件、零依赖（只 stdlib）。服务端抓取页面、抽出真实 mp4 直链，用你自己浏览器
的原生 <video> 播放；不加载站点脚本，所以没有弹窗、没有 tab-under 跳转。
站点差异全部放在 sites/*.json 适配器里。

    python3 cleanplay.py --site sites/kinktsy.json --port 8088

路由：
    /                       分类首页（中文卡片）
    /list?u=/category/x/    列表页（翻页 page/N/、排序 &sort=）
    /v/<id>                 播放页（画质切换 + 下载 + 标签）
    /mp4?u=<base64 url>     代理下载（Range 透传）
    /go?q=<链接或 ID>        跳转

MIT License.
"""
import argparse, base64, gzip, hashlib, html, json, os, queue, re, sys, threading, time
import urllib.parse, urllib.request, http.cookiejar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
UA_DEFAULT = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36")

# ---------------------------------------------------------------- 站点适配器
class Site:
    def __init__(self, cfg, path):
        self.cfg = cfg
        self.path = path
        self.name = cfg.get("name", "site")
        self.base = cfg["base"].rstrip("/")
        self.ua = cfg.get("ua") or UA_DEFAULT
        self.headers = cfg.get("headers") or {}
        self.lang = cfg.get("lang", "zh-CN")
        self.video_path = cfg.get("video_path", "/video/{id}/")
        self.list_re = re.compile(cfg.get("list_regex", r"/video/(\d+)"))
        self.sorts = cfg.get("sorts") or [["", "推荐"], ["trending", "热门"]]
        self.base_dir = os.path.dirname(os.path.abspath(path))
        self.categories = self._load_categories(cfg.get("categories"))
        self.by_slug = {c["url"].strip("/").split("/")[-1]: c for c in self.categories}
        self.cache_dir = os.path.join(HERE, cfg.get("cache_dir", ".cache"), self.name)
        os.makedirs(self.cache_dir, exist_ok=True)
        self._cache = {}
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.search_path = cfg.get("search_path")            # 例："/search/{q}/"
        self.search_page_path = cfg.get("search_page_path", "/search/{q}/page/{n}/")
        self.zh_map, self.zh_block = self._load_zh(cfg.get("zh_dict"))

    def _load_categories(self, rel):
        if not rel:
            return []
        for cand in (os.path.join(self.base_dir, rel), os.path.join(HERE, rel)):
            if os.path.exists(cand):
                try:
                    return [c for c in json.load(open(cand, encoding="utf-8")) if c.get("url")]
                except Exception:
                    pass
        return []

    # -------- 网络（带缓存 / 竞速 / 磁盘兜底）
    def fetch(self, url, timeout=20):
        h = {"User-Agent": self.ua, "Accept": "text/html,application/xhtml+xml,*/*",
             "Accept-Language": self.lang, "Connection": "close"}
        h.update(self.headers)
        if self.base in url:
            h["Referer"] = self.base + "/"
        return self.opener.open(urllib.request.Request(url, headers=h), timeout=timeout)

    def _race(self, url, n=2, timeout=20):
        q, errs = queue.Queue(), []

        def one():
            try:
                r = self.fetch(url, timeout=timeout)
                d = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    d = gzip.decompress(d)
                q.put(("ok", d.decode("utf-8", "replace"), r.geturl()))
            except Exception as e:
                q.put(("err", e, None))

        ths = [threading.Thread(target=one, daemon=True) for _ in range(n)]
        for t in ths:
            t.start()
        deadline = time.time() + timeout + 5
        for _ in range(n):
            try:
                kind, val, final = q.get(timeout=max(0.1, deadline - time.time()))
            except queue.Empty:
                break
            if kind == "ok":
                return val, final
            errs.append(val)
        raise errs[-1] if errs else TimeoutError("all attempts timed out")

    def page(self, url, tries=3, ttl=900):
        hit = self._cache.get(url)
        if hit and time.time() - hit[0] < ttl:
            return hit[1], url
        dp = os.path.join(self.cache_dir, hashlib.md5(url.encode()).hexdigest() + ".html")
        last = None
        for i in range(tries):
            try:
                txt, final = self._race(url, n=2 if i == 0 else 1)
                self._cache[url] = (time.time(), txt)
                try:
                    open(dp, "w", encoding="utf-8").write(txt)
                except OSError:
                    pass
                return txt, final
            except Exception as e:
                last = e
                time.sleep(0.8)
        if os.path.exists(dp):                      # 上游挂了就先给旧页
            return open(dp, encoding="utf-8").read(), url
        raise last

    def video_url(self, vid):
        return self.base + self.video_path.format(id=vid)

    def prefetch(self, url):
        threading.Thread(target=lambda: self._silent(url), daemon=True).start()

    def _silent(self, url):
        try:
            self.page(url, tries=1)
        except Exception:
            pass

    # -------- 解析
    def parse_video(self, page):
        cfg = self.cfg
        attrs = ""
        m = re.search(cfg.get("player_regex", r'<div id="player"([^>]*)>'), page)
        if m:
            attrs = m.group(1)

        def attr(name):
            mm = re.search(r'data-%s=\'([^\']*)\'' % name, attrs) or \
                 re.search(r'data-%s="([^"]*)"' % name, attrs)
            return html.unescape(mm.group(1)) if mm else ""

        sources = {}
        raw = attr(cfg.get("sources_attr", "sources"))
        if raw:
            try:
                sources = json.loads(raw)
            except ValueError:
                sources = {}
        if not sources:
            cu = re.search(r'"contentUrl"\s*:\s*"([^"]+)"', page)
            if cu:
                sources = {"720": cu.group(1).replace("\\u0026", "&")}
        tags = []
        vast = attr(cfg.get("tags_attr", "vast"))
        if vast:
            try:
                tags = [t.strip() for t in (json.loads(vast).get("k") or "").split(",") if t.strip()]
            except ValueError:
                pass
        title = attr("title")
        if not title:
            t = re.search(r"<title>(.*?)</title>", page, re.S)
            title = html.unescape(t.group(1).split("|")[0].strip()) if t else "video"
        return {
            "id": attr("id"),
            "poster": attr("poster"),
            "title": title,
            "duration": attr("duration"),
            "sources": sources,
            "mp4": sorted(sources.items(), key=lambda kv: -int(re.sub(r"\D", "", kv[0]) or 0)),
            "tags": tags,
        }

    def parse_list(self, page):
        vids, seen = [], set()
        for m in re.finditer(r'<a([^>]*href="([^"]*?/video/[^"]+)"[^>]*)>(.*?)</a>', page, re.S):
            tag, href, inner = m.group(1), m.group(2), m.group(3)
            vm = self.list_re.search(href)
            if not vm or href in seen:
                continue
            seen.add(href)
            whole = tag + inner
            t = (re.search(r'title="([^"]+)"', whole) or re.search(r'alt="([^"]+)"', whole)
                 or re.search(r'aria-label="([^"]+)"', whole))
            img = re.search(r'(?:data-src|src)="(https?://[^"]+\.(?:webp|jpg|jpeg|png)[^"]*)"', inner)
            txt = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", inner))).strip()
            dur = re.search(r"\b(\d{1,2}:\d{2}(?::\d{2})?)\b", txt)
            views = re.search(r"([\d.,]+[KM]?)\s*views", txt)
            vids.append({
                "id": vm.group(1),
                "title": html.unescape(t.group(1)) if t else txt[:90],
                "thumb": img.group(1) if img else "",
                "dur": dur.group(1) if dur else "",
                "views": views.group(1) if views else "",
            })
        return vids

    def zh(self, slug):
        c = self.by_slug.get(slug)
        return (c.get("zh") or c.get("name") or slug) if c else slug.replace("-", " ")

    def en(self, slug):
        return (self.by_slug.get(slug) or {}).get("name") or slug.replace("-", " ").title()

    def _load_zh(self, rel):
        if not rel:
            return {}, []
        for cand in (os.path.join(self.base_dir, rel), os.path.join(HERE, rel)):
            if os.path.exists(cand):
                try:
                    data = json.load(open(cand, encoding="utf-8"))
                    return (data.get("map") or data or {}), (data.get("block") or [])
                except ValueError:
                    pass
        return {}, []

    def translate(self, q):
        """中文关键词 -> 站点能搜到的英文。长词优先，未知字符原样保留。"""
        import unicodedata
        q = unicodedata.normalize("NFKC", q or "").strip()
        if not q or not self.zh_map:
            return q, []
        if any(b in q for b in self.zh_block):   # 命中拦截词：整句不翻译
            return q, []
        keys = sorted(self.zh_map, key=len, reverse=True)
        out, applied, i = [], [], 0
        while i < len(q):
            hit = None
            for k in keys:
                if q.startswith(k, i):
                    hit = k
                    break
            if hit:
                en = self.zh_map[hit]
                out.append(" " + en + " ")
                if (hit, en) not in applied:
                    applied.append((hit, en))
                i += len(hit)
            else:
                out.append(q[i])
                i += 1
        text = " ".join("".join(out).split())
        if text.lower() == q.lower():
            applied = []
        return text, applied

    def search_url(self, q, page_no=1):
        if not self.search_path:
            raise RuntimeError("该站点适配器未配置 search_path")
        qq = urllib.parse.quote(q, safe="")
        if page_no > 1 and self.search_page_path:
            return self.base + self.search_page_path.format(q=qq, n=page_no)
        return self.base + self.search_path.format(q=qq)


# ---------------------------------------------------------------- 渲染
STYLE = """<style>
:root{color-scheme:dark}
*{-webkit-tap-highlight-color:transparent}
body{background:#0e0e10;color:#e9e9ea;font:15px/1.5 system-ui,-apple-system,"Noto Sans SC",sans-serif;margin:0;padding:12px 12px 40px}
a{color:inherit;text-decoration:none}
h1{font-size:16px;line-height:1.4;margin:10px 0}
input{width:100%;box-sizing:border-box;background:#1b1b1f;border:1px solid #303036;color:#eee;border-radius:11px;padding:12px;font-size:15px}
button{background:#e8324a;border:0;color:#fff;border-radius:11px;padding:12px 18px;font-size:15px;font-weight:600}
video{width:100%;background:#000;border-radius:11px;display:block}
.bar{display:flex;gap:8px;margin:10px 0;flex-wrap:wrap}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin-top:12px}
.card{background:#17171a;border-radius:11px;overflow:hidden}
.card img{width:100%;display:block;aspect-ratio:16/9;object-fit:cover;background:#222}
.card span{display:block;padding:7px 8px;font-size:12.5px;line-height:1.35;color:#d3d3d6}
.card b{color:#9a9aa0;font-weight:500}
.cat{background:#17171a;border:1px solid #232327;border-radius:11px;padding:10px 11px;display:flex;flex-direction:column;gap:2px}
.cat .z{font-size:14.5px;font-weight:600}
.cat .e{font-size:11.5px;color:#8b8b90}
.cat .n{font-size:11px;color:#5f6066;margin-top:2px}
.muted{color:#8b8b90;font-size:12.5px}
.tag{display:inline-block;background:#1e1e22;padding:6px 10px;border-radius:8px;margin:0 6px 6px 0;font-size:12.5px;color:#c3c3c9}
.tag.on{background:#e8324a;color:#fff}
.hd{display:flex;align-items:center;gap:8px;margin:2px 0 6px}
.hd .z{font-size:18px;font-weight:700}
.hd .e{font-size:12px;color:#7e7e85}
.brand{color:#e8324a;font-weight:800;letter-spacing:.4px}
</style>"""


def esc(s):
    return html.escape(str(s if s is not None else ""))


def head(title):
    return ('<!doctype html><meta charset=utf-8>'
            '<meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<title>%s</title>%s' % (esc(title), STYLE))


def home(site):
    cards = "".join(
        f'<a class="cat" href="/list?u={esc(c["url"])}"><span class="z">{esc(c.get("zh") or c.get("name"))}</span>'
        f'<span class="e">{esc(c.get("name"))}</span><span class="n">{c.get("count") or 0} 部</span></a>'
        for c in sorted(site.categories, key=lambda x: -(x.get("count") or 0)))
    quick = "".join(
        f'<a class="tag" href="/list?u={esc(u)}">{esc(t)}</a>'
        for t, u in site.cfg.get("quick_links", []))
    return head("cleanplay · %s" % site.name) + f"""
<div><span class="brand">{esc(site.name)}</span> <span class="muted">cleanplay · 无广告无跳转</span></div>
<div style="margin-top:10px">{search_form()}</div>
<form action="/go" method="get">
<input name="q" placeholder="或者粘视频链接 / 输 ID 直接播"><div class="bar"><button style="background:#2a2a32">按 ID 播放</button></div></form>
<div class="muted">快捷入口</div><div class="bar">{quick}</div>
<div class="muted" style="margin-top:6px">全部分类 {len(site.categories)} 个</div>
<div class="grid">{cards}</div>"""


def video_page(site, v):
    src = v["mp4"][0][1] if v["mp4"] else ""
    quals = "".join(
        f'<a class="tag{" on" if k == v["mp4"][0][0] else ""}" href="/v/{esc(v["id"])}?q={esc(k)}">{esc(k)}p</a>'
        for k, _ in v["mp4"])
    tags = "".join(f'<a class="tag" href="/list?u={esc(site.cfg.get("tag_path", "/tag/{slug}/").format(slug=t))}">'
                   f'{esc(site.zh(t))}</a>' for t in v["tags"])
    b64 = base64.urlsafe_b64encode(src.encode()).decode()
    mins = ""
    if v["duration"] and v["duration"].isdigit():
        mins = "%d 分 %02d 秒" % (int(v["duration"]) // 60, int(v["duration"]) % 60)
    return head(v["title"]) + f"""
<div class="hd"><a class="tag" href="/">← 首页</a></div>
<h1>{esc(v["title"])}</h1>
<video controls playsinline preload="metadata" poster="{esc(v["poster"])}" src="{esc(src)}"></video>
<div class="bar"><a class="tag" href="/mp4?u={b64}">⬇ 下载 mp4</a>{quals}
<a class="tag" href="{esc(src)}" target="_blank">直连播放</a></div>
<div class="muted">{esc(mins)}</div><div class="bar">{tags}</div>
<div class="muted" style="word-break:break-all">源：{esc(src)}</div>"""


def list_page(site, url, vids, page_no, sort_key="", notice=""):
    m = re.search(r"/(?:category|tag)/([^/]+)/", url)
    slug = m.group(1) if m else ""
    is_cat = "/category/" in url
    cards = "".join(
        f'<a class="card" href="/v/{esc(x["id"])}"><img loading="lazy" src="{esc(x["thumb"])}" '
        f'onerror="this.style.opacity=.15"><span>{esc(x["title"])}<br>'
        f'<b>{esc(x["dur"])} {esc(x["views"])}</b></span></a>' for x in vids)
    base = "/" + url.strip("/") + "/"
    base = re.sub(r"page/\d+/?$", "", base).rstrip("/") + "/"
    sorts = "".join(
        f'<a class="tag{" on" if (k or "") == (sort_key or "") else ""}" '
        f'href="/list?u={esc(base)}{("?sort=" + k) if k else ""}">{label}</a>'
        for k, label in site.sorts)
    pager = ['<a class="tag" href="/">🏠 首页</a>']
    if page_no > 1:
        pager.append(f'<a class="tag" href="/list?u={esc(base)}page/{page_no-1}/">← 上一页</a>')
    pager.append(f'<span class="tag on">{page_no}</span>')
    pager.append(f'<a class="tag" href="/list?u={esc(base)}page/{page_no+1}/">下一页 →</a>')
    title = (site.zh(slug), site.en(slug)) if is_cat else (slug.replace("-", " "), site.en(slug))
    hd = (f'<div class="hd"><span class="z">{esc(title[0])}</span>'
          f'<span class="e">{esc(title[1])}</span></div>') if slug else ""
    return head(title[0]) + f"""
<div class="hd"><a class="tag" href="/">← 首页</a></div>{hd}
{f'<div class="muted" style="color:#e8a13a">{esc(notice)}</div>' if notice else ''}
<div class="muted">{len(vids)} 条 · 第 {page_no} 页</div>
<div class="bar">{sorts}</div><div class="grid">{cards}</div>
<div class="bar" style="margin-top:14px">{"".join(pager)}</div>"""


def search_form(q="", x="0"):
    return f"""<form action="/search" method="get">
<input name="q" value="{esc(q)}" placeholder="中文或英文关键词，例如 束缚 / asian bondage">
<div class="bar"><button name="x" value="0">搜索</button>
<button name="x" value="1" style="background:#2a2a32">译成英文再搜</button>
<a class="tag" href="/terms">中文词表</a></div></form>"""


def search_view(site, raw_q, used_q, applied, vids, page_no):
    note = ""
    if applied:
        pairs = " · ".join(f"{a} → {b}" for a, b in applied)
        note = f'<div class="muted" style="color:#59c98e">中文映射：{esc(pairs)}</div>'
    elif raw_q and raw_q.lower() == used_q.lower() and not re.search(r"[^\x00-\x7f]", raw_q):
        note = '<div class="muted">纯英文查询，原样搜索</div>'
    elif raw_q:
        note = ('<div class="muted" style="color:#e8a13a">这些词不在词表里，直接拿原文试了；'
                '点「译成英文再搜」或去<a href="/terms">中文词表</a>挑一个更稳</div>')
    cards = "".join(
        f'<a class="card" href="/v/{esc(x["id"])}"><img loading="lazy" src="{esc(x["thumb"])}" '
        f'onerror="this.style.opacity=.15"><span>{esc(x["title"])}<br>'
        f'<b>{esc(x["dur"])} {esc(x["views"])}</b></span></a>' for x in vids)
    qs = "q=" + urllib.parse.quote(used_q or "") + "&x=0"
    pager = [f'<a class="tag" href="/">🏠 首页</a>',
             f'<a class="tag" href="/search?{qs}">↺ 回到第 1 页</a>']
    if page_no > 1:
        pager.insert(1, f'<a class="tag" href="/search?{qs}&p={page_no-1}">← 上一页</a>')
    pager.append(f'<span class="tag on">{page_no}</span>')
    pager.append(f'<a class="tag" href="/search?{qs}&p={page_no+1}">下一页 →</a>')
    empty = ""
    if not vids:
        empty = ('<p class="muted">这条没搜到东西。试试更短的词、换同义词，'
                 '或者去<a href="/terms">中文词表</a>点现成的。</p>')
    return head("搜索：" + (used_q or "")) + f"""
<div class="hd"><a class="tag" href="/">← 首页</a></div>
<div class="hd"><span class="z">搜索</span><span class="e">{esc(used_q)}</span></div>
{search_form(used_q)}
{note}
<div class="muted">{len(vids)} 条 · 第 {page_no} 页</div>
<div class="grid">{cards}</div>{empty}
<div class="bar" style="margin-top:14px">{"".join(pager)}</div>"""


def terms_view(site):
    items = sorted(site.zh_map.items(), key=lambda kv: kv[0])
    chips = "".join(
        f'<a class="tag" href="/search?q={esc(urllib.parse.quote(en, safe=""))}&x=0">'
        f'{esc(zh)} <span style="color:#7b7b82">{esc(en)}</span></a>' for zh, en in items)
    return head("中文词表") + f"""
<div class="hd"><a class="tag" href="/">← 首页</a></div>
<div class="hd"><span class="z">中文词表</span><span class="e">{len(items)} 条</span></div>
<p class="muted">点任意一条直接用对应英文搜。词表在 <code>sites/{esc(site.name)}.zh.json</code>，可以自己加。</p>
<div class="bar" style="display:block;line-height:2.6">{chips}</div>"""


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send_html(self, code, body):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(b)
        except OSError:
            pass

    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(p.query)
        site = self.server.site
        try:
            if p.path == "/":
                return self.send_html(200, home(site))
            if p.path == "/go":
                raw = (q.get("q", [""])[0] or "").strip()
                m = re.search(r"/video/(\d+)", raw) or re.search(r"(\d{3,})", raw)
                if not m:
                    return self.send_html(200, head("没识别到 ID") +
                                          '<a class="tag" href="/">返回</a>')
                self.send_response(302)
                self.send_header("Location", "/v/" + m.group(1))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if p.path.startswith("/v/"):
                vid = p.path[3:].strip("/")
                page, _ = site.page(site.video_url(vid))
                v = site.parse_video(page)
                v["id"] = v["id"] or vid
                pick = q.get("q", [""])[0]
                if pick and pick in v["sources"]:
                    v["mp4"] = [(pick, v["sources"][pick])]
                return self.send_html(200, video_page(site, v))
            if p.path == "/search":
                raw = (q.get("q", [""])[0] or "").strip()
                force = q.get("x", ["0"])[0] == "1"
                page_no = max(1, int(q.get("p", ["1"])[0] or 1))
                if not raw:
                    return self.send_html(200, head("搜索") + '<div class="hd"><a class="tag" href="/">← 首页</a></div>' + search_form())
                used, applied = site.translate(raw) if (force or re.search(r"[^\x00-\x7f]", raw)) else (raw, [])
                page_txt, _ = site.page(site.search_url(used, page_no))
                vids = [v for v in site.parse_list(page_txt)]
                return self.send_html(200, search_view(site, raw, used, applied, vids, page_no))

            if p.path == "/terms":
                return self.send_html(200, terms_view(site))

            if p.path == "/list":
                return self.send_html(200, self.list_view(site, q))
            if p.path == "/mp4":
                u = base64.urlsafe_b64decode(q.get("u", [""])[0].encode()).decode()
                return self.proxy(site, u)
            return self.send_html(404, head("404") + '<a class="tag" href="/">返回</a>')
        except Exception as e:
            return self.send_html(500, head("出错了") +
                                  '<p>%s: %s</p><a class="tag" href="/">返回</a>' %
                                  (type(e).__name__, esc(e)))

    def list_view(self, site, q):
        u = q.get("u", ["/"])[0]
        if not u.startswith("http"):
            u = site.base + u
        sort_key = q.get("sort", [""])[0]
        notice = ""
        if sort_key:
            try:
                page, _ = site.page(u + ("&" if "?" in u else "?") + "sort=" +
                                    urllib.parse.quote(sort_key), tries=1)
            except Exception:
                page, _ = site.page(u)
                notice = "排序页太慢，先给你默认排序"
        else:
            page, _ = site.page(u)
        m = re.search(r"/page/(\d+)", u)
        page_no = int(m.group(1)) if m else 1
        clean = u.split("?")[0].replace(site.base, "")
        nxt = (u.replace("/page/%d/" % page_no, "/page/%d/" % (page_no + 1))
               if "/page/" in u else u.rstrip("/") + "/page/2/")
        site.prefetch(nxt)
        return list_page(site, clean, site.parse_list(page), page_no, sort_key, notice)

    def proxy(self, site, url):
        h = {"User-Agent": site.ua, "Referer": site.base + "/"}
        rng = self.headers.get("Range")
        if rng:
            h["Range"] = rng
        try:
            r = urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=60)
        except Exception as e:
            return self.send_html(502, "upstream %s" % esc(e))
        self.send_response(r.status if r.status in (200, 206) else 200)
        for k in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
            if r.headers.get(k):
                self.send_header(k, r.headers[k])
        self.send_header("Content-Disposition", 'attachment; filename="video.mp4"')
        self.end_headers()
        try:
            while True:
                c = r.read(262144)
                if not c:
                    break
                self.wfile.write(c)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser(description="cleanplay — 本地纯净播放器")
    ap.add_argument("--site", default=os.path.join(HERE, "sites", "kinktsy.json"))
    ap.add_argument("--port", type=int, default=8088)
    ap.add_argument("--host", default="0.0.0.0")
    a = ap.parse_args()
    site = Site(json.load(open(a.site, encoding="utf-8")), a.site)
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.site = site
    print("cleanplay[%s] http://%s:%d/  分类 %d 个"
          % (site.name, "127.0.0.1" if a.host == "0.0.0.0" else a.host, a.port, len(site.categories)),
          flush=True)
    for u in site.cfg.get("prewarm", []):
        site.prefetch(site.base + u)
    srv.serve_forever()


if __name__ == "__main__":
    main()
