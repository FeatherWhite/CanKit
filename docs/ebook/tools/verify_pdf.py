#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
校验 CanKit 电子书产物：中间 HTML 与最终 PDF。

用法:
    python tools/verify_pdf.py
"""
import collections
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / ".build"
DIST = ROOT / "dist"
PDF_NAME = "CanKit-深入解析.pdf"

ok = True


def check(label, cond, detail=""):
    global ok
    mark = "PASS" if cond else "FAIL"
    if not cond:
        ok = False
    print("[%s] %-34s %s" % (mark, label, detail))


print("=== HTML 中间产物 ===")
html_path = BUILD / "book.html"
if html_path.exists():
    h = html_path.read_text(encoding="utf-8")
    check("cover section", h.count('<section class="cover">') == 1)
    check("page breaks", h.count('class="pagebreak"') == 43,
          "got %d" % h.count('class="pagebreak"'))
    check("no leaked {#markers}", h.count("{#") == 0, "got %d" % h.count("{#"))
    check("no .md links left", len(re.findall(r'href="[^"]*\.md', h)) == 0)
    check("readme export section removed", "如何导出为 PDF" not in h)

    h1_ids = re.findall(r'<h1 id="([^"]+)"', h)
    check("number of H1 ids", len(h1_ids) == 43, "got %d" % len(h1_ids))
    dup = [k for k, v in collections.Counter(h1_ids).items() if v > 1]
    check("no duplicate H1 ids", not dup, str(dup))
    check("toc anchor present", "toc" in h1_ids)
    check("chapter anchors sample",
          {"ch01", "ch27", "ch28", "ch36", "appa", "appe"}.issubset(set(h1_ids)))

    anchors = set(re.findall(r'href="#([^"]+)"', h))
    missing = sorted(a for a in anchors if ('id="%s"' % a) not in h)
    check("all internal anchors resolve", not missing, str(missing[:10]))
    print("      h1=%d h2=%d h3=%d tables=%d highlighted-code-blocks=%d" % (
        len(re.findall(r"<h1", h)), len(re.findall(r"<h2", h)),
        len(re.findall(r"<h3", h)), len(re.findall(r"<table", h)),
        len(re.findall(r'class="sourceCode', h))))
    check("syntax highlighting present",
          len(re.findall(r'class="sourceCode', h)) > 500,
          "%d blocks" % len(re.findall(r'class="sourceCode', h)))
    check("task list glyphs converted",
          ("\u2610" in h or "\u2611" in h) and
          len(re.findall(r"^\s*[-*] \[[ xX]\] ", h, re.M)) == 0,
          "boxes=%d left=%d" % (h.count("\u2610") + h.count("\u2611"),
                                len(re.findall(r"^\s*[-*] \[[ xX]\] ", h, re.M))))
else:
    check("book.html exists", False)

print()
print("=== 最终 PDF ===")
pdf = DIST / PDF_NAME
if pdf.exists():
    from pypdf import PdfReader
    r = PdfReader(str(pdf))
    n = len(r.pages)
    check("pdf exists", True, "%.2f MB" % (pdf.stat().st_size / 1048576))
    check("page count > 200", n > 200, "%d pages" % n)

    mb = r.pages[0].mediabox
    w, hgt = float(mb.width), float(mb.height)
    check("A4 page size", abs(w - 595.28) < 2 and abs(hgt - 841.89) < 2,
          "%.1f x %.1f pt" % (w, hgt))

    def flat(items, depth=1, acc=None):
        acc = [] if acc is None else acc
        for it in items:
            if isinstance(it, list):
                flat(it, depth + 1, acc)
            else:
                acc.append((depth, it.title))
        return acc

    entries = flat(r.outline)
    check("outline entries > 400", len(entries) > 400, "%d items" % len(entries))
    lv1 = [t for d, t in entries if d == 1]
    check("outline level-1 count", len(lv1) == 44, "%d (cover + 43)" % len(lv1))
    check("outline has ch36", any("第 36 章" in t for t in lv1))
    check("outline has appendix E", any("附录 E" in t for t in lv1))

    # 页码校验
    p2 = r.pages[1].extract_text() or ""
    last = r.pages[n - 1].extract_text() or ""
    cover = r.pages[0].extract_text() or ""
    check("page 2 numbered", p2.rstrip().endswith("2"))
    check("last page numbered", last.rstrip().endswith(str(n)))
    check("cover unnumbered", not cover.rstrip().endswith("1"))

    # 封面内容
    cover_norm = re.sub(r"\s+", "", r.pages[0].extract_text() or "")
    check("cover has book title", "CanKit深入解析" in cover_norm)
    check("cover has subtitle", "一本理解多厂商CAN通信库的电子书" in cover_norm)

    # 内容抽查：全部页面「去空白」后再比对，规避换行切断
    all_text = "".join(re.sub(r"\s+", "", (p.extract_text() or ""))
                       for p in r.pages)
    for probe in ["CAN总线基础", "统一帧模型", "AsyncFramePipe",
                  "PCAN", "ISO-TP", "Fake后端", "MiniCan", "术语表"]:
        check("content probe: %s" % probe,
              re.sub(r"\s+", "", probe) in all_text)
else:
    check("pdf exists", False)

print()
print("RESULT:", "ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED")
sys.exit(0 if ok else 1)
