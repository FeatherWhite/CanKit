# 《CanKit 深入解析》—— 一本理解多厂商 CAN 通信库的电子书

> 统一 · 跨平台 · 多厂商 · 高性能 —— 从源码出发，系统拆解 CanKit 的架构设计与工程实践。

本电子书以 [CanKit](https://github.com/pkuyo/CanKit) 源码为研究对象，逐层剖析一个生产级 C# CAN 通信库的设计哲学、抽象边界与实现细节。全书采用**中文 Markdown、分章节多文件**的组织形式，便于阅读、维护，也便于导出为 PDF / EPUB / MOBI。

---

## 关于本书

- **面向读者**：熟悉 C# 基础、希望理解 CAN 总线通信、或想要基于 CanKit 进行二次开发 / 适配新硬件的工程师。
- **阅读方式**：建议按顺序阅读「第一部分 → 第三部分」建立整体认知，之后按需查阅「第四部分 适配器详解」与附录。
- **动手实践**：**第八部分「实战篇：从零构建 MiniCan」**会用 9 章带你把 CanKit 的核心骨架亲手写一遍（28–36 章）。如果只想看代码「怎么写出来的」，可以读完全书后直接从第 28 章开始。
- **代码约定**：书中代码基于 CanKit 主线源码整理，包版本约 `0.5.x`；示例与仓库 `samples/` 目录保持一致的用法。
- **阅读环境**：CanKit 目标框架为 `netstandard2.0` / `net8.0` / `net10.0`（Windows 平台额外带 `-windows` 目标）。

---

## 全书目录

### 第一部分 · 背景与基础
- [第 1 章 CAN 总线基础](01-can-bus-basics.md) — 报文结构、仲裁、位时序、错误处理
- [第 2 章 CanKit 项目概览](02-project-overview.md) — 设计目标、仓库结构、包依赖

### 第二部分 · 核心架构
- [第 3 章 整体架构与分层](03-architecture.md) — API / SPI 分离、依赖方向
- [第 4 章 抽象层详解](04-abstractions.md) — ICanBus / ICanDevice / ITransceiver 与数据结构
- [第 5 章 统一帧模型](05-frame-model.md) — CanFrame、标志位、DLC 转换、内存所有权
- [第 6 章 注册表与自动发现](06-registry.md) — CanRegistry、特性扫描、注册管道
- [第 7 章 门面与端点系统](07-endpoints-facade.md) — CanBus.Open、Endpoint 解析、能力嗅探
- [第 8 章 SPI 扩展接口](08-spi-interfaces.md) — Factory / Provider / Register 三大扩展点

### 第三部分 · 运行时与并发
- [第 9 章 收发流水线与背压](09-async-pipeline.md) — AsyncFramePipe、Channel、异常传播
- [第 10 章 周期发送与高精度定时](10-periodic-timing.md) — SoftwarePeriodicTx、PreciseDelay
- [第 11 章 位时序求解器](11-bit-timing.md) — BitTimingSolver 算法详解
- [第 12 章 错误处理与诊断](12-errors-diagnostics.md) — 事件模型、异常策略、日志

### 第四部分 · 适配器详解
- [第 13 章 适配器共性模式](13-adapter-patterns.md) — 五位一体的适配器骨架
- [第 14 章 PCAN（Peak）适配器](14-pcan.md)
- [第 15 章 Kvaser 适配器](15-kvaser.md)
- [第 16 章 SocketCAN 适配器](16-socketcan.md)
- [第 17 章 ZLG（周立功）适配器](17-zlg.md)
- [第 18 章 Vector 适配器](18-vector.md)
- [第 19 章 ControlCAN 适配器](19-controlcan.md)
- [第 20 章 Virtual 虚拟适配器](20-virtual.md)

### 第五部分 · 上层协议
- [第 21 章 ISO-TP 协议基础](21-isotp-basics.md) — ISO 15765-2 报文与流控
- [第 22 章 ISO-TP 实现剖析](22-isotp-internals.md) — FrameCodec、通道状态机、调度器

### 第六部分 · 进阶主题
- [第 23 章 原生互操作与 Fake 后端](23-native-interop.md)
- [第 24 章 性能与内存优化](24-performance-memory.md)
- [第 25 章 测试与质量保障](25-testing-quality.md)

### 第七部分 · 实战与案例
- [第 26 章 实战案例巡礼](26-practice-cases.md)
- [第 27 章 编写自定义适配器](27-custom-adapter.md)

### 第八部分 · 实战篇：从零构建 MiniCan
- [第 28 章 实战规划：目标、边界与里程碑](28-hands-on-overview.md)
- [第 29 章 里程碑 1：统一帧模型](29-hands-on-frame.md)
- [第 30 章 里程碑 2：API 契约与配置器](30-hands-on-contracts.md)
- [第 31 章 里程碑 3：注册表与自动发现](31-hands-on-registry.md)
- [第 32 章 里程碑 4：门面与端点系统](32-hands-on-facade.md)
- [第 33 章 里程碑 5：实现第一个适配器](33-hands-on-adapter.md)
- [第 34 章 里程碑 6：异步流水线与背压](34-hands-on-pipeline.md)
- [第 35 章 里程碑 7：周期发送、过滤与诊断](35-hands-on-periodic-filter-diag.md)
- [第 36 章 收官：接入真实硬件与验收](36-hands-on-wrapup.md)

### 附录
- [附录 A Endpoint 参考手册](a-endpoint-reference.md)
- [附录 B API 速查表](b-api-cheatsheet.md)
- [附录 C 行为差异对照表](c-behavior-matrix.md)
- [附录 D 常见问题与故障排查](d-faq-troubleshooting.md)
- [附录 E 术语表](e-glossary.md)


---

## 如何导出为 PDF / EPUB / MOBI

### 一键生成 PDF（推荐）

仓库内的 `tools/build_pdf.py` 已把整条流水线封装为一条命令：

```bash
cd docs/ebook

# 生成 dist/CanKit-深入解析.pdf（A4 / 带页码 / 带书签）
python tools/build_pdf.py

# 额外生成一张页面预览图，便于目视检查样式
python tools/build_pdf.py --keep --shot

# 校验产物（页数、纸张、书签、锚点、内容抽查）
python tools/verify_pdf.py
```

流水线：

```
*.md  --(Python 合并/改写链接)-->  .build/book.md
      --(pandoc)--------------->  .build/book.html
      --(Edge 无头打印)-------->  .build/book.raw.pdf
      --(pypdf 加页码+书签)---->  dist/CanKit-深入解析.pdf
```

依赖：**Python 3.8+（含 `pypdf`）**、**pandoc**、**Microsoft Edge / Google Chrome**。
脚本会自动查找后两者；若路径不同，修改 `tools/build_pdf.py` 顶部的
`PANDOC_CANDIDATES` / `CHROME_CANDIDATES` 即可。

### 导出 EPUB / MOBI

```bash
# EPUB（Pandoc 直接支持）
pandoc README.md 0*.md 1*.md 2*.md 3*.md a-*.md b-*.md c-*.md d-*.md e-*.md \
       -o cankit-ebook.epub --toc --toc-depth=2 --metadata title="CanKit 深入解析"

# MOBI（需 Calibre 的 ebook-convert）
ebook-convert cankit-ebook.epub cankit-ebook.mobi
```

### 其它方式

- VS Code 插件 **Markdown Preview Enhanced** / **Markdown PDF**。
- 需要 LaTeX 排版时：`pandoc ... -o book.pdf --pdf-engine=xelatex -V CJKmainfont="Microsoft YaHei"`（需本地安装 TeX 发行版）。

> 提示：导出 PDF 时请确保所选字体支持中文字形（如 `Microsoft YaHei`、`Source Han Sans`）。
> 本项目所用流水线通过 Edge 打印，天然复用系统的中文字体，无需额外安装 LaTeX。

---

## 版权与致谢

本书内容基于 CanKit 项目源码整理，CanKit 依其仓库 `LICENSE` 授权发布。书中代码片段版权归原作者所有。

祝阅读愉快 🚗💨
