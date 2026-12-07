# 第 27 章 编写自定义适配器

> 本章以 Virtual 适配器为蓝本，带你从零实现一个 CanKit 适配器。读完本章，你就能把任意 CAN 硬件（或自研模拟器）接入 CanKit。

## 27.1 目标与最小清单

假设我们要实现一个名为 `MyCan` 的适配器，支持端点 `mycan://<device>/<channel>`。

回顾第 8 章的「十件套」，最小实现清单是：

```
① MyCanDeviceType        继承 DeviceType，声明 DeviceType 常量
② MyCanBusOptions        实现 IBusOptions
③ MyCanBusInitConfigurator  实现 IBusInitOptionsConfigurator
④ MyCanTransceiver       实现 ITransceiver
⑤ MyCanBus               实现 ICanBus<T>（+ IOwnership）
⑥ MyCanFactory           实现 ICanFactory
⑦ MyCanProvider          实现 ICanModelProvider
⑧ MyCanEndpoint          静态 Open/Prepare/Enumerate
⑨ MyCanRegister          [CanRegistryEntry] + 三个 ICanRegisterXxx
⑩ MyCan.cs               强类型快捷入口（可选）
```

## 27.2 第一步：DeviceType

```csharp
using CanKit.Abstractions.API.Common.Definitions;

namespace MyCompany.CanKit.Adapter.MyCan.Definitions;

public sealed record MyCanDeviceType : DeviceType
{
    public static readonly DeviceType MyCan = new MyCanDeviceType("MyCan");
    private MyCanDeviceType(string id) : base(id) { }
}
```

`DeviceType` 的构造函数即注册（第 6 章），Id 全库唯一。

## 27.3 第二步：选项与配置器

选项实现 `IBusOptions`，配置器通常继承 CanKit 提供的基类：

```csharp
public sealed class MyCanBusOptions : IBusOptions
{
    public MyCanBusOptions(ICanModelProvider provider)
    {
        Capabilities = new Capability(provider.StaticFeatures);
        Features = provider.StaticFeatures;
        BufferAllocator = new DefaultBufferAllocator();
    }

    public int ChannelIndex { get; set; }
    public string? ChannelName { get; set; }
    public CanBusTiming BitTiming { get; set; } = CanBusTiming.ClassicDefault();
    public bool InternalResistance { get; set; }
    public ChannelWorkMode WorkMode { get; set; } = ChannelWorkMode.Normal;
    public TxRetryPolicy TxRetryPolicy { get; set; } = TxRetryPolicy.AlwaysRetry;
    public CanProtocolMode ProtocolMode { get; set; } = CanProtocolMode.Can20;
    public ICanFilter Filter { get; set; } = new CanFilter();      // 参见 CanKit.Core.Definitions
    public CanFeature EnabledSoftwareFallback { get; set; }
    public Capability Capabilities { get; set; }
    public bool AllowErrorInfo { get; set; }
    public int AsyncBufferCapacity { get; set; } = 1024;
    public IBufferAllocator BufferAllocator { get; set; }
    public CanExceptionPolicy? ExceptionPolicy { get; set; }
    public CanFeature Features { get; set; }
}
```

> 提示：最省事的做法是**直接参考 Virtual 适配器的 `Options.cs`**，把类名与字段改掉即可。CanKit 各适配器的选项类结构高度一致。

## 27.4 第三步：收发器

`ITransceiver` 是「帧 ↔ 你的设备报文」的翻译层。若你的设备是内存模拟的，实现可以非常简单：

```csharp
public sealed class MyCanTransceiver : ITransceiver
{
    public int Transmit(ICanBus<IBusRTOptionsConfigurator> bus, IEnumerable<CanFrame> frames)
    {
        var ch = (MyCanBus)bus;
        int sent = 0;
        foreach (var f in frames) sent += ch.SendToDevice(f);   // 交给 Bus 实现
        return sent;
    }

    public int Transmit(ICanBus<IBusRTOptionsConfigurator> bus, ReadOnlySpan<CanFrame> frames)
    {
        var ch = (MyCanBus)bus;
        int sent = 0;
        foreach (var f in frames) sent += ch.SendToDevice(f);
        return sent;
    }

    public int Transmit(ICanBus<IBusRTOptionsConfigurator> bus, in CanFrame frame)
        => ((MyCanBus)bus).SendToDevice(frame);

    public IEnumerable<CanReceiveData> Receive(ICanBus<IBusRTOptionsConfigurator> bus, int count = 1, int timeOut = 0)
    {
        var ch = (MyCanBus)bus;
        for (int i = 0; i < count; i++)
        {
            if (!ch.TryReadFromDevice(out var data)) yield break;
            yield return data;
        }
    }
}
```

若要对接原生 SDK，则在这里做 P/Invoke（可参考 PCAN 收发器的「四步法」，第 13 章）。

## 27.5 第四步：总线实现

`MyCanBus` 是重头戏，需实现后台接收、事件分发与异步管道。可以直接参照 `VirtualBus` 的结构：

```csharp
public sealed class MyCanBus : ICanBus<MyCanBusRtConfigurator>, IOwnership
{
    private readonly IBusOptions _options;
    private readonly ITransceiver _transceiver;
    private readonly AsyncFramePipe<CanReceiveData> _asyncRx;        // 异步接收管道
    private readonly CanExceptionPolicy _exceptionPolicy;
    private readonly CanBusExceptionDispatcher _exceptions;
    private IDisposable? _owner;
    private bool _disposed;

    internal MyCanBus(IBusOptions options, ITransceiver transceiver)
    {
        Options = new MyCanBusRtConfigurator();
        _options = options;
        _transceiver = transceiver;

        _asyncRx = new AsyncFramePipe<CanReceiveData>(
            Options.AsyncBufferCapacity > 0 ? Options.AsyncBufferCapacity : null,
            static data => data.CanFrame.Dispose());                 // 丢帧时归还内存

        _exceptionPolicy = options.ExceptionPolicy ?? CanExceptionPolicy.Default;
        _exceptions = new CanBusExceptionDispatcher("MyCan bus", _exceptionPolicy,
            raiseBackground: ex => { try { Volatile.Read(ref BackgroundExceptionOccurred)?.Invoke(this, ex); } catch { } },
            raiseFault:       ex => { try { Volatile.Read(ref FaultOccurred)?.Invoke(this, ex); } catch { } },
            stopBackground:   () => { },
            failAsyncReceivers: ex => { try { _asyncRx.ExceptionOccured(ex); } catch { } });
    }

    public MyCanBusRtConfigurator Options { get; }

    public void AttachOwner(IDisposable owner) => _owner = owner;

    // ... Reset / ClearBuffer / Transmit / Receive / Dispose（见下文）
}
```

### 27.5.1 事件 + 管道双路分发

接收路径的核心是把帧同时投递给「事件订阅者」与「异步管道」，并保护订阅者回调：

```csharp
internal void InternalDeliver(CanReceiveData data)
{
    try { Volatile.Read(ref FrameObserved)?.Invoke(this, new CanReceiveDataView(data)); }
    catch (Exception e)
    {
        _exceptions.Report(e, CanExceptionSource.SubscriberCallback,
            severity: _exceptionPolicy.SubscriberCallbackSeverity);
    }

    _asyncRx.Publish(data);      // 非阻塞入队
}
```

## 27.6 第五步：工厂

```csharp
public sealed class MyCanFactory : ICanFactory
{
    public ICanDevice CreateDevice(IDeviceOptions options)
        => new NullDevice<NullDeviceOptions>(options);      // 复用 CanKit 提供的空设备

    public ICanBus CreateBus(ICanDevice device, IBusOptions options, ITransceiver transceiver,
        ICanModelProvider provider)
        => new MyCanBus(options, transceiver);

    public ITransceiver CreateTransceivers(IDeviceRTOptionsConfigurator deviceOptions,
        IBusInitOptionsConfigurator busOptions)
        => busOptions.ProtocolMode switch
        {
            CanProtocolMode.Can20 => new MyCanTransceiver(),
            CanProtocolMode.CanFd  => new MyCanFdTransceiver(),
            _ => throw new CanFeatureNotSupportedException(CanFeature.CanFd, CanFeature.CanClassic)
        };

    public bool Support(DeviceType deviceType) => deviceType.Equals(MyCanDeviceType.MyCan);
}
```

## 27.7 第六步：Provider

```csharp
public sealed class MyCanProvider : ICanModelProvider
{
    public DeviceType DeviceType => MyCanDeviceType.MyCan;

    public CanFeature StaticFeatures => CanFeature.CanClassic | CanFeature.MaskFilter
                                      | CanFeature.ErrorFrame | CanFeature.Echo;

    public ICanFactory Factory => CanRegistry.Registry.Factory("MyCan");

    public (IDeviceOptions, IDeviceInitOptionsConfigurator) GetDeviceOptions()
    {
        var options = new NullDeviceOptions(this);
        var cfg = new NullDeviceInitOptionsConfigurator();
        cfg.Init(options);
        return (options, cfg);
    }

    public (IBusOptions, IBusInitOptionsConfigurator) GetChannelOptions()
    {
        var options = new MyCanBusOptions(this)
        {
            BitTiming = CanBusTiming.ClassicDefault(),
            ProtocolMode = CanProtocolMode.Can20,
            WorkMode = ChannelWorkMode.Normal,
            ChannelName = "mycan0"
        };
        var cfg = new MyCanBusInitConfigurator();
        cfg.Init(options);
        return (options, cfg);
    }
}
```

若想支持「打开前嗅探能力」，再实现 `ICanCapabilityProvider`（第 8 章）。

## 27.8 第七步：Endpoint

```csharp
internal static class MyCanEndpoint
{
    public static PreparedBusContext Prepare(CanEndpoint ep, Action<IBusInitOptionsConfigurator>? configure)
    {
        // 解析 mycan://<device>/<channel>
        string device = ep.Path;
        int channel = 0;
        var parts = device.Split('/', StringSplitOptions.RemoveEmptyEntries);
        if (parts.Length > 0) device = parts[0];
        if (parts.Length > 1) int.TryParse(parts[1], out channel);

        var provider = CanRegistry.Registry.Resolve(MyCanDeviceType.MyCan);
        var (devOpt, devCfg) = provider.GetDeviceOptions();
        var (chOpt, chCfg) = provider.GetChannelOptions();
        chCfg.UseChannelName(device).UseChannelIndex(channel);
        configure?.Invoke(chCfg);
        return new PreparedBusContext(provider, devOpt, devCfg, chOpt, chCfg);
    }

    public static ICanBus Open(CanEndpoint ep, Action<IBusInitOptionsConfigurator>? configure)
    {
        var (provider, devOpt, _, chOpt, chCfg) = Prepare(ep, configure);
        var device = provider.Factory.CreateDevice(devOpt);
        if (device == null) throw new CanFactoryException(CanKitErrorCode.DeviceCreationFailed, "null device");
        return CanBus.Open<MyCanBus, MyCanBusOptions, MyCanBusInitConfigurator>(
            device, (MyCanBusOptions)chOpt, (MyCanBusInitConfigurator)chCfg);
    }

    public static IEnumerable<BusEndpointInfo> Enumerate()
    {
        yield return new BusEndpointInfo
        {
            Scheme = "mycan",
            Endpoint = "mycan://default/0",
            Title = "MyCan ch0",
            DeviceType = MyCanDeviceType.MyCan
        };
    }
}
```

注意 `Open` 里**必须**走 `CanBus.Open<TBus,...>`，才能获得第 7 章的「设备生命周期绑定」与类型校验。

## 27.9 第八步：注册

```csharp
using CanKit.Abstractions.Attributes;
using CanKit.Abstractions.SPI.Registry.Core;
using CanKit.Abstractions.SPI.Registry.Core.Endpoints;
using CanKit.Core.Registry;

namespace MyCompany.CanKit.Adapter.MyCan.Registers;

[CanRegistryEntry(CanRegistryEntryKind.Adapter, "MyCan")]
internal sealed class MyCanRegister : ICanRegisterFactory, ICanRegisterProviders, IRawRegisterEndpoint
{
    public (string FactoryId, ICanFactory Factory) Factory
        => ("MyCan", new MyCanFactory());

    public IEnumerable<ICanModelProvider> Providers
        => [new MyCanProvider()];

    public RawEndpointRegistration Endpoint
        => new("mycan", MyCanEndpoint.Open, MyCanEndpoint.Prepare)
        {
            Alias = ["mycanx"],
            Enumerate = MyCanEndpoint.Enumerate
        };
}
```

再加一个可选的强类型入口：

```csharp
public static class MyCan
{
    public static ICanBus Open(string channel, Action<IBusInitOptionsConfigurator>? cfg = null)
        => CanBus.Open($"mycan://{channel}/0", cfg);
}
```

## 27.10 第九步：验证

完成以上代码后，注册表会自动发现 `MyCanRegister`（因为带 `[CanRegistryEntry]`）。验证：

```csharp
// 1) 枚举
foreach (var ep in BusEndpointEntry.Enumerate("mycan"))
    Console.WriteLine(ep.Endpoint);

// 2) 打开并收发
using var bus = CanBus.Open("mycan://default/0", cfg => cfg.Baud(500_000));
bus.Transmit(CanFrame.Classic(0x123, new byte[] { 1, 2, 3 }));
foreach (var rx in bus.Receive(1, 100))
    Console.WriteLine($"RX 0x{rx.CanFrame.ID:X}");
```

## 27.11 第十步（可选）：测试与 Fake

参考第 25 章，为适配器工程添加：

1. `Tests/TestDataProvider.cs` 实现 `ITestDataProvider`，提供端点对与过滤用例；
2. （若有原生库）提供 `Native/*.Fake.cs` 与 `#if FAKE` 切换；
3. 添加 `buildTransitive/*.props` 与 `ILLink.Descriptors.xml`，把原生库随包分发并保留反射类型。

这样新适配器就能无缝进入 CanKit 的测试矩阵与 CI。

## 27.12 检查清单

- [ ] `DeviceType` 常量已定义且 Id 唯一
- [ ] `IBusOptions` / `IBusInitOptionsConfigurator` 实现完整
- [ ] `ITransceiver` 处理 Classic 与 FD（如支持）
- [ ] `ICanBus` 实现事件 + `AsyncFramePipe` 双路分发
- [ ] `CanBusExceptionDispatcher` 已接入（后台异常/故障）
- [ ] `ICanFactory.CreateTransceivers` 按 `ProtocolMode` 分派
- [ ] `ICanModelProvider` 声明 `StaticFeatures` 与默认选项
- [ ] `Endpoint.Open` 走 `CanBus.Open<TBus,...>`
- [ ] 注册类带 `[CanRegistryEntry]` 且被程序集包含
- [ ] （可选）`ICanCapabilityProvider`、Fake 后端、测试数据

## 本章小结

- 接入自定义硬件需要实现「十件套」：DeviceType、Options、Transceiver、Bus、Factory、Provider、Endpoint、Register（+ 可选快捷入口）。
- 最省力的方式是**以 Virtual 适配器为范本**逐文件替换。
- `Endpoint.Open` 必须走 `CanBus.Open<TBus,...>` 以继承生命周期绑定。
- 注册类用 `[CanRegistryEntry]` 标注，注册表会自动发现。
- 完成后应补充 Fake 后端与测试数据，纳入测试矩阵。

## 延伸阅读

- [第 8 章 SPI 扩展接口](08-spi-interfaces.md)、[第 13 章 适配器共性模式](13-adapter-patterns.md)。
- [第 20 章 Virtual 虚拟适配器](20-virtual.md) —— 最佳范本。
- [第 25 章 测试与质量保障](25-testing-quality.md)。

---

[← 上一章：实战案例巡礼](26-practice-cases.md) | [返回目录](README.md) | [下一章：实战规划 →](28-hands-on-overview.md)


