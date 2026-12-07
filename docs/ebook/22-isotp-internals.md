# 第 22 章 ISO-TP 实现剖析

> 本章深入到 `CanKit.Transport.IsoTp` 源码，看 ISO-TP 如何架设在统一的 `ICanBus` 之上。

## 22.1 层次结构

ISO-TP 相关代码分布在三个工程 / 命名空间：

```
CanKit.Abstractions/API/Transport/     ← 面向用户的接口与定义
├── IIsoTpChannel                       # 通道接口
├── IIsoTpScheduler                     # 调度器接口
└── Definitions/                        # IsoTpEndpoint / IsoTpOptions / IsoTpDatagram
        ▲
        │ 实现
CanKit.Transport.IsoTp/                 ← 传输层实体
├── Core/DefaultIsoTpChannel.cs         # IIsoTpChannel 默认实现
├── Core/IsoTpChannelCore.cs            # 单通道状态机（编码/重组/流控）
├── Core/IsoTpScheduler.cs              # 多通道调度（发送仲裁）
├── Core/Router.cs                      # 帧路由
├── Defines/                            # PciType / FlowStatus / RxFcPolicy ...
├── Registry/IsoTpRegistry.cs           # 通道注册
└── Utils/FrameCodec.cs                 # 帧编解码

CanKit.Protocol.IsoTp/                  ← 协议门面（对上层暴露）
```

## 22.2 IsoTpEndpoint：寻址的核心

`IsoTpEndpoint` 描述「用哪些 ID、何种寻址方式」通信：

```csharp
public sealed class IsoTpEndpoint
{
    public int TxId { get; private init; }        // 我方发送用的 CAN ID
    public int RxId { get; private init; }        // 我方接收用的 CAN ID
    public bool IsExtendedId { get; private init; }
    public AddressingFormat AddressingFormat { get; private init; } = AddressingFormat.Normal;
    public TargetType TargetType { get; private init; } = TargetType.Physical;
    public byte? SourceAddress { get; private init; }
    public byte? TargetAddress { get; private init; }
    public byte? ExtendedAddress { get; init; }

    public bool UsePayload => AddressingFormat is AddressingFormat.Extended or AddressingFormat.Mixed;
}
```

### 22.2.1 工厂方法

```csharp
// 标准寻址
IsoTpEndpoint.CreateNormal(txId, rxId, isExtend);

// 固定 29 位寻址（如 0x18DAF110）
IsoTpEndpoint.CreateNormalFixed(sourceAddress, targetAddress, TargetType.Physical);

// 扩展寻址（数据首字节带目标地址）
IsoTpEndpoint.CreateExtended(txId, rxId, isExtend, sourceAddress, targetAddress);

// 混合寻址（数据首字节带扩展地址）
IsoTpEndpoint.CreateMixed(txId, rxId, extendedAddress, isExtend);
```

### 22.2.2 发送/接收 ID 的解析

扩展/混合寻址需要把地址塞进数据首字节。`GetTxId` / `GetRxId` 返回「CAN ID + 可选的地址字节」：

```csharp
public (int idWithFlag, byte? addrByte) GetTxId()
{
    int id = IsExtendedId ? (TxId & CAN_EFF_MASK) : (TxId & CAN_SFF_MASK);
    byte? addr = AddressingFormat switch
    {
        AddressingFormat.Extended => TargetAddress,   // 扩展：目标地址
        AddressingFormat.Mixed    => ExtendedAddress, // 混合：扩展地址
        _ => null
    };
    return (id, addr);
}
```

固定寻址则把事情做在 ID 里（`Build29`）：

```csharp
private static int Build29(byte priority, byte pf, byte ps, byte sa)
    => ((priority << 24) | (pf << 16) | (ps << 8) | sa) & CAN_EFF_MASK;
```

`NormalFixed` 的 `prio=0x18, pf=0xDA` 正是诊断报文常见的 `0x18DAxxxx` 格式。

## 22.3 IsoTpOptions

```csharp
public class IsoTpOptions
{
    public bool CanPadding { get; set; }            // 是否补齐到固定长度
    public TimeSpan? GlobalBusGuard { get; set; }   // 全总线最小发送间隔
    public CanProtocolMode Protocol { get; set; }    // Can20 / CanFd
    public TimeSpan N_As, N_Ar, N_Bs, N_Br, N_Cs, N_Cr { get; set; }
    public IsoTpEndpoint Endpoint { get; set; } = new();
}
```

## 22.4 IsoTpDatagram：重组后的消息

重组完成后，上层拿到的是 `IsoTpDatagram`——一个不拥有内存语义的只读消息：

```csharp
public record IsoTpDatagram(IMemoryOwner<byte> Owner, IsoTpEndpoint Endpoint) : IDisposable
{
    public ReadOnlyMemory<byte> Memory => Owner.Memory;
    public void Dispose() => Owner.Dispose();     // 释放底层内存
}
```

它携带 `Endpoint`，便于在「一对多」场景下知道消息来自哪个端点。注意它是 `IDisposable`——使用后应 `Dispose` 以归还内存（与 `CanFrame` 同一套内存所有权理念）。

## 22.5 FrameCodec：编解码

`FrameCodec` 负责「把 PDU 切成帧」与「从帧还原 PDU」。

### 22.5.1 解析 PCI

```csharp
internal static bool TryParsePci(in CanReceiveData rx, in IsoTpEndpoint ep, out Pci pci)
{
    var data = rx.CanFrame.Data.Span;
    var pciStart = (ep.UsePayload ? 1 : 0);        // 扩展/混合寻址时 PCI 后移一字节
    var typeNum = data[pciStart] >> 4;
    var fd = rx.CanFrame.FrameKind == CanFrameType.CanFd;
    if (typeNum >= 4) { pci = default; return false; }
    var type = (PciType)typeNum;
    switch (type)
    {
        case PciType.SF:
            // 经典 CAN 下若长度位为 0 视为非法（TODO:错误数据处理）
            ...
        case PciType.FF:
            // 经典 CAN：长度 = (低4位<<8) | 下一字节
            // CAN FD：若低 4 位为 0 且下一字节为 0，则用后续 4 字节表示 32 位长度
            ...
        case PciType.FC:
            var fs = data[pciStart] & 0xF;
            if (fs > 3) { pci = default; return false; }
            pci = new Pci(type, 0, 0, (FlowStatus)fs, data[pciStart + 1], DecodeStmin(data[pciStart + 2]));
            break;
        case PciType.CF:
        default:
            pci = new Pci(type, 0, (byte)(data[pciStart] & 0xF), default, 0, TimeSpan.Zero);
            break;
    }
    return true;
}
```

### 22.5.2 构造帧

`BuildSF` / `BuildFF` / `BuildCF` / `BuildFC` 负责构造四种帧。以 CF 为例：

```csharp
internal static unsafe CanFrame BuildCF(in IsoTpEndpoint ep, IBufferAllocator allocator,
    byte sn, ReadOnlySpan<byte> chunk, bool padding, bool canfd)
{
    var pciStart = (ep.UsePayload ? 1 : 0);
    var len = chunk.Length + 2 + pciStart;
    var (id, exId) = ep.GetTxId();
    if (padding) len = canfd ? NextFdLen(len) : 8;   // 补齐到合法长度档

    var data = allocator.Rent(len);                  // 从池租借
    var span = data.Memory.Span;
    if (ep.UsePayload) span[0] = exId!.Value;         // 扩展地址在首字节
    span[pciStart] = (byte)(((byte)PciType.CF << 4) | (sn & 0xF));

    fixed (byte* src = chunk)
    fixed (byte* dst = span)
    {
        Unsafe.CopyBlockUnaligned(dst + pciStart + 1, src, (uint)chunk.Length);
        if (padding)
            Unsafe.InitBlockUnaligned(dst + pciStart + 1 + (uint)chunk.Length, 0,
                (uint)(len - pciStart - 1 - chunk.Length));
    }
    return canfd ? CanFrame.Classic(id, data, ep.IsExtendedId, allocator.FrameNeedDispose)
                 : CanFrame.Fd(id, data, ep.IsExtendedId, allocator.FrameNeedDispose);
}
```

注意它用了与适配器收发器相同的技巧：`allocator.Rent` + `Unsafe.CopyBlockUnaligned` + `padding`（补齐）。`NextFdLen` 把长度向上取整到 FD 合法档位。

## 22.6 IsoTpChannelCore：单通道状态机

`IsoTpChannelCore` 是 ISO-TP 的「心脏」，实现分段/重组/流控的完整状态机。它用两个枚举刻画收发状态：

```csharp
internal enum TxState { Idle, WaitFc, SendCf, WaitFcAfterBlock, Failed }
internal enum RxState { Idle, RecvCf }
```

### 22.6.1 发送操作与帧队列

每次 `SendAsync` 创建一个 `TxOperation`，其中持有一个待发送帧队列：

```csharp
internal sealed class TxOperation : IDisposable
{
    private readonly Queue<TxFrame> _pendingFrames = new();
    public TaskCompletionSource<bool> Tcs { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
    public int BS { get; set; } = 0;         // 流控返回的块大小
    public int TxCount { get; set; }
    public int TxAddress { get; }
    public int? ExtendAddress { get; }

    public void Enqueue(CanFrame canFrame, PciType type) => _pendingFrames.Enqueue(new TxFrame(canFrame, type));
    public TxFrame Dequeue() => _pendingFrames.Dequeue();
    public bool TryPeek(out TxFrame canFrame) { ... }
    public void Dispose() { while (_pendingFrames.Count != 0) _pendingFrames.Dequeue().Frame.Dispose(); }
}
```

`TaskCompletionSource<bool>` 让 `SendAsync` 返回的 Task 在整条消息发送完成（或被取消/失败）时完成——**异步 API 与状态机解耦**。

### 22.6.2 SendAsync：分段

```csharp
public Task<bool> SendAsync(ReadOnlySpan<byte> data, bool padding, bool canFd, CancellationToken ct)
{
    if (_tx != TxState.Idle)
        return Task.FromException<bool>(new IsoTpException(IsoTpErrorCode.Busy, "Channel busy", Endpoint));

    var operation = new TxOperation(Endpoint.TxId, Endpoint.TargetAddress);
    operation.Ctr = ct.Register(() => OnTxFailed(operation, default, new OperationCanceledException("User canceled send")), false);
    _pendingOperations.Enqueue(operation);

    var sfMax = CalcSfMax(canFd, Endpoint.UsePayload);
    if (data.Length <= sfMax)
    {
        operation.Enqueue(FrameCodec.BuildSF(Endpoint, _allocator, data, padding, canFd), PciType.SF);
    }
    else
    {
        operation.Enqueue(FrameCodec.BuildFF(Endpoint, _allocator, data.Length, data, canFd), PciType.FF);
        _tx = TxState.WaitFc;                   // 等流控
        int index = sfMax;
        int cfLen = CalcCfMax(canFd, Endpoint.UsePayload);
        byte sn = 0;
        while (index < data.Length)
        {
            operation.Enqueue(FrameCodec.BuildCF(Endpoint, _allocator, sn, data.Slice(index), padding, canFd), PciType.CF);
            sn = (byte)((sn + 1) % 16);         // SN 按 16 取模
            index += cfLen;
        }
    }
    return WaitSendAsync(operation.Tcs);

    async Task<bool> WaitSendAsync(TaskCompletionSource<bool> tcs) => await tcs.Task;

    int CalcSfMax(bool fd, bool extendAddress) => fd ? 62 : (extendAddress ? 6 : 7);
    int CalcCfMax(bool fd, bool extendAddress) => (fd ? 63 : 7) - (extendAddress ? 1 : 0);
}
```

要点：

1. **忙检查**：`_tx != TxState.Idle` 时直接返回 `Busy` 异常（一次只处理一条消息）。
2. **短消息走 SF，长消息走 FF + 多个 CF**。
3. **取消令牌注册**：`ct.Register(...)` 在取消时调用 `OnTxFailed`。
4. **SN 递增**：`(sn + 1) % 16`。

### 22.6.3 流控与调度交互

发送方在 `WaitFc` 状态下等待接收方的 FC；收到 FC（CTS）后进入 `SendCf`，按 `BS` 发一批 CF，再进入 `WaitFcAfterBlock`。`IsReadyToSendData` 判断当前是否该发下一帧（受 `STmin` 与全局总线间隔 `GlobalBusGuard` 约束）：

```csharp
var guard = globalGuard ?? TimeSpan.Zero;
var interval = guard > _currentStmin ? guard : _currentStmin;
if (interval <= TimeSpan.Zero || _lastCfTicks == 0) return true;
var elapsed = TimeSpan.FromSeconds((nowTicks - _lastCfTicks) / (double)Stopwatch.Frequency);
return elapsed >= interval;
```

### 22.6.4 接收重组

接收侧维护一组状态：

```csharp
private IMemoryOwner<byte>? _rxOwner;
private int _rxExpectedLength;   // FF 中声明的总长度
private int _rxReceivedBytes;
private byte _rxNextSn;          // 期望的下一个 SN
private int _rxBlockRemaining;   // 本块剩余可收帧数
```

收到 FF 时按总长度 `Rent` 一块内存；随后每收到 CF 就校验 SN、拷贝数据、递减 `_rxBlockRemaining`；到达 BS 或收满时发出 FC，重组完成则触发 `DatagramReceived`。

## 22.7 IsoTpScheduler：多通道调度

一个 `ICanBus` 上可以承载**多个** ISO-TP 通道（例如同时与多个 ECU 通信）。`IsoTpScheduler` 负责在它们之间调度：

```csharp
public async Task RunAsync(CancellationToken ct)
{
    _bus.FrameReceived += OnFrameReceived;
    _bus.BackgroundExceptionOccurred += OnBackgroundExceptionOccurred;
    TxOperationTransmitted += OnOperationTransmitted;
    TxOperationExceptionOccurred += OnTxExceptionOccurred;
    await Task.Delay(1);

    while (!ct.IsCancellationRequested)
    {
        // ① 流控帧优先发送
        foreach (var ch in _channels)
            while (true)
            {
                using var pf = ch.TryDequeueFC();
                if (pf is null) break;
                TransmitTxOperation(pf);
            }

        // ② 选择「就绪」的通道发送数据帧
        _candidates.Clear();
        var now = Stopwatch.GetTimestamp();
        foreach (var ch in _channels)
        {
            if (!ch.IsReadyToSendData(now, _globalBusGuard)) continue;
            if (!ch.TryPeekData(out var f)) continue;
            var score = Score(ch, f, now);
            _candidates.Add((score, ch));
        }

        if (_candidates.Count > 0 && RespectBusGuard(now))
        {
            _candidates.Sort((a, b) => b.score.CompareTo(a.score));   // 按优先级排序
            var (score, ch) = _candidates[0];
            if (ch.TryPeekOperation(out var operation))
            {
                TransmitTxOperation(operation);
                _lastDataTxTicks = Stopwatch.GetTimestamp();
            }
        }
    }
}
```

设计亮点：

1. **FC 优先**：流控帧必须先发，否则对端会超时。
2. **候选打分**：为每个就绪通道打分（源码中 `Score` 目前返回 `nowTicks * 1e-12`，即**尚未实现真正的优先级**，代码里标注了 `TODO:优先级计算`）。
3. **全局总线间隔**：`_globalBusGuard` 是所有通道 `GlobalBusGuard` 的最大值，保证整条总线上的最小发送间隔（`RespectBusGuard`）。

## 22.8 Router：帧的路由

一个总线上的所有收发帧 + 发送操作，需要路由到正确的通道。`Router` 负责匹配：

```csharp
internal sealed class Router
{
    public bool Route(in CanReceiveData rx)
    {
        foreach (var ch in _channels)
            if (ch.Match(rx)) { ch.OnRx(rx); return true; }
        return false;
    }

    public bool Route(IsoTpChannelCore.TxOperation tx, in IsoTpChannelCore.TxFrame frame)
    {
        foreach (var ch in _channels)
            if (ch.Match(tx)) { ch.OnTx(tx, frame); return true; }
        return false;
    }

    public bool Route(in IsoTpChannelCore.TxOperation tx, in IsoTpChannelCore.TxFrame frame, Exception exception)
    {
        foreach (var ch in _channels)
            if (ch.Match(tx)) { ch.OnTxFailed(tx, frame, exception); return true; }
        return false;
    }
}
```

`Match` 由各通道根据自己的 `Endpoint`（TxId/RxId/寻址格式）实现——这是「一总线多会话」的关键。

## 22.9 对外通道：DefaultIsoTpChannel 与适配器集成

`IIsoTpChannel` 是面向用户的接口：

```csharp
public interface IIsoTpChannel : IDisposable
{
    IsoTpOptions Options { get; }
    event EventHandler<IsoTpDatagram>? DatagramReceived;
    Task<bool> SendAsync(ReadOnlyMemory<byte> pdu, CancellationToken ct = default);
    Task<IsoTpDatagram> RequestAsync(ReadOnlyMemory<byte> request, CancellationToken ct = default);
    Task<IReadOnlyList<IsoTpDatagram>> ReceiveAsync(int count, int timeOutMs = 0, CancellationToken ct = default);
    IAsyncEnumerable<IsoTpDatagram> GetFramesAsync(CancellationToken cancellationToken = default);
}
```

`DefaultIsoTpChannel` 是通用实现，把用户调用转发给 `IsoTpChannelCore` 与 `IsoTpScheduler`：

```csharp
public sealed class DefaultIsoTpChannel : IIsoTpChannel
{
    internal IsoTpChannelCore Core { get; }
    internal IsoTpScheduler Scheduler { get; }

    public Task<bool> SendAsync(ReadOnlyMemory<byte> pdu, CancellationToken ct = default)
        => Core.SendAsync(pdu.Span, false, Options.Protocol == CanProtocolMode.CanFd, ct);

    private void OnCoreDatagramReceived(object? sender, IsoTpDatagram datagram)
        => DatagramReceived?.Invoke(this, datagram);
}
```

> **诚实提示**：在当前主线代码中，`DefaultIsoTpChannel` 的 `SendAsync` 已完整实现并通过 `DatagramReceived` 事件对外投递重组结果；而 `RequestAsync` / `ReceiveAsync` / `GetFramesAsync` 仍是**占位实现**（`throw new NotImplementedException()`）。这表明 ISO-TP 传输层仍在持续开发中——理解其状态机比依赖其完整 API 更重要。

### 22.9.1 与厂商总线集成（以 PCAN 为例）

适配器可以把 ISO-TP 通道架设在真实总线之上。PCAN 适配器提供了这样的集成入口：

```csharp
public static IIsoTpChannel Open(CanEndpoint endpoint, IsoTpOptions options,
    Action<IBusInitOptionsConfigurator>? cfg = null)
{
    var ctx = PcanEndpoint.Prepare(endpoint, cfg);
    var handle = PcanProvider.ParseHandle(ctx.BusOptions.ChannelName!);
    var (channel, lease) = PcanIsoTpBusMultiplexer.Acquire(handle,
        () => new PcanIsoTpScheduler(ctx.BusOptions),
        (bus) => new PcanIsoTpChannel((PcanIsoTpScheduler)bus, options));
    if (channel is IOwnership ownership)
        ownership.AttachOwner(lease);          // ISO-TP 通道释放时归还底层总线租约
    return channel;
}
```

这里体现了两个重要模式：

1. **复用 `Prepare`**：ISO-TP 的 endpoint 解析直接复用 CAN 适配器的 `Prepare`。
2. **总线复用器（Multiplexer）**：多个 ISO-TP 通道共享同一条物理总线时，用 `Acquire` 获得「通道 + 租约（lease）」，租约作为 owner 绑定生命周期（第 7 章 `IOwnership`）。

## 22.10 注册：IsoTpRegistry

ISO-TP 通道也有一套注册机制（`Registry/IsoTpRegistry.cs`、`RegisterIsoTpEntry.cs`），接口为 `IIsoTpRegister`（`SPI/Registry/Transports/IIsoTpRegister.cs`）。它与 CAN 的 `CanRegistry` 同构，采用相同的 `[CanRegistryEntry]` 特性与 Entry 管道（第 6 章），`CanRegistryEntryKind.Transport` 正是为此类扩展预留的分类。

这再次印证了 CanKit 架构的可扩展性：**CAN 适配器与上层传输协议，共享同一套注册/发现基础设施**。

## 本章小结

- ISO-TP 的代码分三层：Abstractions（接口）、Transport.IsoTp（实现）、Protocol.IsoTp（门面）。
- `IsoTpEndpoint` 封装寻址（Normal/NormalFixed/Extended/Mixed）；`GetTxId/GetRxId` 处理地址字节。
- `IsoTpDatagram` 是重组结果，携带 `Endpoint` 且需 `Dispose`。
- `FrameCodec` 负责 PCI 编解码与四种帧构造，复用 `IBufferAllocator` 与 `padding`。
- `IsoTpChannelCore` 用 `TxState/RxState` 实现分段、重组与流控状态机。
- `IsoTpScheduler` 在「一总线多通道」下调度，FC 优先、受全局总线间隔约束。
- `Router` 按 `Match` 路由帧；`DefaultIsoTpChannel` 是通用对外实现（部分 API 仍为占位）。
- 适配器可经 Multiplexer 把 ISO-TP 通道架设在真实总线上；注册机制与 CAN 同构。

## 延伸阅读

- [第 21 章 ISO-TP 协议基础](21-isotp-basics.md)
- [第 6 章 注册表与自动发现](06-registry.md) —— 同构的注册机制。
- 源码：`src/transports/CanKit.Transport.IsoTp/`、`src/protocols/CanKit.Protocol.IsoTp/`。

---

[← 上一章：ISO-TP 协议基础](21-isotp-basics.md) | [返回目录](README.md) | [下一章：原生互操作与 Fake 后端 →](23-native-interop.md)



