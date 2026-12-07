# 第 30 章 里程碑 2：API 契约与配置器

> **目标**：定义 MiniCan 的所有「跨层契约」——接口、数据结构、选项、异常。
> **验收**：解决方案能编译；`IMiniBus` 等接口与配置器齐备。

## 30.1 设计思路

本章对应 CanKit 的第 4 章。核心原则：

1. **使用者只依赖接口**，不依赖任何适配器；
2. **初始化配置器（可写）** 与 **运行时选项（只读）** 分离；
3. **异常带错误码**，便于定位。

## 30.2 接收结果与能力标志

```csharp
namespace MiniCan.Abstractions;

/// <summary>一次接收的结果（帧 + 时间戳）。</summary>
public readonly record struct MiniReceiveData(MiniFrame Frame)
{
    public TimeSpan ReceiveTimestamp { get; init; }
    public DateTime SystemTimestamp { get; init; } = DateTime.Now;
}

/// <summary>设备/通道能力位标志。</summary>
[Flags]
public enum MiniFeature
{
    None       = 0,
    Classic    = 1 << 0,
    Fd         = 1 << 1,
    Filters    = 1 << 2,
    CyclicTx   = 1 << 3,
    ErrorFrame = 1 << 4,
    Echo       = 1 << 5,
}

/// <summary>协议模式。</summary>
public enum MiniProtocolMode
{
    Classic = 1,
    Fd      = 2,
}

/// <summary>工作模式。</summary>
public enum MiniWorkMode
{
    Normal     = 0,
    ListenOnly = 1,
    Echo       = 2,
}
```

## 30.3 过滤器规则（本里程碑先定义类型）

```csharp
public enum MiniFilterKind { Mask, Range }

/// <summary>一条过滤规则：掩码（A=accCode,B=mask）或范围（A=min,B=max）。</summary>
public readonly record struct MiniFilterRule(MiniFilterKind Kind, int A, int B, bool Extended = false)
{
    public bool Match(MiniFrame f)
    {
        if (f.IsExtended != Extended) return false;
        return Kind switch
        {
            MiniFilterKind.Mask  => (f.ID & B) == (A & B),
            MiniFilterKind.Range => f.ID >= A && f.ID <= B,
            _ => true,
        };
    }
}
```

把「规则 → 谓词」的判定直接放在规则上，是 CanKit `IFilterRule.Build()` 的极简化版本。

## 30.4 IMiniBus：核心契约

```csharp
public interface IMiniBus : IDisposable
{
    IMiniBusOptions Options { get; }

    /// <summary>发送单帧，返回被接受的数量（0 或 1）。</summary>
    int Transmit(MiniFrame frame, int timeOut = 0);

    /// <summary>批量发送，返回被接受的帧数（可能小于请求数）。</summary>
    int Transmit(IEnumerable<MiniFrame> frames, int timeOut = 0);

    /// <summary>拉取接收（timeOut: -1 无限，0 立即返回，&gt;0 毫秒）。</summary>
    IReadOnlyList<MiniReceiveData> Receive(int count = 1, int timeOut = 0);

    /// <summary>异步批量接收。</summary>
    Task<IReadOnlyList<MiniReceiveData>> ReceiveAsync(int count = 1, int timeOut = 0,
        CancellationToken ct = default);

    /// <summary>异步流式接收（.NET 8+）。</summary>
    IAsyncEnumerable<MiniReceiveData> GetFramesAsync(CancellationToken ct = default);

    /// <summary>收到新帧（推模式）。</summary>
    event EventHandler<MiniReceiveData>? FrameObserved;

    /// <summary>后台循环发生非致命异常。</summary>
    event EventHandler<Exception>? BackgroundExceptionOccurred;

    /// <summary>发生致命故障。</summary>
    event EventHandler<Exception>? FaultOccurred;
}
```

> **注意**：`ReceiveAsync` / `GetFramesAsync` 要到**里程碑 6** 才能真正工作。M5 的实现会先让它们抛 `NotSupportedException`——这是一种诚实的分步交付。

## 30.5 IMiniTransceiver：编解码契约

```csharp
public interface IMiniTransceiver
{
    /// <summary>把帧写到底层（设备/模拟）。</summary>
    int Transmit(IMiniBus bus, MiniFrame frame);

    int Transmit(IMiniBus bus, IReadOnlyList<MiniFrame> frames);

    /// <summary>从底层读帧（惰性序列）。</summary>
    IEnumerable<MiniReceiveData> Receive(IMiniBus bus, int count, int timeOut);
}
```

对应 CanKit 的 `ITransceiver`（第 4 章）。注意它把 `IMiniBus` 作为参数传入，而不是持有它——同一个收发器可被多个总线复用。

## 30.6 选项与配置器

### 30.6.1 运行时选项（只读）

```csharp
public interface IMiniBusOptions
{
    string? ChannelName { get; set; }
    int ChannelIndex { get; set; }
    MiniProtocolMode ProtocolMode { get; set; }
    MiniWorkMode WorkMode { get; set; }
    uint BitRate { get; set; }
    uint DataBitRate { get; set; }
    int AsyncBufferCapacity { get; set; }
    MiniFeature Features { get; set; }
    MiniFeature SoftwareFallback { get; set; }
    bool AllowErrorInfo { get; set; }
    List<MiniFilterRule> Filters { get; }
    Dictionary<string, object> Custom { get; }
}
```

### 30.6.2 初始化配置器（可写、链式）

```csharp
public interface IMiniBusInitConfigurator
{
    IMiniBusInitConfigurator Channel(string name);
    IMiniBusInitConfigurator ChannelIndex(int index);
    IMiniBusInitConfigurator BitRate(uint bps);
    IMiniBusInitConfigurator DataBitRate(uint bps);
    IMiniBusInitConfigurator Protocol(MiniProtocolMode mode);
    IMiniBusInitConfigurator WorkMode(MiniWorkMode mode);
    IMiniBusInitConfigurator AsyncBuffer(int capacity);
    IMiniBusInitConfigurator Filter(MiniFilterRule rule);
    IMiniBusInitConfigurator EnableErrorInfo();
    IMiniBusInitConfigurator SoftwareFallback(MiniFeature feature);
    IMiniBusInitConfigurator Custom(string key, object value);
}
```

### 30.6.3 默认实现

```csharp
public sealed class MiniBusOptions : IMiniBusOptions
{
    public string? ChannelName { get; set; }
    public int ChannelIndex { get; set; }
    public MiniProtocolMode ProtocolMode { get; set; } = MiniProtocolMode.Classic;
    public MiniWorkMode WorkMode { get; set; } = MiniWorkMode.Normal;
    public uint BitRate { get; set; } = 500_000;
    public uint DataBitRate { get; set; } = 2_000_000;
    public int AsyncBufferCapacity { get; set; } = 1024;
    public MiniFeature Features { get; set; } = MiniFeature.Classic | MiniFeature.Fd;
    public MiniFeature SoftwareFallback { get; set; } = MiniFeature.None;
    public bool AllowErrorInfo { get; set; }
    public List<MiniFilterRule> Filters { get; } = new();
    public Dictionary<string, object> Custom { get; } = new();
}

public sealed class MiniBusInitConfigurator : IMiniBusInitConfigurator
{
    private MiniBusOptions? _bound;
    private MiniBusOptions O => _bound ?? throw new InvalidOperationException("Not initialized.");

    /// <summary>由 Provider 调用，把配置器绑定到选项对象。</summary>
    public MiniBusInitConfigurator Init(MiniBusOptions options)
    {
        _bound = options;
        return this;
    }

    public IMiniBusInitConfigurator Channel(string name)        { O.ChannelName = name; return this; }
    public IMiniBusInitConfigurator ChannelIndex(int index)     { O.ChannelIndex = index; return this; }
    public IMiniBusInitConfigurator BitRate(uint bps)           { O.BitRate = bps; return this; }
    public IMiniBusInitConfigurator DataBitRate(uint bps)       { O.DataBitRate = bps; return this; }
    public IMiniBusInitConfigurator Protocol(MiniProtocolMode m){ O.ProtocolMode = m; return this; }
    public IMiniBusInitConfigurator WorkMode(MiniWorkMode m)    { O.WorkMode = m; return this; }
    public IMiniBusInitConfigurator AsyncBuffer(int capacity)   { O.AsyncBufferCapacity = capacity; return this; }
    public IMiniBusInitConfigurator Filter(MiniFilterRule rule) { O.Filters.Add(rule); return this; }
    public IMiniBusInitConfigurator EnableErrorInfo()           { O.AllowErrorInfo = true; return this; }
    public IMiniBusInitConfigurator SoftwareFallback(MiniFeature f) { O.SoftwareFallback |= f; return this; }
    public IMiniBusInitConfigurator Custom(string key, object value) { O.Custom[key] = value; return this; }
}
```

`Init(options)` 让配置器**直接写入**最终的 options 对象（而不是再拷贝一次），这样 `MiniBus.Open` 传入的 lambda 修改的就是即将生效的选项——这正是 CanKit 的做法（第 7 章）。

## 30.7 异常体系

```csharp
namespace MiniCan.Abstractions;

/// <summary>统一错误码。</summary>
public enum MiniErrorCode
{
    Unknown = 0,
    DeviceCreationFailed = 1001,
    ChannelOptionMismatch = 2001,
    ChannelInitializationFailed = 2002,
    ChannelDisposed = 2003,
    FeatureNotSupported = 5001,
    NotSupported = 5002,
}

public class MiniCanException : Exception
{
    public MiniCanException(MiniErrorCode code, string message, Exception? inner = null)
        : base(message, inner) => ErrorCode = code;

    public MiniErrorCode ErrorCode { get; }
}

public sealed class MiniFactoryException : MiniCanException
{
    public MiniFactoryException(MiniErrorCode code, string message) : base(code, message) { }
}

public sealed class MiniFeatureNotSupportedException : MiniCanException
{
    public MiniFeatureNotSupportedException(MiniFeature requested, MiniFeature available)
        : base(MiniErrorCode.FeatureNotSupported,
            $"Feature '{requested}' not supported. Available: {available}.")
    {
        Requested = requested; Available = available;
    }
    public MiniFeature Requested { get; }
    public MiniFeature Available { get; }
}
```

## 30.8 验收清单

- [ ] `MiniCan.Abstractions` 能编译
- [ ] `MiniFrame`、`MiniReceiveData`、`MiniFilterRule`、`MiniFeature` 齐备
- [ ] `IMiniBus` / `IMiniTransceiver` / `IMiniBusOptions` / `IMiniBusInitConfigurator` 齐备
- [ ] 异常体系带错误码
- [ ] 过滤器规则的 `Match` 逻辑可用单元测试验证

快速验证过滤器：

```csharp
[Fact]
public void Mask_Filter_Matches()
{
    var rule = new MiniFilterRule(MiniFilterKind.Mask, A: 0x123, B: 0x7FF);
    Assert.True(rule.Match(MiniFrame.Classic(0x123, new byte[] { 1 })));
    Assert.False(rule.Match(MiniFrame.Classic(0x124, new byte[] { 1 })));
}

[Fact]
public void Range_Filter_Matches()
{
    var rule = new MiniFilterRule(MiniFilterKind.Range, A: 0x100, B: 0x1FF);
    Assert.True(rule.Match(MiniFrame.Classic(0x150, new byte[] { 1 })));
    Assert.False(rule.Match(MiniFrame.Classic(0x200, new byte[] { 1 })));
}
```

## 30.9 与 CanKit 的差异

| 项 | CanKit | MiniCan | 备注 |
| --- | --- | --- | --- |
| 强类型配置器泛型 | `ICanBus<TConfigurator>` | 无 | 适配器变多后再加 |
| 生命周期绑定 | `IOwnership` | 无（M4 门面里手动） | 见第 7 章 |
| 能力嗅探 | `ICanCapabilityProvider` | 无（用静态 `Features`） | 见第 8 章 |

## 本章小结

- 契约层的关键是「接口 + 可写配置器 + 只读选项 + 带码异常」。
- 过滤器规则自带 `Match`，是谓词编译的最小形态。
- `Init(options)` 让配置器直接写入最终选项对象。
- 异步成员先定义、后实现，体现分步交付。
- 与 CanKit 的差异都是**刻意留白**，读者可按需补齐。

## 延伸阅读

- [第 4 章 抽象层详解](04-abstractions.md)。

---

[← 上一章：里程碑 1 统一帧模型](29-hands-on-frame.md) | [返回目录](README.md) | [下一章：里程碑 3 注册表 →](31-hands-on-registry.md)


