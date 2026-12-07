# 第 28 章 实战规划：目标、边界与里程碑

> 前七部分我们「读」了 CanKit。从本章开始，我们「写」一个它——一个麻雀虽小、五脏俱全的多厂商 CAN 通信库 **MiniCan**。

## 28.1 我们要造什么

**MiniCan** 是一个精简版 CanKit，具备同一套核心骨架：

- Endpoint 字符串打开：`mini://hub0/ch0`；
- 多后端（适配器）通过注册表自动发现；
- 统一帧模型（经典 CAN + CAN FD）；
- 同步/异步收发 + 事件；
- 异步管道与背压；
- 周期发送、过滤、诊断；
- 完整生命周期与错误模型。

它**不是** CanKit 的复制品，而是它的「最小可信内核」——去掉所有厂商细节，只保留架构精髓。写完它，你就真正理解了 CanKit 每一层为什么存在。

## 28.2 与 CanKit 的对照表

| MiniCan 组件 | CanKit 对应 | 章节 |
| --- | --- | --- |
| `MiniFrame` | `CanFrame` | 5 |
| `IMiniBus` / `IMiniTransceiver` | `ICanBus` / `ITransceiver` | 4 |
| `MiniRegistry` + `[MiniRegistryEntry]` | `CanRegistry` + `[CanRegistryEntry]` | 6 |
| `MiniEndpoint` / `MiniBus.Open` | `CanEndpoint` / `CanBus.Open` | 7 |
| `IMiniAdapter` | `ICanRegister*` 家族 | 8 |
| `FramePipe<T>` | `AsyncFramePipe<T>` | 9 |
| `PeriodicTx` | `SoftwarePeriodicTx` | 10 |
| `FilterCompiler` | `ICanFilter` / `IFilterRule` | 4 |
| `ExceptionPolicy` | `CanExceptionPolicy` | 12 |

## 28.3 边界：做什么，不做什么

**做**：

- 统一 API（同步 + 异步 + 事件）；
- 注册表自动发现；
- 两个适配器（内存环回 + 原生模板）；
- 背压、周期发送、过滤、诊断。

**不做**（刻意省略，留给读者按第 13/27 章扩展）：

- 真正的厂商 SDK 绑定（只给模板）；
- ISO-TP 传输层；
- 位时序的完整求解器（只给接口与一个简化实现）；
- 性能微优化（`stackalloc` / `Unsafe`）。

> **学习原则**：每省略一个细节，都要明确知道 CanKit 在哪里补上了它——这才是「抓精髓」。

## 28.4 解决方案结构

```
MiniCan/
├── MiniCan.sln
├── src/
│   ├── MiniCan.Abstractions/       # 公共契约（API）
│   │   ├── MiniFrame.cs
│   │   ├── IMiniBus.cs
│   │   ├── IMiniTransceiver.cs
│   │   ├── MiniOptions.cs
│   │   └── MiniExceptions.cs
│   ├── MiniCan.Core/               # 内核（注册表/门面/工具）
│   │   ├── MiniRegistry.cs
│   │   ├── MiniRegistryEntryAttribute.cs
│   │   ├── MiniEndpoint.cs
│   │   ├── MiniBus.cs               # 门面
│   │   ├── FramePipe.cs
│   │   ├── PeriodicTx.cs
│   │   └── FilterCompiler.cs
│   └── MiniCan.Adapter.Memory/     # 第一个适配器
│       ├── MemoryAdapter.cs
│       ├── MemoryBus.cs
│       ├── MemoryTransceiver.cs
│       └── MemoryHub.cs
└── tests/
    └── MiniCan.Tests/
```

依赖方向与 CanKit 完全一致：**Adapter → Core → Abstractions**（第 3 章）。

## 28.5 七个里程碑

| 里程碑 | 交付物 | 验收标准 | 章节 |
| --- | --- | --- | --- |
| **M1** | 统一帧模型 | 能创建经典/FD 帧，DLC 双向转换正确 | 29 |
| **M2** | API 契约与选项 | 能编译出 `IMiniBus` 接口与配置器 | 30 |
| **M3** | 注册表与自动发现 | 注册适配器后可按 scheme 查表 | 31 |
| **M4** | 端点与门面 | `MiniBus.Open("mini://...")` 返回总线 | 32 |
| **M5** | 内存适配器 | 两个通道互发互通 | 33 |
| **M6** | 异步流水线 | `ReceiveAsync` 可用，过载时受控丢帧 | 34 |
| **M7** | 周期/过滤/诊断 | 周期发送 100 帧、过滤生效、异常可观测 | 35 |
| **M8** | 原生模板与验收 | 端到端 Demo + 单元测试全绿 | 36 |

每个里程碑都以**可运行 + 可测试**为标志——不要跳过验收。

## 28.6 阅读与练习约定

- 书中代码是**完整可编译**的片段，为节省篇幅省略了部分 `using` 与 XML 注释；
- 每章末尾有「验收清单」，请务必跑通再进入下一章；
- 遇到「CanKit 是怎么做的？」提示时，回到对应章节对照阅读；
- 建议把代码放进一个真实的解决方案里，边写边跑。

## 28.7 环境准备

```bash
dotnet new sln -n MiniCan
dotnet new classlib -n MiniCan.Abstractions -o src/MiniCan.Abstractions -f net8.0
dotnet new classlib -n MiniCan.Core         -o src/MiniCan.Core         -f net8.0
dotnet new classlib -n MiniCan.Adapter.Memory -o src/MiniCan.Adapter.Memory -f net8.0
dotnet new xunit   -n MiniCan.Tests         -o tests/MiniCan.Tests      -f net8.0

dotnet sln add src/MiniCan.Abstractions src/MiniCan.Core src/MiniCan.Adapter.Memory tests/MiniCan.Tests
dotnet add src/MiniCan.Core reference src/MiniCan.Abstractions
dotnet add src/MiniCan.Adapter.Memory reference src/MiniCan.Core
dotnet add tests/MiniCan.Tests reference src/MiniCan.Adapter.Memory
```

> 为聚焦架构，本实战统一用 `net8.0` 单目标（CanKit 则多目标到 `netstandard2.0`/`net8.0`/`net10.0`，见第 2 章）。

## 本章小结

- MiniCan 是 CanKit 的「最小可信内核」，与 CanKit 逐组件对应。
- 明确边界：做统一 API、注册表、适配器、背压、周期/过滤/诊断；不做厂商绑定与 ISO-TP。
- 依赖方向单向向下，与 CanKit 一致。
- 七个里程碑，每个都以可运行可测试为准。

## 延伸阅读

- [第 3 章 整体架构与分层](03-architecture.md) —— MiniCan 的蓝图。

---

[← 上一章：编写自定义适配器](27-custom-adapter.md) | [返回目录](README.md) | [下一章：里程碑 1 统一帧模型 →](29-hands-on-frame.md)
