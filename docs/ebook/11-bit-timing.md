# 第 11 章 位时序求解器

> 想让 CAN 控制器以「500 kbps、采样点 87.5%」工作，通常需要给驱动一组 `BRP/TSEG1/TSEG2/SJW`。但用户只想说「500k」。CanKit 的 `BitTimingSolver` 负责这个翻译。

## 11.1 问题定义

回顾第 1 章的公式：

```
Ntq       = 1 + TSEG1 + TSEG2
BitRate   = f_clock / (BRP × Ntq)
采样点    = (1 + TSEG1) / Ntq
```

给定时钟 `f_clock`、目标比特率 `bitrate`、目标采样点 `samplePoint`，要反推出整数解 `(BRP, TSEG1, TSEG2, SJW)`。约束是：

- `BRP × Ntq = f_clock / bitrate` 必须整除（否则比特率不准）；
- `TSEG1/TSEG2/SJW` 要落在硬件允许的范围内；
- 采样点尽可能接近目标。

这是一个**带约束的整数搜索**问题。

## 11.2 相关数据结构

求解器的输入输出都定义在 `CanStructs.cs`。

### 11.2.1 BitTimingSegments：解

```csharp
public readonly record struct BitTimingSegments(uint Brp, uint Tseg1, uint Tseg2, uint Sjw)
{
    public uint Ntq => 1 + Tseg1 + Tseg2;
    public uint SamplePointPermille => (1 + Tseg1) * 1000 / Ntq;   // 千分比
    public uint BitRate(uint clockMHz) => (uint)(clockMHz * 1_000_000 / (Brp * Ntq));
    public override string ToString() => $"BRP={Brp}, TSEG1={Tseg1}, TSEG2={Tseg2}, SJW={Sjw}";
}
```

### 11.2.2 BitTimingLimits：约束

```csharp
public sealed record BitTimingLimits
{
    public int NtqMin { get; init; } = 8;
    public int NtqMax { get; init; } = 40;
    public int BrpMin { get; init; } = 1;
    public int BrpMax { get; init; } = 1024;
    public int Tseg1Min { get; init; } = 1;
    public int Tseg1Max { get; init; } = 256;
    public int Tseg2Min { get; init; } = 1;
    public int Tseg2Max { get; init; } = 128;
    public int SjwMin { get; init; } = 1;
    public int SjwMax { get; init; } = 128;
    public bool PreferLargerNtqWhenTied { get; init; } = true;
}
```

这些默认值来自常见控制器（如 SJA1000 系列、BxCAN 等）的交集。适配器可传入更严格的限制。

### 11.2.3 CanPhaseTiming：目标式 vs 分段式

```csharp
public readonly record struct CanPhaseTiming
{
    public bool IsTarget => Bitrate.HasValue;      // 由「比特率+采样点」指定
    public bool IsSegment => Segments != null;     // 由底层分段指定
    public uint? Bitrate { get; init; }
    public ushort? SamplePointPermille { get; init; }
    public BitTimingSegments? Segments { get; init; }

    public static CanPhaseTiming Target(uint bitrate, ushort? samplePointPermille = null) => ...;
    public static CanPhaseTiming FromSegments(BitTimingSegments segments) => ...;
}
```

这实现了「**易用模式**（说比特率就够）与**精确模式**（直接给 BRP/TSEG）」的并存。

## 11.3 核心算法

`FromSamplePoint` 通过遍历 `Ntq` 寻找最优解：

```csharp
public static BitTimingSegments FromSamplePoint(
    uint fClockMHz, uint targetBitrate, double samplePoint,
    BitTimingLimits? limits = null, uint? fixedSjw = null)
{
    if (samplePoint <= 0 || samplePoint >= 1) throw new ArgumentOutOfRangeException(nameof(samplePoint));

    var fClockHz = (long)fClockMHz * 1_000_000;
    var L = limits ?? new BitTimingLimits();
    BitTimingSegments? best = null;
    var bestErr = double.MaxValue;

    for (var ntq = (uint)L.NtqMin; ntq <= L.NtqMax; ntq++)
    {
        var denom = (long)targetBitrate * ntq;
        if (denom == 0) continue;

        var brpTimes = fClockHz / denom;
        if (brpTimes * denom != fClockHz) continue;      // 必须整除，否则比特率不准

        var brp = (uint)brpTimes;
        if (brp < L.BrpMin || brp > L.BrpMax) continue;

        var tseg1Star = samplePoint * ntq - 1.0;         // 由采样点反推 TSEG1
        var tseg1 = (uint)Math.Round(tseg1Star);
        tseg1 = Clamp<uint>(tseg1, (uint)L.Tseg1Min, Math.Min((uint)L.Tseg1Max, ntq - 2U));

        var tseg2 = ntq - tseg1 - 1U;
        if (tseg2 < L.Tseg2Min || tseg2 > L.Tseg2Max) continue;

        var sjw = fixedSjw ?? Math.Min(4, tseg2);
        if (sjw < L.SjwMin || sjw > L.SjwMax || sjw > tseg2) continue;

        var spActual = (1.0 + tseg1) / ntq;
        var err = Math.Abs(spActual - samplePoint);      // 采样点误差

        var take = err < bestErr ||
                   (Math.Abs(err - bestErr) < 1e-12 && best.HasValue &&
                    L.PreferLargerNtqWhenTied && ntq > best.Value.Ntq);

        if (best is null || take)
        {
            best = new BitTimingSegments(brp, tseg1, tseg2, sjw);
            bestErr = err;
        }
    }

    if (best is null)
        throw new InvalidOperationException("找不到可行的时序（请调整 limits：NTQ 范围、TSEG 限制或允许近似分频）。");

    return best.Value;
}
```

算法要点逐条：

1. **枚举 `Ntq`（从 `NtqMin` 到 `NtqMax`）**，而不是枚举 BRP。因为 `Ntq` 范围小（如 8–40），枚举量可控。
2. **整除校验**（`brpTimes * denom != fClockHz` → `continue`）：保证 `BRP × Ntq` 正好等于 `f_clock / bitrate`，比特率精确。
3. **由采样点反推 TSEG1**：`tseg1 ≈ samplePoint × ntq − 1`，再四舍五入并夹紧到合法范围（至少为 `ntq − 2`，给 Sync 和 TSEG2 各留 1）。
4. **`tseg2 = ntq − tseg1 − 1`**，再校验 TSEG2 约束。
5. **误差最小化**：以 `|实际采样点 − 目标采样点|` 为准则选最优；平局时按 `PreferLargerNtqWhenTied` 选更大 Ntq（更大 Ntq 通常抗抖动更好）。
6. **SJW 默认 `min(4, tseg2)`**：这是 CAN 的常见经验值。

## 11.4 CAN FD 的双相位求解

CAN FD 有仲裁段（Nominal）与数据段（Data）两个相位，两个相位可以有不同的比特率与采样点。`FromSamplePointFd` 分别求解：

```csharp
public static (BitTimingSegments Nominal, BitTimingSegments Data) FromSamplePointFd(
    uint fClockMHz,
    uint nomBitrate, double nomSamplePoint,
    uint dataBitrate, double dataSamplePoint,
    BitTimingLimits? nomLimits = null,
    BitTimingLimits? dataLimits = null)
{
    // 数据段速度更快，通常用更少的 NTQ
    nomLimits  ??= new BitTimingLimits { NtqMin = 8, NtqMax = 40 };
    dataLimits ??= new BitTimingLimits { NtqMin = 8, NtqMax = 20 };

    var nom = FromSamplePoint(fClockMHz, nomBitrate, nomSamplePoint, nomLimits);
    var dat = FromSamplePoint(fClockMHz, dataBitrate, dataSamplePoint, dataLimits);
    return (nom, dat);
}
```

为什么数据段 `NtqMax` 更小（20 vs 40）？因为数据段速率高，每比特时间短，若 NTQ 过多会导致每个 TQ 极短，反而对时钟精度要求更高、抗抖动更差。这是 CAN FD 位时序设计的经验法则。

## 11.5 配置器入口

使用者通常不需要直接调用求解器，而是通过配置器方法：

```csharp
using var bus = CanBus.Open("socketcan://can0", cfg =>
{
    cfg.Baud(500_000);                       // 经典 CAN，只给比特率
    // 或
    cfg.TimingClassic(500_000);              // 同上
    // 或（CAN FD）
    cfg.TimingFd(1_000_000, 2_000_000);      // 仲裁 1Mbps + 数据 2Mbps
});
```

`Baud` / `TimingClassic` / `TimingFd` 会构造对应的 `CanBusTiming`：

```csharp
public static CanBusTiming ClassicDefault(uint bitRate = 500_000)
    => new(new CanClassicTiming(CanPhaseTiming.Target(bitRate), null));

public static CanBusTiming FdDefault(uint bitRate = 500_000, uint dBitRate = 500_000)
    => new(new CanFdTiming(CanPhaseTiming.Target(bitRate), CanPhaseTiming.Target(dBitRate), null));
```

`CanBusTiming` 是一个「二选一」容器：

```csharp
public readonly record struct CanBusTiming
{
    public CanClassicTiming? Classic { get; init; }
    public CanFdTiming? Fd { get; init; }
}
```

各适配器在内部读取 `BitTiming`，必要时调用 `BitTimingSolver` 得到 `BRP/TSEG/SJW`，再翻译成厂商 SDK 的参数结构（例如 PCAN 的 `CAN_InitializeFD`、SocketCAN 的 `struct can_bittiming`）。

## 11.6 使用建议

- **常规场景**：直接给比特率（`cfg.Baud(500_000)`），让求解器选默认采样点。
- **需要精确控制**：用 `CanPhaseTiming.FromSegments(new BitTimingSegments(brp, tseg1, tseg2, sjw))` 直接指定。
- **特殊时钟**：若设备的参考时钟不是常见值，可能需要收紧 `BitTimingLimits`，让求解器只在合法域内搜索。
- **CAN FD**：仲裁段通常 500k–1M，数据段 2M–5M（甚至更高，取决于线束与收发器）。

## 本章小结

- 位时序求解是「给比特率 + 采样点，反推 BRP/TSEG1/TSEG2/SJW」的带约束整数搜索。
- `BitTimingSegments` 是解、`BitTimingLimits` 是约束、`CanPhaseTiming` 支持「目标式/分段式」两种指定。
- 算法枚举 `Ntq`、整除校验、反推 TSEG1、误差最小化，平局偏好更大 Ntq。
- CAN FD 双相位分别求解，数据段通常用更小的 NTQ 上限。
- 使用者通过 `Baud` / `TimingClassic` / `TimingFd` 即可，无需直接调用求解器。

## 延伸阅读

- [第 1 章 CAN 总线基础](01-can-bus-basics.md) —— 位时序公式回顾。
- 源码：`CanKit.Core/Utils/BitTimingSolver.cs`、`CanKit.Abstractions/API/Common/Definitions/CanStructs.cs`。

---

[← 上一章：周期发送与高精度定时](10-periodic-timing.md) | [返回目录](README.md) | [下一章：错误处理与诊断 →](12-errors-diagnostics.md)

