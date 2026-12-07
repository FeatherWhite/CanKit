# 第 29 章 里程碑 1：统一帧模型

> **目标**：定义 MiniCan 的数据基石——一个能用、够用、不啰嗦的帧类型。
> **验收**：能创建经典/FD 帧，DLC 与字节长度双向转换正确。

## 29.1 设计决策

先做三个决定（对应 CanKit 的第 5 章）：

1. **一种帧类型，还是多种？** → 一种。用 `Kind` 区分经典/FD，避免类型分支。
2. **值类型还是引用类型？** → 值类型（`readonly record struct`），消除热路径分配。
3. **标志位怎么放？** → 位标志 `[Flags]`，用一个 `ushort` 承载全部状态。

## 29.2 枚举与标志

`src/MiniCan.Abstractions/MiniFrame.cs`：

```csharp
namespace MiniCan.Abstractions;

/// <summary>帧类型：经典 CAN 2.0 或 CAN FD。</summary>
public enum MiniFrameKind
{
    Classic = 1,
    Fd      = 2,
}

/// <summary>帧标志位（位标志组合）。</summary>
[Flags]
public enum MiniFrameFlags : ushort
{
    None  = 0,
    Ext   = 1 << 0,   // 扩展帧（29 位 ID）
    Rtr   = 1 << 1,   // 远程请求帧
    Brs   = 1 << 2,   // 数据段速率切换（FD）
    Esi   = 1 << 3,   // 发送端错误状态（FD）
    Error = 1 << 4,   // 错误帧
}
```

## 29.3 MiniFrame 主体

```csharp
public readonly record struct MiniFrame
{
    private const int STD_MASK = 0x000007FF;        // 11 位
    private const int EXT_MASK = 0x1FFFFFFF;        // 29 位

    private readonly int _id;                        // 含标志位的原始 ID

    private MiniFrame(MiniFrameKind kind, int id, ReadOnlyMemory<byte> data, MiniFrameFlags flags)
    {
        Kind  = kind;
        _id   = id;
        Data  = Validate(kind, data);
        Flags = flags;
    }

    public MiniFrameKind Kind { get; }
    public ReadOnlyMemory<byte> Data { get; }
    public MiniFrameFlags Flags { get; }

    /// <summary>剔除标志位后的实际 ID。</summary>
    public int ID => _id & (IsExtended ? EXT_MASK : STD_MASK);

    public bool IsExtended => (Flags & MiniFrameFlags.Ext) != 0;
    public bool IsRemote   => (Flags & MiniFrameFlags.Rtr) != 0;
    public bool IsError    => (Flags & MiniFrameFlags.Error) != 0;
    public bool BitRateSwitch => (Flags & MiniFrameFlags.Brs) != 0;

    public int  Length => Data.Length;
    public byte Dlc    => LenToDlc(Data.Length);

    public override string ToString()
        => $"{Kind} ID=0x{ID:X} DLC={Dlc} Data={Convert.ToHexString(Data.Span)}";
}
```

三个与 CanKit 一致的要点：

- **`ID` 读取时按帧类型掩码**，即使上游把标志位混进 ID 也能自动净化；
- **全部状态放进 `Flags`**，`Flags` 用 `init` 只读初始化；
- **`record struct`** 自带值相等与 `with`，便于测试断言。

## 29.4 DLC 双向转换

CAN FD 的 DLC 是非线性编码，必须精确实现：

```csharp
public static int DlcToLen(byte dlc) => dlc <= 8 ? dlc : dlc switch
{
    9  => 12, 10 => 16, 11 => 20, 12 => 24,
    13 => 32, 14 => 48, 15 => 64,
    _  => throw new ArgumentOutOfRangeException(nameof(dlc)),
};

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

## 29.5 工厂方法 + 构造期校验

```csharp
public static MiniFrame Classic(int id, ReadOnlyMemory<byte> data = default,
    bool extended = false, bool remote = false, bool error = false)
{
    if (id < 0) throw new ArgumentOutOfRangeException(nameof(id));
    var flags = (extended ? MiniFrameFlags.Ext : 0)
              | (remote   ? MiniFrameFlags.Rtr : 0)
              | (error    ? MiniFrameFlags.Error : 0);
    return new MiniFrame(MiniFrameKind.Classic, id, data, flags);
}

public static MiniFrame Fd(int id, ReadOnlyMemory<byte> data = default,
    bool brs = false, bool esi = false, bool extended = false)
{
    if (id < 0) throw new ArgumentOutOfRangeException(nameof(id));
    var flags = (extended ? MiniFrameFlags.Ext : 0)
              | (brs      ? MiniFrameFlags.Brs : 0)
              | (esi      ? MiniFrameFlags.Esi : 0);
    return new MiniFrame(MiniFrameKind.Fd, id, data, flags);
}

private static ReadOnlyMemory<byte> Validate(MiniFrameKind kind, ReadOnlyMemory<byte> data)
{
    if (kind == MiniFrameKind.Classic && data.Length > 8)
        throw new ArgumentOutOfRangeException(nameof(data), "Classic CAN payload must be <= 8 bytes.");
    _ = LenToDlc(data.Length);        // 触发 0..64 范围检查
    return data;
}
```

**这就是「fail fast」**：非法帧在构造时就抛异常，绝不把畸形帧放上总线。

## 29.6 验收测试

`tests/MiniCan.Tests/FrameTests.cs`：

```csharp
using MiniCan.Abstractions;
using Xunit;

public class FrameTests
{
    [Fact]
    public void Classic_Frame_Keeps_Data()
    {
        var f = MiniFrame.Classic(0x123, new byte[] { 1, 2, 3 });
        Assert.Equal(MiniFrameKind.Classic, f.Kind);
        Assert.Equal(0x123, f.ID);
        Assert.Equal(3, f.Length);
        Assert.Equal(3, f.Dlc);
    }

    [Fact]
    public void Classic_Frame_Rejects_More_Than_8_Bytes()
        => Assert.Throws<ArgumentOutOfRangeException>(() => MiniFrame.Classic(0x1, new byte[9]));

    [Fact]
    public void Extended_Mask_Is_Applied()
        => Assert.Equal(0x1FFFFFFF & 0x1ABCDEF, MiniFrame.Classic(0x1ABCDEF, extended: true).ID);

    [Theory]
    [InlineData(9, 12)] [InlineData(10, 16)] [InlineData(13, 32)] [InlineData(15, 64)]
    public void Dlc_Maps_Fd_Lengths(byte dlc, int len)
    {
        Assert.Equal(len, MiniFrame.DlcToLen(dlc));
        Assert.Equal(dlc, MiniFrame.LenToDlc(len));
    }

    [Fact]
    public void Fd_Frame_Carries_Brs()
    {
        var f = MiniFrame.Fd(0x1, new byte[] { 1 }, brs: true);
        Assert.True(f.BitRateSwitch);
    }
}
```

## 29.7 验收清单

- [ ] `MiniFrame` 为 `readonly record struct`
- [ ] `Classic` / `Fd` 工厂可用，扩展/远程/BRS/ESI 标志正确
- [ ] 经典帧 > 8 字节、任意帧 > 64 字节会抛异常
- [ ] DLC 双向转换覆盖 0–15 全档
- [ ] 全部测试通过

## 29.8 与 CanKit 的差异

| 项 | CanKit | MiniCan（本章） | 何时需要补上 |
| --- | --- | --- | --- |
| 内存所有权 | `IMemoryOwner` + `Dispose` | 无 | 高频/池化时（第 24 章） |
| 只读视图 | `CanFrameView` | 无 | 事件订阅防误用时（第 5 章） |
| CAN XL | 预留 `CanXl` | 无 | 需要时加枚举值 |

## 本章小结

- 统一帧模型的核心决策：单一类型 + 值语义 + 位标志。
- `ID` 读取时掩码，`Flags` 承载全部状态。
- DLC 编码必须精确实现非线性表。
- 构造期校验把非法帧挡在总线之外。
- 用单元测试固定这些约定。

## 延伸阅读

- [第 5 章 统一帧模型](05-frame-model.md) —— CanKit 的完整版。

---

[← 上一章：实战规划](28-hands-on-overview.md) | [返回目录](README.md) | [下一章：里程碑 2 API 契约 →](30-hands-on-contracts.md)
