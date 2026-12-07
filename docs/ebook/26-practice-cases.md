# 第 26 章 实战案例巡礼

> CanKit 自带 7 个示例，覆盖了从「收发一帧」到「吞吐压测」的完整光谱。本章逐一拆解，并指出它们分别演示了哪些 API。

## 26.1 QuickStartTxRx：一键收发

**演示**：双通道打开、经典/FD 切换、事件接收、同步与异步发送。

```csharp
// 打开两个通道（默认两个虚拟通道，同会话互通）
using var txBus = CanBus.Open(tx, cfg =>
{
    if (useFd) cfg.Fd(bitrate, dbitrate).SetProtocolMode(CanProtocolMode.CanFd).InternalRes(enableRes);
    else       cfg.Baud(bitrate).SetProtocolMode(CanProtocolMode.Can20).InternalRes(enableRes);
});
using var rxBus = CanBus.Open(rx, cfg => { /* 同样配置 */ });

// 事件驱动接收
rxBus.FrameObserved += (_, e) =>
{
    var fr = e.CanFrame;
    Console.WriteLine($"RX {(fr.FrameKind == CanFrameType.CanFd ? "FD" : "CL")} " +
                      $"{fr.IsExtendedFrame} id=0x{fr.ID:X} dlc={fr.Dlc} data={ToHex(fr.Data.Span)}");
};

// 构造帧
var id = extended ? 0x18DAF110 : 0x123;
CanFrame f = useFd
    ? CanFrame.Fd(id, new byte[] { 0x11, 0x22, 0x33, 0x44 }, brs, false, extended)
    : CanFrame.Classic(id, new byte[] { 0x11, 0x22, 0x33, 0x44 }, extended);

// 同步 + 异步发送
for (int i = 0; i < count; i++) { txBus.Transmit(f); await Task.Delay(100); }
for (int i = 0; i < count; i++) { await txBus.TransmitAsync(f); await Task.Delay(100); }
```

运行（默认使用虚拟总线，无需硬件）：

```bash
QuickStartTxRx --src virtual://alpha/0 --dst virtual://alpha/1 --fd --brs --count 5
```

**要点**：`ToHex` 用 `ArrayPool<char>.Shared` 租借字符数组来格式化十六进制——这是示例层面的性能示范。

## 26.2 Sniffer：总线嗅探器

**演示**：只读监听、过滤器（范围/掩码）、`GetFramesAsync` 异步流、Ctrl+C 取消。

```csharp
var endpoint = GetArg(args, "--endpoint") ?? "virtual://alpha/0";
bool listenOnly = HasFlag(args, "--listen-only");
bool useFd = HasFlag(args, "--fd");
var range = GetArg(args, "--range");     // 如 0x100-0x200
var mask  = GetArg(args, "--mask");      // 如 0x123:0x7FF

using var bus = CanBus.Open(endpoint, cfg =>
{
    if (useFd) cfg.SetProtocolMode(CanProtocolMode.CanFd).Fd(bitrate, dbitrate);
    else       cfg.SetProtocolMode(CanProtocolMode.Can20).Baud(bitrate);
    if (listenOnly) cfg.SetWorkMode(ChannelWorkMode.ListenOnly);   // 只听模式

    cfg.EnableErrorInfo().InternalRes(enableRes);

    if (!string.IsNullOrWhiteSpace(range))
    {
        var (min, max, ext) = ParseRange(range!);
        cfg.RangeFilter(min, max, ext ? CanFilterIDType.Extend : CanFilterIDType.Standard);
    }
    if (!string.IsNullOrWhiteSpace(mask))
    {
        var (acc, m, ext) = ParseMask(mask!);
        cfg.AccMask(acc, m, ext ? CanFilterIDType.Extend : CanFilterIDType.Standard);
    }
});

// .NET 8+ 用异步流
await foreach (var e in bus.GetFramesAsync(cts.Token))
    LogFrame(new CanReceiveDataView(e));
```

**要点**：
- `SetWorkMode(ChannelWorkMode.ListenOnly)` 进入只听模式，不影响总线；
- 同时演示**范围过滤**与**掩码过滤**两种配置；
- 用 `#if NET8_0_OR_GREATER` 区分「异步流」与「事件 + 阻塞」两种接收方式，体现多目标框架的处理。

## 26.3 Bridge：CAN 网关

**演示**：把一条总线的帧转发到另一条（可双向），异步流 + 异步发送。

```csharp
private static async Task Pump(ICanBus from, ICanBus to, CancellationToken ct, string tag)
{
#if NET8_0_OR_GREATER
    await foreach (var e in from.GetFramesAsync(ct))
    {
        await to.TransmitAsync(e.CanFrame, ct);     // 收到即转发
    }
#else
    while (!ct.IsCancellationRequested)
    {
        var list = await from.ReceiveAsync(32, 50, ct);   // 批量拉取
        foreach (var e in list)
            await to.TransmitAsync(e.CanFrame, ct);
    }
#endif
}
```

主流程可选双向：

```csharp
var tasks = new List<Task> { Pump(srcBus, dstBus, cts.Token, "src->dst") };
if (bidir) tasks.Add(Pump(dstBus, srcBus, cts.Token, "dst->src"));
await Task.WhenAll(tasks);
```

**要点**：这是最典型的「网关 / 中继」模式；`GetFramesAsync` 的背压特性天然防止转发端过载。

## 26.4 PeriodicTx：周期发送

**演示**：`TransmitPeriodic`、`IPeriodicTx` 生命周期、Echo 模式、软件回退。

```csharp
using var bus = CanBus.Open(endpoint, cfg =>
{
    cfg.SetProtocolMode(fd ? CanProtocolMode.CanFd : CanProtocolMode.Can20)
       .InternalRes(enableRes)
       .SoftwareFeaturesFallBack(CanFeature.CyclicTx)     // 允许软件回退
       .SetWorkMode(echo ? ChannelWorkMode.Echo : ChannelWorkMode.Normal);
});

CanFrame frame = fd
    ? CanFrame.Fd(id, payload, brs, false, ext)
    : CanFrame.Classic(id, payload, ext);

using var periodic = bus.TransmitPeriodic(
    frame, new PeriodicTxOptions(TimeSpan.FromMilliseconds(period), repeat));

periodic.Completed += (_, __) => Console.WriteLine("Periodic TX completed.");

Console.ReadLine();     // 回车后释放 -> 停止周期发送
```

**要点**：
- `SoftwareFeaturesFallBack(CanFeature.CyclicTx)` 明确允许「硬件不支持时用软件周期发送」；
- `using` 在作用域结束时自动 `Stop()`（`IPeriodicTx.Dispose`）；
- `repeat = -1` 表示无限（默认），`Completed` 事件在到达次数时触发。

## 26.5 ListEndpoints：设备发现 + 能力探测

**演示**：`BusEndpointEntry.Enumerate`、`CanBus.QueryCapabilities`、按 scheme 过滤。

```csharp
var items = (schemes.Length == 0)
    ? BusEndpointEntry.Enumerate()
    : BusEndpointEntry.Enumerate(schemes);

Console.WriteLine("Discovered Endpoints:");
foreach (var ep in items)
{
    Console.Write("- ");
    Console.Write(ep.Endpoint);
    if (!string.IsNullOrWhiteSpace(ep.Title)) { Console.Write("  "); Console.Write(ep.Title); }
    if (ep.Meta != null && ep.Meta.Count > 0)
        Console.Write("  [" + string.Join(", ", ep.Meta.Select(kv => kv.Key + "=" + kv.Value)) + "]");

    var caps = CanBus.QueryCapabilities(ep.Endpoint);      // 打开前嗅探能力
    if (caps.Features != 0)
        Console.Write(" features:[" + string.Join(", ",
            ((CanFeature[])Enum.GetValues(typeof(CanFeature)))
              .Where(flag => flag == 0 ? caps.Features == 0 : caps.Features.HasFlag(flag))) + "]");

    Console.WriteLine();
}
```

运行：

```bash
ListEndpoints --scheme socketcan --scheme virtual
```

**要点**：这是探索新硬件时的**第一个该跑的程序**——先看有哪些端点、每个端点支持什么能力，再决定如何打开。

## 26.6 DualBusTest：双向压力与序列校验

**演示**：把一条总线当「测试仪（A）」，另一条当「被测设备（DUT，B）」，做双向压力测试并校验序列号。

它发送的帧把**序列号编码进 ID 低 8 位与载荷首字节**：

```csharp
// 基础 ID 的低 8 位保留给序列 0..255
var baseId = (uint)ParseInt(GetArg(args, "--baseid"), extended ? defaultBaseIdExt : defaultBaseIdStd);
baseId &= extended ? 0x1FFFFF00u : 0x00000700u;    // 清空低 8 位
```

接收侧用 `SequenceVerifier` 统计丢帧、重复、乱序、坏数据、错误帧：

```csharp
public void Feed(CanFrame fr)
{
    lock (_lock)
    {
        var seqFromId = fr.ID & 0xFF;
        var seqFromPayload = fr.Data.Length > 0 ? fr.Data.Span[0] : -1;
        if (seqFromPayload != seqFromId) BadData++;    // ID 与载荷不一致

        var delta = (seqFromId - _expected) & 0xFF;    // 8 位环形差值
        if (delta == 0)            { _expected = (_expected + 1) & 0xFF; }
        else
        {
            if (delta == 0xFF)     Duplicates++;       // 回退一格 = 重复
            else if (delta < 0x80) Lost += delta;      // 小幅前进 = 丢帧
            else                   OutOfOrder++;       // 大幅"前进" = 乱序
            _expected = (seqFromId + 1) & 0xFF;
        }
        Received++;
    }
}
```

**要点**：
- 用**环形序列号**（`& 0xFF`）在 8 位空间里区分「丢帧/重复/乱序」，非常巧妙；
- 同时统计 `ErrorFrames`（需 `EnableErrorInfo`）；
- 是回归验证硬件/线束质量的有力工具。

运行示例：

```bash
DualBusTest --a virtual://alpha/0 --b virtual://alpha/1 --count 1000 --fd --brs --len 64
DualBusTest --a kvaser://0 --b kvaser://1 --count 5000 --classic --bitrate 1000000
```

## 26.7 Benchmark：吞吐测量

**演示**：批量发送 + 异步接收，测量「帧/秒」。

```csharp
// 接收侧：异步流计数
var rxTask = Task.Run(async () =>
{
    await foreach (var e in rx.GetFramesAsync(cts.Token))
        if (Interlocked.Increment(ref received) >= frames) break;
    done.TrySetResult(received);
}, cts.Token);

// 发送侧：分批发送
const int batch = 64;
int sent = 0;
while (sent < frames)
{
    int take = Math.Min(batch, frames - sent);
    var list = new CanFrame[take];
    for (int i = 0; i < take; i++) list[i] = frame;
    take = await tx.TransmitAsync(list, -1);       // 超时 -1：无限等待
    sent += take;
}

var rate = totalRx / secs;
Console.WriteLine($"Elapsed: {totalTime.TotalMilliseconds:F1} ms, Throughput: {rate:F0} frames/s");
```

**要点**：
- **批量发送**（`batch = 64`）显著优于逐帧发送；
- 用 `Stopwatch` 测量；
- 通过 `--len` / `--fd` / `--brs` 对比不同配置下的吞吐。

运行：

```bash
Benchmark --src virtual://alpha/0 --dst virtual://alpha/1 --frames 50000 --len 8
Benchmark --src virtual://alpha/0 --dst virtual://alpha/1 --frames 50000 --fd --brs --len 64
```

## 26.8 各示例与知识点对照

| 示例 | 主要 API | 对应章节 |
| --- | --- | --- |
| QuickStartTxRx | `Open`、`Fd/Baud`、`Transmit/TransmitAsync`、`FrameObserved` | 4、5、7 |
| Sniffer | `ListenOnly`、`RangeFilter/AccMask`、`GetFramesAsync` | 4、9、26 |
| Bridge | `GetFramesAsync` + `TransmitAsync` | 9 |
| PeriodicTx | `TransmitPeriodic`、`SoftwareFeaturesFallBack`、Echo | 10 |
| ListEndpoints | `BusEndpointEntry.Enumerate`、`QueryCapabilities` | 7、8 |
| DualBusTest | 批量收发、错误帧、序列校验 | 12、24 |
| Benchmark | 批量发送、异步流、吞吐统计 | 9、24 |

## 26.9 没有硬件？用 Virtual！

以上示例的默认端点都是 `virtual://alpha/*`。这意味着**你无需任何 CAN 硬件，就能把所有示例跑起来**——这是 CanKit 非常贴心的设计（第 20 章）。

```bash
# 先起一个发送端
QuickStartTxRx --src virtual://alpha/0 --dst virtual://alpha/1 --count 10
# 另开一个进程做嗅探
Sniffer --endpoint virtual://alpha/1
```

## 本章小结

- 7 个示例覆盖了收发、嗅探、桥接、周期发送、设备发现、压力测试与基准测量。
- Sniffer 演示只读监听与过滤器；PeriodicTx 演示周期发送与软件回退。
- ListEndpoints 是探索硬件的「第一站」。
- DualBusTest 用环形序列号做精细的丢帧/乱序/重复统计。
- Benchmark 演示批量发送与吞吐测量。
- 所有示例默认走 Virtual 适配器，无硬件即可运行。

## 延伸阅读

- `samples/` 目录下的 7 个工程。
- [第 20 章 Virtual 虚拟适配器](20-virtual.md)。
- [第 27 章 编写自定义适配器](27-custom-adapter.md)。

---

[← 上一章：测试与质量保障](25-testing-quality.md) | [返回目录](README.md) | [下一章：编写自定义适配器 →](27-custom-adapter.md)

