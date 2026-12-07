# 第 5 章 统一帧模型

> CAN FD 的出现曾让「帧类型」成为一个大麻烦：是定义两套帧类型，还是统一？CanKit 在 0.5.0 选择了后者。本章解析 `CanFrame` 的设计。

## 5.1 从「两种帧」到「一种帧」

在 0.5.0 之前，CanKit 有三种帧相关类型：`ICanFrame`、`CanClassicFrame`、`CanFdFrame`。这带来一连串问题：

- 每处收发都要 `if (frame is CanFdFrame fd) ... else ...`；
- 接口无法用 `in`/`ReadOnlySpan` 高效传递（多态引用类型）；
- 分配与装箱开销大。

0.5.0 引入**单一 `CanFrame`**，用一个 `CanFrameType` 字段区分经典 / FD：

```csharp
public enum CanFrameType
{
    Invalid = 0,
    Can20   = 1,   // 经典 CAN 2.0
    CanFd   = 2,   // CAN FD
    CanXl   = 3,   // CAN XL（预留）
}
```

## 5.2 CanFrame 的结构

`CanFrame` 被定义为一个 `readonly record struct`，这意味着：

- **值类型**：无堆分配、可装箱但不必要、可用 `in`/`Span` 高效传递。
- **record**：自带值相等（`Equals`）、`ToString`、`with` 表达式。
- **readonly**：实例不可变（除 `Flags` 用 `init` 只读初始化）。

```csharp
public readonly record struct CanFrame : IDisposable
{
    private const uint ID_EFF_MASK = 0x1FFFFFFF;   // 29 位扩展 ID
    private const uint ID_STD_MASK = 0x000007FF;   // 11 位标准 ID

    private readonly IMemoryOwner<byte>? _memoryOwner;  // 可选的载荷内存所有者
    internal readonly int _id;                          // 含标志位的原始 ID

    public CanFrameType FrameKind { get; }
    public ReadOnlyMemory<byte> Data { get; }
    public FrameFlags Flags { get; init; }

    // 关键：ID 会「剥离标志位」后再返回
    public int ID => (int)(_id & (IsExtendedFrame ? ID_EFF_MASK : ID_STD_MASK));

    public byte Dlc => LenToDlc(Data.Length);
    public int Len => Data.Length;

    public bool IsExtendedFrame => (Flags & FrameFlags.Ext) != 0;
    public bool IsRemoteFrame   => (Flags & FrameFlags.Rtr) != 0;
    public bool IsErrorFrame    => (Flags & FrameFlags.Error) != 0;
    public bool BitRateSwitch   => (Flags & FrameFlags.Brs) != 0;
    public bool ErrorStateIndicator => (Flags & FrameFlags.Esi) != 0;

    public void Dispose() => _memoryOwner?.Dispose();
}
```

一个精妙的细节：**`_id` 内部存储的是「原始 ID」，而 `ID` 属性按当前是标准帧还是扩展帧来掩码**。这样即使厂商 SDK 把标志位混进了 ID 字段，`CanFrame` 也能在读取时自动净化。

## 5.3 帧标志位 FrameFlags

```csharp
[Flags]
public enum FrameFlags : ushort
{
    None  = 0,
    Ext   = 1,       // 扩展帧（29 位 ID）
    Rtr   = 2,       // 远程请求帧
    Brs   = 4,       // 数据段速率切换（CAN FD）
    Esi   = 8,       // 发送端错误状态（CAN FD）
    Error = 16,      // 错误帧
}
```

用**位标志**而非多个布尔属性，让 `Flags` 可以用一个 `ushort` 承载全部状态，复制零成本。

## 5.4 创建帧：工厂方法

`CanFrame` 提供了一组语义清晰的静态工厂：

```csharp
// 经典帧：数据 = byte[]
CanFrame.Classic(0x123, new byte[] { 0x11, 0x22, 0x33 });
CanFrame.Classic(0x18DAF110, data, isExtendedFrame: true);
CanFrame.Classic(0x123, data, isExtendedFrame: false, isRemoteFrame: true);

// 经典帧：外部内存所有者（零拷贝 / 池化）
CanFrame.Classic(0x123, memoryOwner, isExtendedFrame: false, ownMemory: true);

// CAN FD 帧
CanFrame.Fd(0x123, data, BRS: true, ESI: false, isExtendedFrame: false);
CanFrame.Fd(0x123, memoryOwner, BRS: true);

// 通用：直接用 Flags 组合
CanFrame.Create(0x123, FrameFlags.Ext | FrameFlags.Brs, data);
```

内部构造器都会调用 `Validate(...)` 做长度检查：

```csharp
private ReadOnlyMemory<byte> Validate(ReadOnlyMemory<byte> src)
{
    if (FrameKind == CanFrameType.Can20 && src.Length > 8)
        throw new ArgumentOutOfRangeException($"payload:{src.Length}");

    _ = LenToDlc(src.Length); // 触发范围检查（>64 会抛异常）
    return src;
}
```

于是「经典帧塞 9 字节」「FD 帧塞 65 字节」都会在**创建时就失败**，而不是把错误帧送到总线上。

## 5.5 DLC 与字节长度的双向转换

CAN FD 的 DLC 编码是非线性的，CanKit 用两个静态方法精确实现：

```csharp
// DLC → 字节长度
public static int DlcToLen(byte dlc)
    => dlc <= 8 ? dlc : dlc switch
    {
        9 => 12, 10 => 16, 11 => 20, 12 => 24, 13 => 32, 14 => 48, 15 => 64,
        _ => throw new ArgumentOutOfRangeException(nameof(dlc))
    };

// 字节长度 → DLC
public static byte LenToDlc(int len)
{
    if (len < 0 || len > 64) throw new ArgumentOutOfRangeException(nameof(len));
    if (len <= 8) return (byte)len;
    return len switch
    {
        <= 12 => 9, <= 16 => 10, <= 20 => 11, <= 24 => 12,
        <= 32 => 13, <= 48 => 14, _ => 15,
    };
}
```

注意 `LenToDlc` 用的是**「向上取整到最近的合法档位」**语义：比如 13 字节会映射到 DLC=10（即 16 字节）。这是因为 CAN FD 只支持 12/16/20/24/32/48/64 这些长度档，实际传输会补齐。

`CanFrame.Dlc` 与 `CanFrameView.Dlc` 都直接委托给它，保证了全库一致。

## 5.6 内存所有权：一个容易被忽视的重点

`CanFrame` 实现 `IDisposable`，但它**不总是需要 Dispose**。关键在于载荷是从哪里来的：

| 创建方式 | 载荷来源 | 需要 Dispose？ |
| --- | --- | --- |
| `CanFrame.Classic(id, byte[])` | 普通数组 | 否（Dispose 是 no-op） |
| `CanFrame.Fd(id, byte[])` | 普通数组 | 否 |
| `CanFrame.Classic(id, memoryOwner, ownMemory: true)` | 池化内存（如 ArrayPool） | **是**，且 `ownMemory` 必须为 `true` |
| `CanFrame.Classic(id, memoryOwner, ownMemory: false)` | 借用外部内存 | 否（不拥有） |

实现上非常简洁：

```csharp
public void Dispose() => _memoryOwner?.Dispose();
```

配合 `IBufferAllocator`（第 24 章），CanKit 可以在热路径上**从对象池租借载荷内存**，收到 / 发完后归还，从而把 GC 压力降到最低。适配器在把厂商原始报文解组为 `CanFrame` 时，通常用 `bus.Options.BufferAllocator.Rent(...)`：

```csharp
// PcanClassicTransceiver 中的接收路径
var data = bus.Options.BufferAllocator.Rent(Math.Min(msg.LEN, (byte)8));
fixed (byte* src = msg.DATA)
fixed (byte* dst = data.Memory.Span)
    Unsafe.CopyBlockUnaligned(dst, src, (uint)data.Memory.Length);

var frame = CanFrame.Classic((int)pmsg.ID, data, isExt, isRtr,
    bus.Options.BufferAllocator.FrameNeedDispose, isErr);
```

> **最佳实践**：除非你明确从 `IBufferAllocator` 租借了内存，否则不要纠结 `Dispose`。CanKit 默认分配器 `DefaultBufferAllocator` / `ArrayPoolBufferAllocator` 会通过 `FrameNeedDispose` 标志告诉你该不该释放。

## 5.7 CanFrameView：零成本只读视图

`CanFrameView` 是 `CanFrame` 的「只读投影」，用于事件订阅等场景，避免暴露可释放的原始帧：

```csharp
public readonly record struct CanFrameView
{
    private readonly int _id;

    public CanFrameView(in CanFrame frame) { /* 逐字段拷贝 */ }
    public CanFrameView(CanFrameType frameKind, int rawId, ReadOnlyMemory<byte> data, FrameFlags flags) { ... }

    public int ID => (int)(_id & (IsExtendedFrame ? ID_EFF_MASK : ID_STD_MASK));
    public CanFrameType FrameKind { get; }
    public ReadOnlyMemory<byte> Data { get; }
    public FrameFlags Flags { get; }

    public byte Dlc => CanFrame.LenToDlc(Data.Length);
    public int Len => Data.Length;
    public bool IsExtendedFrame => (Flags & FrameFlags.Ext) != 0;
    public bool IsErrorFrame    => (Flags & FrameFlags.Error) != 0;
    public bool BitRateSwitch   => (Flags & FrameFlags.Brs) != 0;
    public bool ErrorStateIndicator => (Flags & FrameFlags.Esi) != 0;
    public bool IsRemoteFrame   => (Flags & FrameFlags.Rtr) != 0;
}
```

它**没有** `_memoryOwner`，因此不拥有内存、不实现 `IDisposable`——语义上就是「只看看，别带走」。`FrameObserved` 事件传递的 `CanReceiveDataView.CanFrame` 正是它。

## 5.8 构造期校验：把错误挡在总线之外

回顾 `Validate`：它保证 FrameKind 与载荷长度自洽。结合 `LenToDlc` 的范围检查，得到两条硬约束：

- 经典帧载荷 ≤ 8 字节；
- 任意帧载荷 ≤ 64 字节。

这带来一个重要的工程收益：**非法帧在创建时就抛 `ArgumentOutOfRangeException`，而不会作为畸形报文污染总线**。在调试 CAN 通信问题时，这种「fail fast」能节省大量时间。

## 5.9 使用建议

```csharp
// ✅ 从数组创建（最常见）
var f = CanFrame.Classic(0x123, new byte[] { 0x11, 0x22 });

// ✅ 扩展 ID + RTR
var rtr = CanFrame.Classic(0x18DAF110, default, isExtendedFrame: true, isRemoteFrame: true);

// ✅ CAN FD + BRS
var fd = CanFrame.Fd(0x123, new byte[] { 0x01, 0x02, 0x03 }, BRS: true);

// ✅ 需要时用池化内存（框架内部会做，业务代码一般无需手动）
using var owner = ArrayPool<byte>.Shared.Rent(64); // 或框架的 IBufferAllocator

// ❌ 不要跨线程长期持有 FrameObserved 里拿到的 Data——它可能在下一帧被回收
```

## 本章小结

- 0.5.0 把三种帧类型统一为单一 `CanFrame`（`readonly record struct`），消除了类型分支与装箱。
- `Flags` 用位标志承载 Ext/Rtr/Brs/Esi/Error，`ID` 读取时自动剥离标志位。
- 静态工厂 `Classic/Fd/Create` 在**构造期**校验长度，杜绝畸形帧。
- `CanFrame` 是否需 `Dispose` 取决于载荷来源；由 `IBufferAllocator.FrameNeedDispose` 决定。
- `CanFrameView` / `CanReceiveDataView` 是零成本只读投影，供 `FrameObserved` 使用。

## 延伸阅读

- [第 11 章 位时序求解器](11-bit-timing.md)
- [第 24 章 性能与内存优化](24-performance-memory.md)
- 源码：`CanKit.Abstractions/API/Can/Definitions/CanFrame.cs`、`API/Common/Definitions/CanStructs.cs`。

---

[← 上一章：抽象层详解](04-abstractions.md) | [返回目录](README.md) | [下一章：注册表与自动发现 →](06-registry.md)

