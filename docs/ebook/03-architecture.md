# 第 3 章 整体架构与分层

> 本章回答一个核心问题：**CanKit 是如何把「用户 API」「运行时内核」「厂商适配」三层解耦的？**

## 3.1 一张分层图

CanKit 的命名空间与目录结构，几乎就是它的分层设计文档：

```
┌─────────────────────────────────────────────────────────────────────┐
│ 用户代码                                                             │
│   CanBus.Open(...) / CanFrame.Classic(...) / bus.Transmit(...)      │
└───────────────────────────────▲─────────────────────────────────────┘
                                │ 面向用户的 API
┌───────────────────────────────┴─────────────────────────────────────┐
│ CanKit.Abstractions · API 层                                         │
│   API/Can        : ICanBus, ICanDevice, ITransceiver, ICanErrorInfo  │
│   API/Common     : ICanOptions, IOptionsConfigurator, PeriodicTx*    │
│   API/Transport  : IIsoTpChannel, IIsoTpScheduler                    │
└───────────────────────────────▲─────────────────────────────────────┘
                                │ 实现 / 使用
┌───────────────────────────────┴─────────────────────────────────────┐
│ CanKit.Core（运行时内核）                                             │
│   CanBus（门面）  CanRegistry（注册表 + 自动发现）                    │
│   Utils: AsyncFramePipe / SoftwarePeriodicTx / BitTimingSolver / ... │
│   Diagnostics: CanBusExceptionDispatcher / CanKitLogger              │
└───────────────────────────────▲─────────────────────────────────────┘
                                │ 面向适配器厂商的 SPI
┌───────────────────────────────┴─────────────────────────────────────┐
│ CanKit.Abstractions · SPI 层                                         │
│   SPI/Factories  : ICanFactory                                       │
│   SPI/Providers  : ICanModelProvider, ICanCapabilityProvider         │
│   SPI/Registry   : ICanRegister, ICanRegisterFactory, ...            │
│   SPI/Common     : IBufferAllocator, IOwnership                      │
└───────────────────────────────▲─────────────────────────────────────┘
                                │ 实现
┌───────────────────────────────┴─────────────────────────────────────┐
│ 适配器层（PCAN / Kvaser / SocketCAN / ZLG / Vector / ControlCAN /    │
│          Virtual）—— 每个适配器实现 SPI，并在启动时向注册表注册       │
└─────────────────────────────────────────────────────────────────────┘
```

## 3.2 API 与 SPI：同一个程序集，两副面孔

一个很有意思的设计：**用户 API 和厂商 SPI 都放在 `CanKit.Abstractions` 里**。为什么要放一起？

理由有三：

1. **避免循环依赖**。适配器需要实现 SPI，而 SPI 又需要引用 API 中的 `CanFrame`、`ICanBus` 等类型。如果 API / SPI 分成两个包，适配器就要同时引用两个；而它们本就要一起演进，合成一个包反而更内聚。
2. **契约集中**。所有「跨层契约」在一个程序集里，便于版本管理与兼容性评估。
3. **命名空间做了区分**。`CanKit.Abstractions.API.*` 面向使用者，`CanKit.Abstractions.SPI.*` 面向实现者，阅读时一目了然。

> 判断某接口属于 API 还是 SPI 的简单标准：**如果使用者会直接调用它，就在 API；如果只有适配器实现者会实现它，就在 SPI。**

## 3.3 三种「配置器」对象的生命周期

CanKit 里有一组容易混淆的接口，必须厘清它们的生命周期：

| 对象 | 接口 | 生命周期 | 可变性 |
| --- | --- | --- | --- |
| 初始化配置器 | `IDeviceInitOptionsConfigurator` / `IBusInitOptionsConfigurator` | 打开阶段（`Open` 时传入 lambda） | **可变**（链式 `cfg.Baud(...)`） |
| 初始化选项 | `IDeviceOptions` / `IBusOptions` | 打开阶段被填充 | 由配置器写入 |
| 运行时配置器 | `IDeviceRTOptionsConfigurator` / `IBusRTOptionsConfigurator` | 贯穿整个总线生命周期 | **只读**（`bus.Options`） |

一句话总结：

- **打开时**用 `IBusInitOptionsConfigurator`（可写）来设置参数；
- **打开后**用 `bus.Options`（`IBusRTOptionsConfigurator`，只读）来查看/使用参数。

```csharp
// 打开时：Init 配置器，可写
using var bus = CanBus.Open("socketcan://can0", cfg =>
{
    cfg.Baud(500_000)                 // IBusInitOptionsConfigurator
       .SetProtocolMode(CanProtocolMode.Can20)
       .EnableErrorInfo();
});

// 打开后：RT 配置器，只读
var cap = bus.Options.Capabilities;
int capacity = bus.Options.AsyncBufferCapacity;
```

## 3.4 数据流：一帧的旅程

理解分层最好的方式，是跟踪「一帧」从应用到硬件的完整数据流。

### 3.4.1 发送路径

```
用户: bus.Transmit(frame)
  │
  ▼
[Bus 实现，例如 PcanBus]                    ← 适配器层
  │  Transmit(frames, timeOut)
  ▼
[Transceiver，例如 PcanClassicTransceiver]  ← 适配器层（协议相关）
  │  将 CanFrame 编组为厂商 TpcanMsg
  ▼
[PcanBasicNative.CAN_Write(...)]            ← P/Invoke → PCANBasic.dll
  │
  ▼
硬件：CAN_H / CAN_L
```

### 3.4.2 接收路径（后台轮询 → 事件 / 队列）

```
硬件中断 → 驱动缓冲
  │
  ▼
[后台接收循环]  Transceiver.Receive(bus, count)   ← 适配器层
  │  把厂商原始报文解组为 CanReceiveData
  ▼
[Bus 实现]
  ├─ Filter 判定（硬件 / 软件）
  ├─ 触发 FrameObserved / FrameReceived 事件     ← 同步回调订阅者
  └─ 写入 AsyncFramePipe<CanReceiveData>          ← 供 ReceiveAsync/GetFramesAsync 拉取
```

这解释了 CanKit 的两套接收范式：

- **推（Push）**：订阅 `FrameObserved` 事件，被动接收。
- **拉（Pull）**：调用 `Receive(...)` / `ReceiveAsync(...)` / `GetFramesAsync(...)`，从管道取帧。

两者共享同一条后台接收循环（第 9 章详述 `AsyncFramePipe`）。

## 3.5 依赖倒置：注册表如何解耦

若不采用注册表，`CanBus.Open` 就得硬编码「scheme → 适配器」的映射：

```csharp
// ❌ 反面例子：门面直接依赖所有适配器
switch (scheme)
{
    case "pcan":     return PcanEndpoint.Open(...);
    case "kvaser":   return KvaserEndpoint.Open(...);
    // ... 每加一个适配器都要改这里
}
```

CanKit 采用**依赖倒置 + 自动发现**：

1. 每个适配器提供若干 `ICanRegister` 实现，用 `[CanRegistryEntry(...)]` 标注。
2. `CanRegistry` 在首次访问时，扫描当前 `AppDomain` 内所有程序集，找出所有带该特性的注册类，实例化并执行注册管道。
3. 注册结果填充若干张表：`_providers`（DeviceType→Provider）、`_factories`（FactoryId→Factory）、`_handlers`（scheme→打开函数）、`_enumerators`（scheme→枚举函数）。

于是 `CanBus.Open` 只需查表：

```csharp
public static ICanBus Open(string endpoint, Action<IBusInitOptionsConfigurator>? configure = null)
{
    if (BusEndpointEntry.TryOpen(endpoint, configure, out var bus) && bus != null)
        return bus;
    throw new CanFactoryException(CanKitErrorCode.DeviceCreationFailed,
        $"No endpoint handler registered for '{endpoint}'.");
}
```

**新增适配器 = 新增一个程序集，无需改动 Core**。这就是开闭原则的落地（第 6 章详解注册表）。

## 3.6 适配器内部的分层

每个适配器内部又遵循一致的分层（以 PCAN 为例）：

```
CanKit.Adapter.PCAN/
├── Pcan.cs                    # 强类型快捷入口（Pcan.Open(...)）
├── PcanFactory.cs             # SPI: ICanFactory
├── PcanProvider.cs            # SPI: ICanModelProvider + ICanCapabilityProvider
├── PcanEndpoint.cs            # Endpoint 解析 / 打开 / 准备 / 枚举
├── PcanBus.cs                 # ICanBus 实现（持有后台循环、事件、管道）
├── PcanPlatformGuard.cs       # 平台 / 原生库加载守卫
├── Options.cs                 # 选项与配置器定义
├── Registers/PcanCoreRegister.cs   # 向 CanRegistry 注册
├── Transceivers/
│   ├── PcanClassicTransceiver.cs   # 经典帧收发
│   └── PcanFdTransceiver.cs        # FD 帧收发
├── Native/PcanNative.cs            # P/Invoke 声明
├── Native/PcanNative.Fake.cs       # Fake 后端（测试用）
├── Definitions/, Diagnostics/, Utils/ ...
```

这套结构在 7 个适配器中高度一致（详见第 13 章），形成了 CanKit 的「适配器模板」。

## 3.7 横切关注点

有三类能力不属于任何单一层次，而是被各层共享：

1. **诊断与日志**（`CanKit.Core.Diagnostics`）：`CanKitLogger`、`CanBusExceptionDispatcher`、`CanExceptionPolicy`。
2. **缓冲与内存**（`CanKit.Abstractions.SPI.Common`）：`IBufferAllocator`、`ArrayPoolBufferAllocator`、`DefaultBufferAllocator`。
3. **工具**（`CanKit.Core.Utils`）：`AsyncFramePipe`、`SoftwarePeriodicTx`、`PreciseDelay`、`BitTimingSolver`、`QueuedTxCanBus`、`CanKitExtension`。

它们分别在第 9、10、11、12、24 章展开。

## 本章小结

- CanKit 分为「用户 API 层 / 运行时内核 / SPI / 适配器」四层，依赖方向单向向下。
- API 与 SPI 同处 `CanKit.Abstractions`，但命名空间严格区分，避免循环依赖。
- 初始化配置器（可写、临时）与运行时配置器（只读、长期）职责分明。
- 一帧数据从应用到硬件，经由 Bus → Transceiver → P/Invoke；接收则经后台循环分发给事件与管道。
- 注册表 + 自动发现实现了依赖倒置，新增适配器无需改动 Core。

## 延伸阅读

- [第 6 章 注册表与自动发现](06-registry.md)
- [第 8 章 SPI 扩展接口](08-spi-interfaces.md)
- [第 13 章 适配器共性模式](13-adapter-patterns.md)

---

[← 上一章：CanKit 项目概览](02-project-overview.md) | [返回目录](README.md) | [下一章：抽象层详解 →](04-abstractions.md)


