# 第 2 章 CanKit 项目概览

> 在深入源码之前，先建立一张「全景地图」：CanKit 有哪些工程、各自职责是什么、包与包之间如何依赖、版本是如何演进的。

## 2.1 设计目标

从 README 的定位与特性列表，可以提炼出 CanKit 的四条设计主线：

1. **统一 API 表面（Unified API surface）**
   - 用 Endpoint 字符串或强类型入口打开总线；
   - 统一支持经典 CAN 2.0 与 CAN FD；
   - 同步 / 异步 I/O：`Transmit/Receive`、`TransmitAsync/ReceiveAsync`、`GetFramesAsync`。

2. **高性能与背压（Performance and backpressure）**
   - 高吞吐流水线，背压友好的异步接口；
   - 可配置缓冲容量，避免过载与丢帧。

3. **行为一致性优先，但不掩盖差异**
   - 过滤、周期发送、错误帧等能力在不同硬件上差异巨大；
   - CanKit 提供统一入口，同时允许「软件回退（Software Fallback）」，并在文档 / 行为矩阵中如实标注差异。

4. **可扩展、可测试**
   - 通过 SPI（Service Provider Interface）让第三方接入新硬件；
   - 每个适配器带「Fake 后端」，在无硬件环境下也能测试。

## 2.2 仓库结构

```
CanKit/
├── src/
│   ├── core/
│   │   ├── CanKit.Abstractions/      # 抽象层：API（面向用户）+ SPI（面向适配器）
│   │   └── CanKit.Core/              # 核心实现：注册表、门面、工具、诊断
│   ├── adapters/                     # 厂商适配器（7 个）
│   │   ├── CanKit.Adapter.PCAN/
│   │   ├── CanKit.Adapter.Kvaser/
│   │   ├── CanKit.Adapter.SocketCAN/
│   │   ├── CanKit.Adapter.ZLG/
│   │   ├── CanKit.Adapter.Vector/
│   │   ├── CanKit.Adapter.ControlCAN/
│   │   └── CanKit.Adapter.Virtual/
│   ├── protocols/
│   │   └── CanKit.Protocol.IsoTp/    # ISO-TP 协议门面（对上层暴露）
│   └── transports/
│       └── CanKit.Transport.IsoTp/   # ISO-TP 传输实现
├── samples/                          # 7 个可运行示例
├── tests/                            # 单元测试 + 测试矩阵
├── docs/                             # 文档（含本电子书）
└── eng/                              # 构建脚本、发布说明、包冒烟测试
```

### 2.2.1 两个被复用的「公共目录」

- `src/Directory.Build.props` / `Directory.Build.targets`：统一所有项目的编译属性（语言版本、目标框架、包元数据、分析器开关等）。
- `src/adapters/*/buildTransitive/*.props`：随 NuGet 包传递的 MSBuild 片段，用于把原生库拷贝到输出目录、配置链接器描述符（`ILLink.Descriptors.xml`）。

## 2.3 包与依赖关系

CanKit 的依赖方向是**单向、向下**的：

```
                       ┌───────────────────────────┐
                       │      CanKit.Abstractions   │   ← 无第三方运行时依赖
                       │  API (用户) + SPI (适配器) │
                       └─────────────▲─────────────┘
                                     │ 被依赖
        ┌────────────────────────────┼─────────────────────────────┐
        │                            │                              │
┌───────┴────────┐          ┌────────┴────────┐            ┌────────┴─────────┐
│  CanKit.Core   │          │  适配器 (Adapter)│            │ Transport.IsoTp  │
│  注册表/门面   │◄─────────┤ 依赖 Abstractions │            │ 依赖 Abstractions │
│ 依赖 Abstractions         │  + 厂商 SDK      │            │  + Protocol.IsoTp │
└────────────────┘          └─────────────────┘            └──────────────────┘
```

关键点：

- **`CanKit.Abstractions` 处于依赖树底部**，既定义面向用户的 API，也定义面向厂商的 SPI，因此不会出现循环依赖。
- **适配器只依赖 `Abstractions`**（以及各自的厂商 SDK 绑定），不依赖 `Core`——这是保证「可插拔」的核心。
- **`CanKit.Core` 提供运行时能力**（注册表、门面 `CanBus`、工具），最终包 `CanKit.Core` 会引用 `Abstractions`。
- **`CanKit.Protocol.IsoTp` 是协议门面**，`CanKit.Transport.IsoTp` 是其实体实现。

> 一个容易混淆的点：书中经常引用 `namespace CanKit.Core.Definitions`（比如 `NullDevice`、`FilterRule`），它位于 `CanKit.Abstractions` 程序集内，而非名为 `CanKit.Core` 的工程。命名空间与程序集并非一一对应，请以源码 `using` 为准。

## 2.4 目标框架与多目标

CanKit 的核心包多目标编译：

- `netstandard2.0`：兼容 .NET Framework 4.6.2+ 与旧版 .NET Core。
- `net8.0` / `net8.0-windows`：现代 .NET，启用 `GetFramesAsync`（`IAsyncEnumerable`）等新特性。
- `net10.0` / `net10.0-windows`：最新 .NET。

源码中大量出现条件编译：

```csharp
#if NET5_0_OR_GREATER
    var asm = System.Runtime.Loader.AssemblyLoadContext.Default.LoadFromAssemblyName(path);
#else
    var asm = Assembly.Load(path); // .NET Framework
#endif
```

这解释了为什么同一功能会有看似「重复」的两段代码——那是跨运行时的兼容层。

## 2.5 版本演进（来自 CHANGELOG 的启示）

浏览 CHANGELOG 可以看出一条清晰的成熟曲线：

| 版本 | 里程碑 |
| --- | --- |
| `0.2.x` | 早期 API 打磨，引入 `Custom(key, value)` 传参；SocketCAN 收发循环重构 |
| `0.3.0` | 引入 **Fake 后端**（测试能力）、`NativeHandle`、API 趋于稳定 |
| `0.3.2` | `QueryCapabilities` 能力嗅探；WPF 监听示例 |
| `0.3.3` | `CanFeature` 细化出 `MaskFilter` / `RangeFilter` |
| `0.4.0` | 新增 **Vector** 与 **ControlCAN** 适配器；ZLG 自动探测硬件上限 |
| `0.5.0` | **统一帧类型**：移除 `ICanFrame/CanClassicFrame/CanFdFrame`，引入单一 `CanFrame`（**破坏性变更**） |
| `0.5.5` | 新增 `FrameObserved` 事件（替代 `FrameReceived`）；ZLG 云设备 |
| `0.5.6` | 注册表并发安全、SocketCAN BCM 周期发送修复 |
| `Unreleased` | 原生库缺失/位数错误的异常包装为适配器专属异常 |

两个值得记住的设计决策：

1. **0.5.0 的「统一帧类型」**是全书反复出现的分水岭。在此之前，CAN 2.0 与 CAN FD 是不同帧类型，导致大量类型判断；统一为 `CanFrame` 后，热路径更干净（第 5 章详解）。
2. **事件重命名 `FrameReceived` → `FrameObserved`**，并保留旧事件标记为 `[Obsolete]`，体现了「向后兼容优先」的演进策略。

## 2.6 示例与测试一览

`samples/` 下的 7 个示例，正好覆盖了常见使用姿势：

| 示例 | 用途 | 对应章节 |
| --- | --- | --- |
| `QuickStartTxRx` | 双通道收发、经典 / FD 切换 | 第 26 章 |
| `Sniffer` | 总线嗅探/监听 | 第 26 章 |
| `Bridge` | 两个通道互桥（网关） | 第 26 章 |
| `DualBusTest` | 双向压力测试 | 第 26 章 |
| `PeriodicTx` | 周期发送 | 第 10、26 章 |
| `ListEndpoints` | 枚举可用设备 | 第 7、26 章 |
| `Benchmark` | 吞吐性能测量 | 第 24、26 章 |

`tests/` 则以「测试矩阵（Matrix）」组织：`FilterMatrix`、`PeriodicMatrix`、`TransceiverMatrix`、`TestMatrix`，配合每个适配器内置的 `TestDataProvider`，在 Fake 后端上跑通跨适配器的一致性测试（第 25 章）。

## 2.7 一张「调用风景图」

最后，用一段伪代码勾勒出 CanKit 从「一行 Open」到「硬件收发」的完整链路，作为后续章节的索引：

```
CanBus.Open("socketcan://can0#netlink", cfg => cfg.Baud(500_000))
   │
   ├─ CanEndpoint.Parse(...)                 → 解析 scheme/path/query/fragment  （第 7 章）
   ├─ CanRegistry 查 scheme → RawEndpointRegistration                          （第 6 章）
   ├─ SocketCanEndpoint.Prepare(...)         → 构造 Provider/Options/Configurator（第 7、16 章）
   ├─ provider.Factory.CreateDevice(...)     → 创建设备                          （第 8、13 章）
   ├─ provider.Factory.CreateTransceivers(..)→ 按 ProtocolMode 选收发器          （第 8、13 章）
   ├─ provider.Factory.CreateBus(...)        → 创建总线（含 AsyncFramePipe）      （第 9、13 章）
   └─ bus.Transmit(frame) / bus.FrameObserved→ 经由 Transceiver 落到硬件          （第 4、5、9 章）
```

记住这条链路，后面每一章都是对它某一段的放大。

## 本章小结

- CanKit 的四大设计主线：统一 API、性能与背压、行为一致性 + 软件回退、可扩展可测试。
- 依赖方向单向向下：`Abstractions` 为地基，`Core` 与各适配器都依赖它。
- 多目标框架带来大量 `#if` 兼容代码，阅读时不要误以为是重复实现。
- 0.5.0 的帧模型统一是理解全书的钥匙。
- 七大示例 + 测试矩阵，是学习和验证 CanKit 的最佳入口。

## 延伸阅读

- 仓库 `README.md` / `README_CN.md` / `CHANGELOG.md`。
- [第 3 章 整体架构与分层](03-architecture.md) —— 将本章的结构图细化到类级别。

---

[← 上一章：CAN 总线基础](01-can-bus-basics.md) | [返回目录](README.md) | [下一章：整体架构与分层 →](03-architecture.md)

