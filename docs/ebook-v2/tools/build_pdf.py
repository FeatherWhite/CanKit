#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CanKit 深入解析 —— 一键把 docs/ebook/*.md 合成为一本 PDF。

流水线:
    *.md  --(python 预处理/合并)-->  book.md
          --(pandoc)------------->  book.html
          --(Edge 无头打印)------>  book.raw.pdf
          --(pypdf 页码/书签)---->  dist/CanKit-深入解析.pdf

用法:
    python tools/build_pdf.py            # 构建
    python tools/build_pdf.py --keep     # 构建并保留中间文件
    python tools/build_pdf.py --shot     # 额外输出一张页面截图用于目视检查
"""

import argparse
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # docs/ebook
TOOLS = ROOT / "tools"
BUILD = ROOT / ".build"
DIST = ROOT / "dist"

BOOK_TITLE = "CanKit 深入解析（第二版）"
BOOK_SUB = "从「背结论」到「生成路径」"
PDF_NAME = "CanKit-深入解析-第二版.pdf"
BUILD_DATE = "2026-09"

PANDOC_CANDIDATES = [
    "pandoc",
    r"C:\Users\tomw5\AppData\Local\Pandoc\pandoc.exe",
]
CHROME_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
]


def find_tool(cands):
    for c in cands:
        if Path(c).exists():
            return c
        p = shutil.which(c)
        if p:
            return p
    return None


# ---------------------------------------------------------------- 文件发现

def discover_files():
    """返回 [(文件名, 锚点id)]，顺序: README -> 00..36 -> a..e。"""
    names = sorted(p.name for p in ROOT.glob("*.md") if not p.name.startswith("_"))
    ordered = []
    if "README.md" in names:
        ordered.append("README.md")
    ordered += [n for n in names if n != "README.md"]

    out = []
    for n in ordered:
        m = re.match(r"^(\d{2})-(.+)\.md$", n)
        if m:
            out.append((n, "preface" if m.group(1) == "00" else "ch" + m.group(1)))
            continue
        m = re.match(r"^([a-z])-(.+)\.md$", n)
        if m:
            out.append((n, "app" + m.group(1)))
            continue
        out.append((n, "toc" if n == "README.md" else "sec-" + n))
    return out


# ---------------------------------------------------------------- 文本处理

ASTRAL = re.compile(r"[\U00010000-\U0010FFFF]")


def clean_text(s: str) -> str:
    """把彩色 emoji 换成可打印字形，去掉星平面字符（PDF 字体无字形）。"""
    s = s.replace("\u2705", "\u2714")          # OK 勾 -> 重勾
    s = s.replace("\u274c", "\u2718")          # 叉 -> 重叉
    s = s.replace("\u26a0\ufe0f", "!").replace("\u26a0", "!")
    s = ASTRAL.sub("", s)                      # 去除星平面 emoji
    s = s.replace("\ufe0f", "")                # 变体选择符
    return s


RE_TASK_OPEN = re.compile(r"^([ \t]*)[-*] \[ \] ", re.M)
RE_TASK_DONE = re.compile(r"^([ \t]*)[-*] \[[xX]\] ", re.M)


def convert_task_lists(s: str) -> str:
    s = RE_TASK_OPEN.sub("\\1- \u2610 ", s)    # 空框
    s = RE_TASK_DONE.sub("\\1- \u2611 ", s)    # 勾选
    return s


def make_link_rewriter(anchor_of):
    pat = re.compile(r"\]\(([^)\s]+?\.md)(#[^)]*)?\)")

    def repl(m):
        aid = anchor_of.get(Path(m.group(1)).name)
        return "](#{})".format(aid) if aid else m.group(0)

    return lambda s: pat.sub(repl, s)

def iter_headings(text):
    """按代码围栏感知地枚举标题 (level, text)。"""
    in_fence = False
    for line in text.splitlines():
        st = line.strip()
        if st.startswith("```") or st.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
        if m:
            yield len(m.group(1)), m.group(2)


def first_h1(text):
    for lvl, t in iter_headings(text):
        if lvl == 1:
            return t
    return None


def h2_list(text):
    return [strip_md_inline(t) for lvl, t in iter_headings(text) if lvl == 2]


def strip_md_inline(s: str) -> str:
    s = re.sub(r"\{#[^}]*\}", "", s)
    s = s.replace("`", "").replace("**", "").replace("*", "")
    return s.strip()


def tag_h1(text: str, anchor: str) -> str:
    """给首个 H1 追加显式 id：`# 标题 {#ch05}`。"""
    in_fence = False
    lines = text.split("\n")
    for i, line in enumerate(lines):
        st = line.strip()
        if st.startswith("```") or st.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if re.match(r"^#\s+\S", line):
            if "{" not in line:
                lines[i] = line.rstrip() + " {#" + anchor + "}"
            return "\n".join(lines)
    return text


def prepare_readme(text: str) -> str:
    # 1) 首个 H1 改为「图书导览」（封面已有书名，避免重复）
    text = re.sub(r"^#\s+.+$", "# 图书导览 {#toc}", text, count=1, flags=re.M)
    # 2) 去掉「生成 PDF」小节（PDF 里无意义）
    text = re.sub(r"^##\s+生成 PDF.*?(?=^##\s+一句话总结)",
                  "", text, flags=re.M | re.S)
    return text


def cover_html() -> str:
    return """<section class="cover">
  <div class="cover-kicker">C A N K I T &nbsp; 系 &nbsp; 列 &nbsp;·&nbsp; 第 &nbsp;二 &nbsp;版</div>
  <h1 class="cover-title">{title}</h1>
  <div class="cover-sub">{sub}</div>
  <div class="cover-rule"></div>
  <p class="cover-desc">不是「CanKit 怎么做」，而是「它被什么问题逼成这样」<br />
  十个被逼出来的设计 · 45 个可迁移的求解结构 · 三次从零实战</p>
  <div class="cover-meta">
    全书 <strong>20 章</strong>，共 5 大部分<br />
    方法 4 章 · 案例 10 章 · 模式 1 章 · 实战 3 章 · 迁移与结语 2 章<br />
    {date}
  </div>
</section>""".format(title=BOOK_TITLE, sub=BOOK_SUB, date=BUILD_DATE)


def build_markdown(entries):
    """合并所有 Markdown，写入 .build/book.md 与 book.css，返回 (md, 标题清单)。"""
    anchor_of = {name: aid for name, aid in entries}
    rewrite = make_link_rewriter(anchor_of)

    outline_src = []      # [(标题, [二级标题...])]
    parts = [cover_html()]

    for name, anchor in entries:
        raw = (ROOT / name).read_text(encoding="utf-8")
        if name == "README.md":
            txt = prepare_readme(raw)
        else:
            txt = tag_h1(raw, anchor)

        title = strip_md_inline(first_h1(txt) or name)
        outline_src.append((title, h2_list(txt)))

        txt = clean_text(txt)
        txt = convert_task_lists(txt)
        txt = rewrite(txt)

        parts.append('<div class="pagebreak"></div>')
        parts.append(txt)

    md = "\n\n".join(parts) + "\n"
    BUILD.mkdir(parents=True, exist_ok=True)
    (BUILD / "book.md").write_text(md, encoding="utf-8")
    shutil.copyfile(TOOLS / "book.css", BUILD / "book.css")
    return md, outline_src

# ---------------------------------------------------------------- 外部工具

def run_pandoc(pandoc, src, dst):
    cmd = [pandoc, str(src), "-f", "markdown", "-t", "html5", "--standalone",
           "--metadata", "pagetitle=" + BOOK_TITLE,
           "--css", "book.css",
           "--highlight-style", "pygments",
           "-o", str(dst)]
    subprocess.run(cmd, cwd=str(BUILD), check=True)


def run_chrome(chrome, html, pdf, shot=None):
    profile = tempfile.mkdtemp(prefix="cankit-chrome-")
    base = [chrome, "--headless=new", "--disable-gpu", "--no-first-run",
            "--no-default-browser-check", "--disable-extensions",
            "--user-data-dir=" + profile]
    try:
        subprocess.run(base + ["--virtual-time-budget=30000",
                               "--no-pdf-header-footer",
                               "--print-to-pdf=" + str(pdf),
                               html.as_uri()],
                       cwd=str(BUILD), check=True)
        if shot:
            subprocess.run(base + ["--window-size=1240,1754",
                                   "--screenshot=" + str(shot),
                                   html.as_uri()],
                           cwd=str(BUILD), check=True)
    finally:
        shutil.rmtree(profile, ignore_errors=True)


# ---------------------------------------------------------------- PDF 后处理

def norm(s):
    return re.sub(r"\s+", "", s or "")


def postprocess(raw_pdf, out_pdf, outline_src):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (DictionaryObject, NameObject, DecodedStreamObject,
                               ArrayObject, IndirectObject)

    reader = PdfReader(str(raw_pdf))
    total = len(reader.pages)

    texts = []
    for pg in reader.pages:
        try:
            texts.append(norm(pg.extract_text()))
        except Exception:
            texts.append("")

    def find(needle, start):
        n = norm(needle)
        if not n:
            return None
        for i in range(max(0, start), total):
            if n in texts[i]:
                return i
        for i in range(total):
            if n in texts[i]:
                return i
        return None

    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = writer._add_object(font)

    for idx, src_page in enumerate(reader.pages):
        page = writer.add_page(src_page)
        if idx == 0:
            continue                                  # 封面不标页码
        width = float(page.mediabox.width)
        label = str(idx + 1)
        x = (width - len(label) * 4.6) / 2.0
        ops = ("q BT /MCPg 9 Tf 0.42 0.42 0.42 rg 1 0 0 1 %.2f 26 Tm (%s) Tj ET Q"
               % (x, label)).encode("latin-1")

        # 以「追加独立内容流」的方式盖章：不触碰（也不解压）原始内容流，体积更小
        ops_stream = DecodedStreamObject()
        ops_stream.set_data(ops)
        ops_ref = writer._add_object(ops_stream)

        existing = page.raw_get(NameObject("/Contents"))
        if existing is None:
            page[NameObject("/Contents")] = ops_ref
        elif isinstance(existing, ArrayObject):
            existing.append(ops_ref)
        elif isinstance(existing, IndirectObject):
            page[NameObject("/Contents")] = ArrayObject([existing, ops_ref])
        else:
            page[NameObject("/Contents")] = ArrayObject(
                [page.raw_get(NameObject("/Contents")), ops_ref])

        if NameObject("/Resources") not in page:
            page[NameObject("/Resources")] = DictionaryObject()
        res = page[NameObject("/Resources")]
        if NameObject("/Font") not in res:
            res[NameObject("/Font")] = DictionaryObject()
        res[NameObject("/Font")][NameObject("/MCPg")] = font_ref

    # ---------------- 书签 ----------------
    writer.add_outline_item("封面", 0)
    books = 1
    search_from = 1
    for title, subs in outline_src:
        p = find(title, search_from)
        if p is None:
            p = search_from
        search_from = p + 1
        parent = writer.add_outline_item(title, p)
        books += 1
        for sub in subs:
            sp = find(sub, p)
            if sp is not None:
                writer.add_outline_item(sub, sp, parent=parent)
                books += 1

    writer.add_metadata({
        "/Title": BOOK_TITLE,
        "/Subject": "CanKit 架构解析 / 多厂商 CAN 通信库 / 含实战篇 MiniCan",
        "/Keywords": "CAN, CAN FD, CanKit, SocketCAN, PCAN, Kvaser, ZLG, Vector, ControlCAN, ISO-TP",
    })

    DIST.mkdir(parents=True, exist_ok=True)
    with open(str(out_pdf), "wb") as f:
        writer.write(f)
    return total, books


# ---------------------------------------------------------------- 入口

def main():
    ap = argparse.ArgumentParser(description="Build the CanKit e-book PDF.")
    ap.add_argument("--keep", action="store_true", help="keep intermediate files")
    ap.add_argument("--shot", action="store_true", help="also write a preview PNG")
    args = ap.parse_args()

    pandoc = find_tool(PANDOC_CANDIDATES)
    chrome = find_tool(CHROME_CANDIDATES)
    if not pandoc:
        raise SystemExit("[ERROR] pandoc not found")
    if not chrome:
        raise SystemExit("[ERROR] Edge/Chrome not found")

    entries = discover_files()
    print("[1/4] markdown sources : %d files" % len(entries))

    md, outline_src = build_markdown(entries)
    print("[2/4] merged markdown  : %d chars" % len(md))

    book_md = BUILD / "book.md"
    book_html = BUILD / "book.html"
    raw_pdf = BUILD / "book.raw.pdf"
    out_pdf = DIST / PDF_NAME
    shot = BUILD / "preview.png"

    run_pandoc(pandoc, book_md, book_html)
    print("[3/4] html -> pdf      : %s" % Path(chrome).name)

    run_chrome(chrome, book_html, raw_pdf, shot if args.shot else None)

    total, books = postprocess(raw_pdf, out_pdf, outline_src)
    print("[4/4] stamped + bookmarks: %d pages, %d outline items" % (total, books))
    print("      output : %s (%.2f MB)" % (out_pdf, out_pdf.stat().st_size / 1048576))

    if args.shot and shot.exists():
        print("      preview: %s" % shot)

    if not args.keep:
        for f in (book_md, book_html, raw_pdf):
            try:
                f.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    main()


