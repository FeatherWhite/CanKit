# 第 33 章 里程碑 5：实现第一个适配器

> **目标**：实现一个「内存环回」适配器——同一 hub 下的多个通道可以互相收发。
> **验收**：`mini://hub0/ch0` 发的帧，`mini://hub0/ch1` 能收到；通道释放后 Hub 不再持有它。

## 33.1 为什么先做内存适配器

第 20 章讲过 Virtual 适配器的价值：**零硬件依赖、逻辑完整、可测试**。我们也从它开始，这样能在不碰任何 P/Invoke 的前提下，把「总线 → 收发器 → 事件 → 队列」整条链路跑通。

结构：

```
src/MiniCan.Adapter.Memory/
├── MemoryAdapter.cs        # IMiniAdapter 实现（M3 骨架 + 本章补全）
├── MemoryProvider.cs       # IMiniModelProvider
├── MemoryHub.cs            # 会话中枢（广播 + Echo）
├── MemoryBus.cs            # IMiniBus 实现（核心）
└── MemoryTransceiver.cs    # IMiniTransceiver 实现
```

## 33.2 MemoryHub：会话中枢

Hub 负责「把一帧广播给同会话的其它通道」：

```csharp
using System.Collections.Concurrent;
using MiniCan.Abstractions;

namespace MiniCan.Adapter.Memory;

/// <summary>同一会话（hub）内所有通道的中枢，负责广播与 Echo。</summary>
public sealed class MemoryHub
{
    private static readonly ConcurrentDictionary<string, MemoryHub> _hubs =
        new(StringComparer.OrdinalIgnoreCase);

    public static MemoryHub Get(string name)
        => _hubs.GetOrAdd(name ?? "default", n => new MemoryHub(n));

    private readonly object _gate = new();
    private readonly List<MemoryBus> _channels = new();

    private MemoryHub(string name) => Name = name;

    public string Name { get; }

    internal void Attach(MemoryBus bus)
    {
        lock (_gate)
            if (!_channels.Contains(bus)) _channels.Add(bus);
    }

    internal void Detach(MemoryBus bus)
    {
        lock (_gate) _channels.Remove(bus);         // 释放时移除，避免泄漏
    }

    /// <summary>把发送者的一帧投递给本会话的其它通道；Echo 模式下也回环给自己。</summary>
    public void Broadcast(MemoryBus sender, MiniFrame frame)
    {
        List<MemoryBus> targets;
        lock (_gate)
            targets = _channels.Where(c => !ReferenceEquals(c, sender)).ToList();  // 快照后再投递

        foreach (var bus in targets)
            bus.Deliver(new MiniReceiveData(frame) { ReceiveTimestamp = TimeSpan.Zero });

        if (sender.Options.WorkMode == MiniWorkMode.Echo)
            sender.Deliver(new MiniReceiveData(frame) { ReceiveTimestamp = TimeSpan.Zero });
    }
}
```

两个关键细节（与第 20 章一致）：

- **`_hubs` 用 `ConcurrentDictionary` 按会话名复用**，同名会话共享 Hub；
- **`Broadcast` 先在锁内取快照，再在锁外投递**——避免「投递回调里又加锁」造成死锁。

## 33.3 MemoryTransceiver

收发器负责「最后一百米」：把帧交给 Hub（发送），或从总线取帧（接收）。对内存适配器而言，`Transmit` 只做校验，`Receive` 从队列取：

```csharp
using MiniCan.Abstractions;

namespace MiniCan.Adapter.Memory;

public sealed class MemoryTransceiver : IMiniTransceiver
{
    public int Transmit(IMiniBus bus, MiniFrame frame)
    {
        var options = bus.Options;

        // 协议模式与帧类型一致性校验（fail fast）
        if (frame.Kind == MiniFrameKind.Fd && options.ProtocolMode == MiniProtocolMode.Classic)
            throw new MiniFeatureNotSupportedException(MiniFeature.Fd, options.Features);
        if (frame.Kind == MiniFrameKind.Classic && options.ProtocolMode == MiniProtocolMode.Fd)
        {
            // FD 模式通常也接受经典帧；这里放行，仅作记录
        }
        return 1;   // 交给 Hub 广播
    }

    public int Transmit(IMiniBus bus, IReadOnlyList<MiniFrame> frames)
    {
        int sent = 0;
        foreach (var f in frames) sent += Transmit(bus, f);
        return sent;
    }

    public IEnumerable<MiniReceiveData> Receive(IMiniBus bus, int count, int timeOut)
    {
        // 内存适配器不需要轮询；直接把 Bus 队列里的帧交出去
        return ((MemoryBus)bus).DrainQueue(count, timeOut);
    }
}
```

> **CanKit 对照**：真实适配器的 `Receive` 会调用 `CAN_Read` / `read(fd)` 逐帧读（第 13 章）；这里只是把「读」替换成「出队」。

## 33.4 MemoryBus：核心实现

`MemoryBus` 要做四件事：**发送并广播、接收出队、事件分发（含过滤）、生命周期管理**。

```csharp
using System.Collections.Concurrent;
using System.Diagnostics;
using MiniCan.Abstractions;

namespace MiniCan.Adapter.Memory;

public sealed class MemoryBus : IMiniBus
{
    private readonly MemoryHub _hub;
    private readonly IMiniTransceiver _transceiver;
    private readonly MiniBusOptions _options;
    private readonly ConcurrentQueue<MiniReceiveData> _rx = new();   // M6 将替换为 FramePipe
    private Func<MiniFrame, bool>? _filter;
    private bool _disposed;

    internal MemoryBus(MemoryHub hub, MiniBusOptions options, IMiniTransceiver transceiver)
    {
        _hub = hub;
        _options = options;
        _transceiver = transceiver;

        _hub.Attach(this);          // 加入会话，此后可收到广播
        ApplyConfig();
    }

    public IMiniBusOptions Options => _options;

    /// <summary>从选项编译出软件过滤谓词（内存适配器没有硬件过滤）。</summary>
    private void ApplyConfig()
    {
        _filter = _options.Filters.Count > 0
            ? f => _options.Filters.Any(r => r.Match(f))     // 多条规则取「或」
            : null;
    }
```

### 33.4.1 发送

```csharp
    public int Transmit(MiniFrame frame, int timeOut = 0)
    {
        ThrowIfDisposed();

        // 只听模式不允许发送（真实控制器在此模式下无法产生 ACK）
        if (_options.WorkMode == MiniWorkMode.ListenOnly)
            throw new MiniCanException(MiniErrorCode.FeatureNotSupported,
                "Listen-Only mode cannot transmit.");

        var accepted = _transceiver.Transmit(this, frame);   // 交给收发器校验
        if (accepted > 0)
            _hub.Broadcast(this, frame);                     // 广播给同会话其它通道
        return accepted;
    }

    public int Transmit(IEnumerable<MiniFrame> frames, int timeOut = 0)
    {
        ThrowIfDisposed();
        int sent = 0;
        foreach (var f in frames) sent += Transmit(f, timeOut);
        return sent;
    }
```

> **注意**：`Transmit` 返回「被接受的数量」，语义与 CanKit 一致（第 4 章）。批量发送逐帧累加。

### 33.4.2 接收（拉模式）

```csharp
    public IReadOnlyList<MiniReceiveData> Receive(int count = 1, int timeOut = 0)
        => DrainQueue(count, timeOut);

    /// <summary>从接收队列出队；timeOut: -1 无限、0 立即返回、&gt;0 毫秒。</summary>
    internal IReadOnlyList<MiniReceiveData> DrainQueue(int count, int timeOut)
    {
        ThrowIfDisposed();

        var list = new List<MiniReceiveData>(Math.Max(1, Math.Min(count, 256)));
        if (count <= 0) return list;

        Stopwatch? sw = timeOut > 0 ? Stopwatch.StartNew() : null;

        while (list.Count < count)
        {
            while (list.Count < count && _rx.TryDequeue(out var data))
                list.Add(data);

            if (list.Count >= count) break;                                   // 够了
            if (timeOut == 0) break;                                          // 不等待
            if (sw is not null && sw.ElapsedMilliseconds >= timeOut) break;   // 超时

            Thread.Sleep(1);                                                  // 简单退避
        }
        return list;
    }
```

这段简单实现已经完整表达了 CanKit 的三种超时语义（`-1` / `0` / `>0`）。M6 会用 `Channel` + `Task` 把它升级为真异步。

### 33.4.3 投递与事件分发

```csharp
    /// <summary>由 Hub 调用：把一帧交付给本通道。</summary>
    internal void Deliver(MiniReceiveData data)
    {
        if (_disposed) return;

        var pred = _filter;
        if (pred is not null && !pred(data.Frame)) return;    // 软件过滤

        // 事件（推模式）——保护订阅者，绝不因回调异常中断分发
        try { Volatile.Read(ref FrameObserved)?.Invoke(this, data); }
        catch (Exception ex) { RaiseBackground(ex); }

        _rx.Enqueue(data);                                    // 队列（拉模式）
    }

    public event EventHandler<MiniReceiveData>? FrameObserved;
    public event EventHandler<Exception>? BackgroundExceptionOccurred;
    public event EventHandler<Exception>? FaultOccurred;

    private void RaiseBackground(Exception ex)
    {
        try { Volatile.Read(ref BackgroundExceptionOccurred)?.Invoke(this, ex); } catch { }
    }
```

「**先事件、后入队**」的顺序与 CanKit 的 `InternalDeliver` 一致（第 9 章）：推模式优先，拉模式兜底。

### 33.4.4 生命周期

```csharp
    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;

        _hub.Detach(this);                  // 从会话移除，避免 Hub 持有已释放通道

        while (_rx.TryDequeue(out _)) { }   // 清空队列
    }

    private void ThrowIfDisposed()
    {
        if (_disposed)
            throw new MiniCanException(MiniErrorCode.ChannelDisposed, "Bus has been disposed.");
    }
}
```

### 33.4.5 异步成员（M6 才实现）

```csharp
    public Task<IReadOnlyList<MiniReceiveData>> ReceiveAsync(
        int count = 1, int timeOut = 0, CancellationToken ct = default)
        => throw new NotSupportedException("Async receive is implemented in milestone 6.");

    public IAsyncEnumerable<MiniReceiveData> GetFramesAsync(CancellationToken ct = default)
        => throw new NotSupportedException("Async stream is implemented in milestone 6.");
```

> 把「未实现」显式抛出，好过静默返回空——这让里程碑进度一目了然。

## 33.5 补全 MemoryAdapter

现在把 M3 的骨架替换为真实实现：

```csharp
using MiniCan.Abstractions;
using MiniCan.Core;

namespace MiniCan.Adapter.Memory;

[MiniRegistryEntry("mini", Order = 0)]
public sealed class MemoryAdapter : IMiniAdapter
{
    public string Scheme => "mini";
    public IReadOnlyList<string> Alias => new[] { "memory" };
    public IReadOnlyList<IMiniModelProvider> Providers => new IMiniModelProvider[] { new MemoryProvider() };

    /// <summary>把 endpoint 解析为 (hub 名, 通道号)。</summary>
    internal static (string Hub, int Channel) ParseTarget(MiniEndpoint ep)
    {
        var hub = ep.Path;
        int channel = 0;

        var parts = hub.Split('/', StringSplitOptions.RemoveEmptyEntries);
        if (parts.Length > 0) hub = parts[0];
        if (parts.Length > 1 && int.TryParse(parts[1], out var c)) channel = c;
        else if (ep.TryGet("ch", out var s) && int.TryParse(s, out var c2)) channel = c2;

        if (string.IsNullOrWhiteSpace(hub)) hub = "default";
        return (hub, channel);
    }

    public PreparedContext Prepare(MiniEndpoint ep, Action<IMiniBusInitConfigurator>? configure)
    {
        var (hubName, channel) = ParseTarget(ep);
        var provider = new MemoryProvider();
        var (options, cfg) = provider.CreateChannelOptions();

        // 1) 由 endpoint 派生参数
        cfg.Channel($"ch{channel}").ChannelIndex(channel);
        if (ep.TryGet("baud", out var b) && uint.TryParse(b, out var baud)) cfg.BitRate(baud);
        if (string.Equals(ep.Fragment, "echo", StringComparison.OrdinalIgnoreCase))
            cfg.WorkMode(MiniWorkMode.Echo);

        // 2) 让调用方在上一步基础上覆盖
        configure?.Invoke(cfg);

        return new PreparedContext
        {
            Provider = provider,
            BusOptions = options,
            BusConfigurator = cfg,
            AllOptions = new List<MiniBusOptions> { options },
        };
    }

    public IMiniBus Open(MiniEndpoint ep, Action<IMiniBusInitConfigurator>? configure)
    {
        var ctx = Prepare(ep, configure);                 // 解析 + 配置
        var (hubName, _) = ParseTarget(ep);

        var hub = MemoryHub.Get(hubName);                 // 加入会话
        var transceiver = new MemoryTransceiver();        // 创建收发器
        return new MemoryBus(hub, (MiniBusOptions)ctx.BusOptions, transceiver);   // 创建总线
    }
}
```

**注意顺序**：先由 endpoint 派生参数，再执行调用方的 `configure`——这样调用方的显式设置拥有最终决定权（CanKit 也是这个顺序，见第 7 章）。

## 33.6 端到端 Demo

```csharp
using MiniCan.Abstractions;
using MiniCan.Core;

// 同一会话的两个通道
using var a = MiniBus.Open("mini://hub0/ch0", cfg => cfg.BitRate(500_000));
using var b = MiniBus.Open("mini://hub0/ch1", cfg => cfg.BitRate(500_000));

// B 订阅事件
b.FrameObserved += (_, e) =>
    Console.WriteLine($"B got id=0x{e.Frame.ID:X} len={e.Frame.Length}");

// A 发送
a.Transmit(MiniFrame.Classic(0x123, new byte[] { 0x11, 0x22, 0x33 }));

// B 主动拉取（超时 200ms）
foreach (var rx in b.Receive(1, timeOut: 200))
    Console.WriteLine($"B polled id=0x{rx.Frame.ID:X}");

// 不同会话互相隔离
using var c = MiniBus.Open("mini://hub1/ch0");
Console.WriteLine($"C received: {c.Receive(1, timeOut: 50).Count}");   // 应为 0
```

预期输出：

```
B got id=0x123 len=3
B polled id=0x123
C received: 0
```

## 33.7 验收测试

```csharp
public class MemoryAdapterTests
{
    [Fact]
    public void Two_Channels_In_Same_Hub_Can_Talk()
    {
        using var a = MiniBus.Open("mini://t1/ch0");
        using var b = MiniBus.Open("mini://t1/ch1");

        a.Transmit(MiniFrame.Classic(0x111, new byte[] { 1, 2 }));

        var rx = b.Receive(1, timeOut: 200);
        Assert.Single(rx);
        Assert.Equal(0x111, rx[0].Frame.ID);
    }

    [Fact]
    public void Different_Hubs_Are_Isolated()
    {
        using var a = MiniBus.Open("mini://iso-a/ch0");
        using var b = MiniBus.Open("mini://iso-b/ch0");

        a.Transmit(MiniFrame.Classic(0x222, new byte[] { 1 }));
        Assert.Empty(b.Receive(1, timeOut: 50));
    }

    [Fact]
    public void Sender_Does_Not_Receive_Its_Own_Frame_By_Default()
    {
        using var a = MiniBus.Open("mini://t2/ch0");
        a.Transmit(MiniFrame.Classic(0x333, new byte[] { 1 }));
        Assert.Empty(a.Receive(1, timeOut: 50));
    }

    [Fact]
    public void Echo_Mode_Loops_Back_To_Sender()
    {
        using var a = MiniBus.Open("mini://t3/ch0#echo");
        a.Transmit(MiniFrame.Classic(0x444, new byte[] { 1 }));
        Assert.Single(a.Receive(1, timeOut: 200));
    }

    [Fact]
    public void Disposed_Bus_Is_Removed_From_Hub()
    {
        var a = MiniBus.Open("mini://t4/ch0");
        using var b = MiniBus.Open("mini://t4/ch1");
        a.Dispose();

        b.Transmit(MiniFrame.Classic(0x555, new byte[] { 1 }));
        Assert.Empty(b.Receive(1, timeOut: 50));      // 不会抛异常 / 不崩溃
        Assert.Throws<MiniCanException>(() => a.Transmit(MiniFrame.Classic(0x1)));
    }

    [Fact]
    public void ListenOnly_Cannot_Transmit()
    {
        using var a = MiniBus.Open("mini://t5/ch0", cfg => cfg.WorkMode(MiniWorkMode.ListenOnly));
        Assert.Throws<MiniCanException>(() => a.Transmit(MiniFrame.Classic(0x1, new byte[] { 1 })));
    }
}
```

## 33.8 验收清单

- [ ] 同 hub 两通道可互通；不同 hub 隔离
- [ ] 发送者默认收不到自己的帧；`#echo` 时回环
- [ ] `ListenOnly` 发送抛异常
- [ ] 释放后从 Hub 移除，且再次使用抛 `ChannelDisposed`
- [ ] 三种超时语义（`-1` / `0` / `>0`）行为正确
- [ ] 全部测试通过

> **并发提示**：`Deliver` 可能在发送线程上被调用（因为 `Broadcast` 是同步的）。如果你的 `FrameObserved` 处理器要做重活，请自行切换线程——M6 的后台循环会进一步改变这一点。

## 33.9 与 CanKit 的差异

| 项 | CanKit VirtualBus | MiniCan MemoryBus | 何时需要补上 |
| --- | --- | --- | --- |
| 接收缓冲 | `AsyncFramePipe` | `ConcurrentQueue` | M6 |
| 异常策略 | `CanExceptionPolicy` + Dispatcher | 直接抛/直接触发 | M7 |
| 错误注入 | `VirtualBusHub.InjectError` | 未做 | 需要时加 |
| 设备生命周期 | `IOwnership` | 无设备层，略 | 接入真实 SDK 时（M8） |

## 本章小结

- 内存适配器把「硬件」替换为进程内 Hub，逻辑完整且零依赖。
- `MemoryBus` 实现发送/广播、接收出队、事件分发（含软件过滤）、生命周期管理。
- 「先事件、后入队」与「先 endpoint、后 configure」是两个关键顺序。
- Hub 在锁内快照、锁外投递，避免死锁。
- 用「同 hub 互通 / 异 hub 隔离 / Echo / 释放」四类测试固定行为。

## 延伸阅读

- [第 20 章 Virtual 虚拟适配器](20-virtual.md)。

---

[← 上一章：里程碑 4 门面与端点](32-hands-on-facade.md) | [返回目录](README.md) | [下一章：里程碑 6 异步流水线 →](34-hands-on-pipeline.md)



