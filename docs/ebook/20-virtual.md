# 第 20 章 Virtual 虚拟适配器

> Virtual 适配器是 CanKit 里最特殊、也最实用的一个：它不依赖任何硬件，用**进程内的虚拟总线**模拟多通道 CAN 通信。开发、测试、CI、教学——都离不开它。

## 20.1 概览

- **包**：`CanKit.Adapter.Virtual`，依赖 `CanKit.Core`。
- **平台**：全平台（无原生依赖）。
- **scheme**：`virtual`。
- **DeviceType**：`Virtual`。

它没有 P/Invoke、没有驱动，因此是**理解 CanKit 架构的最佳范本**——第 27 章会以它为蓝本教你写适配器。

## 20.2 Endpoint 格式

```
virtual://sessionId/channelId
```

- **`sessionId`**：任意字符串；**同一 session 内的通道共享一个虚拟总线 Hub**，可以互相收发。
- **`channelId`**：整数（≥ 0）。

例：同一会话 `alpha` 下的 `virtual://alpha/0` 与 `virtual://alpha/1` 能互相通信；不同会话（`alpha` vs `beta`）互相隔离。

## 20.3 快速上手

```csharp
using CanKit.Core;
using CanKit.Core.Definitions;

// 同一会话的两个通道可以互通
using var a = CanBus.Open("virtual://alpha/0", cfg => cfg.Baud(500_000));
using var b = CanBus.Open("virtual://alpha/1", cfg => cfg.Baud(500_000));

var tx = CanFrame.Classic(0x111, new byte[] { 0x01, 0x02 });
a.Transmit(tx);

foreach (var rx in b.Receive(1, 100))
{
    var f = rx.CanFrame;
    Console.WriteLine($"b got 0x{f.ID:X} dlc={f.Dlc}");
}
```

## 20.4 核心：VirtualBusHub

`VirtualBusHub` 是虚拟总线的中枢，按 `SessionId` 复用：

```csharp
public sealed class VirtualBusHub
{
    private static readonly ConcurrentDictionary<string, VirtualBusHub> _hubs =
        new(StringComparer.OrdinalIgnoreCase);

    public static VirtualBusHub Get(string sessionId)
        => _hubs.GetOrAdd(sessionId ?? "default", s => new VirtualBusHub(s));

    private readonly List<VirtualBus> _channels = new();

    internal void Attach(VirtualBus bus) { ... }
    internal void Detach(VirtualBus bus) { ... }

    public void Broadcast(VirtualBus sender, CanFrame frame)
    {
        var data = new CanReceiveData(frame) { ReceiveTimestamp = TimeSpan.Zero };
        List<VirtualBus> targets;
        lock (_gate)
        {
            targets = _channels.Where(ch => !ReferenceEquals(ch, sender)).ToList();
        }

        foreach (var bus in targets)          // 发送给「其他」通道
            bus.InternalDeliver(data);

        if (sender.Options.WorkMode == ChannelWorkMode.Echo)   // Echo 模式回环给自己
            sender.InternalDeliver(data);
    }
}
```

要点：

- **广播语义**：发送者的帧被投递到会话内**所有其他**通道。
- **Echo 模式**：若发送通道处于 `Echo` 工作模式，帧还会回环给自己。
- **错误注入**：`InjectError(ICanErrorInfo)` 可向会话内所有通道注入错误帧，用于测试错误处理路径。
- 还维护 `BusState` 与 TEC/REC 计数（可 `SetBusState` / `SetErrorCounters`）。

## 20.5 VirtualBus 的分发

`VirtualBus.InternalDeliver` 实现了「事件 + 管道」双路分发，并应用软件过滤：

```csharp
internal void InternalDeliver(CanReceiveData data)
{
    var pred = _softwareFilterPredicate;
    if (_useSoftwareFilter && pred is not null && !pred(data.CanFrame))
        return;                                   // 软件过滤不通过则丢弃

    try { Volatile.Read(ref FrameReceived)?.Invoke(this, data); }
    catch (Exception e) { _exceptions.Report(e, CanExceptionSource.SubscriberCallback, ...); }

    try { Volatile.Read(ref FrameObserved)?.Invoke(this, new CanReceiveDataView(data)); }
    catch (Exception e) { _exceptions.Report(e, CanExceptionSource.SubscriberCallback, ...); }

    _asyncRx.Publish(data);                       // 推入异步管道
}
```

注意它同时触发 `FrameReceived`（旧）与 `FrameObserved`（新）两个事件，保持向后兼容。

## 20.6 仅软件过滤

Virtual 适配器不提供任何硬件过滤，`ApplyConfig` 中固定启用软件过滤：

```csharp
public void ApplyConfig(ICanOptions options)
{
    // software filter only
    _useSoftwareFilter = true;
    _softwareFilterPredicate = Options.Filter.FilterRules.Count > 0
        ? FilterRule.Build(Options.Filter.FilterRules)
        : null;
}
```

这演示了 `IFilterRule.Build()` → `Func<CanFrame, bool>` 的谓词编译（第 4 章）。

## 20.7 端点枚举

Virtual 的 `Enumerate` 硬编码两个会话各三个通道，方便嗅探示例：

```csharp
public static IEnumerable<BusEndpointInfo> Enumerate()
{
    var sessions = new[] { "alpha", "beta" };
    foreach (var s in sessions)
        for (int ch = 0; ch < 3; ch++)
            yield return new BusEndpointInfo
            {
                Scheme = "virtual",
                Endpoint = $"virtual://{s}/{ch}",
                Title = $"{s} ch{ch} (Virtual)",
                DeviceType = VirtualDeviceType.Virtual,
                Meta = new Dictionary<string, string> { { "session", s }, { "channel", ch.ToString() } }
            };
}
```

## 20.8 特殊能力与限制

| 能力 | 支持情况 |
| --- | --- |
| 经典 CAN / CAN FD | 模拟支持 |
| 过滤 | **仅软件** |
| 回环（Echo） | ✅ |
| 错误注入 | ✅（测试用） |
| 总线状态 / 计数 | ✅（可编程设置） |
| 时序精度 | 模拟，非真实硬件 |

> Virtual 的时序与错误帧都是**模拟**的。做硬件精度验证时，请使用真实适配器。

## 本章小结

- Virtual 适配器零原生依赖，用进程内 `VirtualBusHub` 模拟多通道 CAN。
- Endpoint 为 `virtual://sessionId/channelId`，同会话互通、异会话隔离。
- `Broadcast` 实现广播 + Echo；支持错误注入与可编程状态/计数。
- 仅软件过滤，是 `IFilterRule.Build()` 的直观示例。
- 是学习 CanKit 与编写新适配器的最佳范本。

## 延伸阅读

- [第 27 章 编写自定义适配器](27-custom-adapter.md) —— 以 Virtual 为蓝本。
- [第 26 章 实战案例巡礼](26-practice-cases.md) —— QuickStart 用 Virtual 做双通道演示。
- 源码：`src/adapters/CanKit.Adapter.Virtual/`。

---

[← 上一章：ControlCAN 适配器](19-controlcan.md) | [返回目录](README.md) | [下一章：ISO-TP 协议基础 →](21-isotp-basics.md)
