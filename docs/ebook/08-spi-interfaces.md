# 第 8 章 SPI 扩展接口

> SPI（Service Provider Interface）是 CanKit 面向**适配器厂商**的扩展契约。理解了本章，你就具备了「把任意 CAN 硬件接入 CanKit」的知识。

## 8.1 SPI 全景

CanKit 的 SPI 分为四组，分别对应不同的扩展维度：

```
CanKit.Abstractions.SPI
├── Factories/
│   └── ICanFactory              # 创建 设备 / 通道 / 收发器
├── Providers/
│   ├── ICanModelProvider        # 描述一个设备族（DeviceType、能力、工厂、选项）
│   ├── ICanModelProviderGroup    # 多设备类型分组
│   └── ICanCapabilityProvider   # 打开前嗅探能力
├── Registry/
│   ├── ICanRegister             # 注册上下文（标记接口）
│   ├── ICanRegisterFactory       # + 工厂登记
│   ├── ICanRegisterProviders     # + Provider 登记
│   ├── IRawRegisterEndpoint      # + endpoint 登记
│   └── ICanRegistryEntry         # 「如何注册」的执行逻辑
└── Common/
    ├── IBufferAllocator          # 载荷内存分配策略
    └── IOwnership                # 生命周期绑定
```

一个适配器作者通常会实现：`ICanFactory`、`ICanModelProvider`（可选 `ICanCapabilityProvider`），再写一个 `ICanRegisterFactory + ICanRegisterProviders + IRawRegisterEndpoint` 三合一注册类。

## 8.2 ICanFactory：组件工厂

```csharp
public interface ICanFactory
{
    ICanDevice CreateDevice(IDeviceOptions options);

    ICanBus CreateBus(ICanDevice device, IBusOptions options,
        ITransceiver transceiver, ICanModelProvider provider);

    ITransceiver CreateTransceivers(IDeviceRTOptionsConfigurator deviceOptions,
        IBusInitOptionsConfigurator busOptions);

    bool Support(DeviceType deviceType);
}
```

以 PCAN 的实现为例，它非常直白：

```csharp
public sealed class PcanFactory : ICanFactory
{
    public ICanDevice CreateDevice(IDeviceOptions options)
        => new NullDevice<NullDeviceOptions>(options);   // PCAN 不需要单独开设备

    public ICanBus CreateBus(ICanDevice device, IBusOptions options, ITransceiver transceiver,
        ICanModelProvider provider)
        => new PcanBus(options, transceiver);

    public ITransceiver CreateTransceivers(IDeviceRTOptionsConfigurator deviceOptions, IBusInitOptionsConfigurator busOptions)
        => busOptions.ProtocolMode switch
        {
            CanProtocolMode.Can20 => new PcanClassicTransceiver(),
            CanProtocolMode.CanFd  => new PcanFdTransceiver(),
            _ => throw new CanFeatureNotSupportedException(CanFeature.CanFd, CanFeature.CanClassic)
        };

    public bool Support(DeviceType deviceType) => deviceType.Equals(PcanDeviceType.PCANBasic);
}
```

关键观察：

- **`CreateTransceivers` 按 `ProtocolMode` 选收发器**：经典模式用 `PcanClassicTransceiver`，FD 模式用 `PcanFdTransceiver`。这是「帧类型 → 实现」的分派点。
- **大部分适配器用 `NullDevice<T>`**：因为真正做到设备打开是在 `PcanBus` 构造 / 配置时，而不是 `CreateDevice` 阶段。

## 8.3 ICanModelProvider：设备族描述

```csharp
public interface ICanModelProvider
{
    DeviceType DeviceType { get; }
    CanFeature StaticFeatures { get; }               // 最大能力集合
    ICanFactory Factory { get; }
    (IDeviceOptions, IDeviceInitOptionsConfigurator) GetDeviceOptions();
    (IBusOptions, IBusInitOptionsConfigurator) GetChannelOptions();
}
```

`StaticFeatures` 的注释尤其值得品味：

> *一般是最大功能集合，在运行时进行限制防止 Configurator 阶段抛出异常。*

意思是：Provider 声明「理论上支持」的全集，运行时再根据实际硬件裁剪。这样在**配置阶段**不会因为「硬件恰好不支持某功能」而抛异常——把不确定性推迟到运行时。

PCAN 的 `PcanProvider`：

```csharp
public sealed class PcanProvider : ICanModelProvider, ICanCapabilityProvider
{
    public DeviceType DeviceType => PcanDeviceType.PCANBasic;

    public CanFeature StaticFeatures => CanFeature.CanClassic | CanFeature.CanFd |
                                        CanFeature.RangeFilter | CanFeature.ErrorFrame |
                                        CanFeature.ListenOnly | CanFeature.Echo;

    public ICanFactory Factory => CanRegistry.Registry.Factory("PCAN");

    public (IDeviceOptions, IDeviceInitOptionsConfigurator) GetDeviceOptions()
    {
        var options = new NullDeviceOptions(this);
        var cfg = new NullDeviceInitOptionsConfigurator();
        cfg.Init(options);
        return (options, cfg);
    }

    public (IBusOptions, IBusInitOptionsConfigurator) GetChannelOptions()
    {
        var options = new PcanBusOptions(this)
        {
            BitTiming = CanBusTiming.ClassicDefault(),
            ProtocolMode = CanProtocolMode.Can20,
            WorkMode = ChannelWorkMode.Normal,
            ChannelName = "PCAN_USBBUS1"
        };
        var cfg = new PcanBusInitConfigurator();
        cfg.Init(options);
        return (options, cfg);
    }
}
```

注意 `Factory` 属性从**注册表**取工厂（`CanRegistry.Registry.Factory("PCAN")`），而不是直接 `new PcanFactory()`——这让工厂也走注册表，保持单一来源。

### 8.3.1 多设备类型的 ProviderGroup

某些厂商（如 ZLG）一族下有多种设备类型。为此有 `ICanModelProviderGroup`：

```csharp
public interface ICanModelProviderGroup
{
    IEnumerable<DeviceType> SupportedDeviceTypes { get; }
    ICanModelProvider Create(DeviceType deviceType);
}
```

`GetChannelOptions()` 返回 `(IBusOptions, IBusInitOptionsConfigurator)` 二元组，这正是第 7 章 `PreparedBusContext` 的来源。

## 8.4 ICanCapabilityProvider：打开前嗅探

```csharp
public interface ICanCapabilityProvider
{
    Capability QueryCapabilities(IBusOptions busOptions);
}
```

它让「不打开通道也能知道设备能力」成为可能。`CanBus.QueryCapabilities` 会优先使用它；若适配器未实现，则退回 `StaticFeatures`：

```csharp
if (prepared.Provider is ICanCapabilityProvider sniffer)
    return sniffer.QueryCapabilities(prepared.BusOptions);
return new Capability(prepared.Provider.StaticFeatures);
```

典型实现需要读取厂商 SDK 的通道属性（如 PCAN 的 `ChannelFeatures`），再据此裁剪静态能力位。

## 8.5 ICanRegister 家族

`ICanRegister` 本身是个**空标记接口**：

```csharp
public interface ICanRegister;   // 由适配器提供的注册上下文
```

它的价值是由「能力接口」组合出来的：

```csharp
public interface ICanRegisterFactory : ICanRegister
{
    (string FactoryId, ICanFactory Factory) Factory { get; }
}

public interface ICanRegisterProviders : ICanRegister
{
    IEnumerable<ICanModelProvider> Providers { get; }
}

public interface IRawRegisterEndpoint : ICanRegister
{
    RawEndpointRegistration Endpoint { get; }
}
```

这是一种「**接口组合（mixin）**」设计：适配器的注册类按需实现这几个接口，Core 的 Entry 再按接口分派（第 6 章）。**只要实现哪些接口，就登记哪些资源**。

## 8.6 ICanRegistryEntry：注册算法的扩展点

```csharp
public interface ICanRegistryEntry
{
    void Register(string name, ICanRegister register);
}
```

它代表「一段注册逻辑」。CanKit 内置三个（工厂 / Provider / Endpoint），而**第三方也可以引入自己的 Entry**——例如某个协议插件需要在注册时额外登记路由表。这让注册管道本身也可扩展。

## 8.7 IBufferAllocator 与 IOwnership

### 8.7.1 载荷内存分配策略

```csharp
public interface IBufferAllocator
{
    IMemoryOwner<byte> Rent(int length, bool zeroFill = false);
    bool FrameNeedDispose { get; }
}
```

`FrameNeedDispose` 是关键情报：它告诉调用者「用这个分配器创建的帧，是否需要 Dispose 才能归还内存」。CanKit 提供两种实现：

- `DefaultBufferAllocator`：普通数组包装，`FrameNeedDispose = false`（Dispose 无副作用）；
- `ArrayPoolBufferAllocator`：从 `ArrayPool<byte>` 租借，`FrameNeedDispose = true`（必须归还）。

### 8.7.2 生命周期绑定

```csharp
public interface IOwnership
{
    void AttachOwner(IDisposable owner);   // 附加随总线释放的所有者
}
```

总线实现它，就能让 `CanBus.Open` 自动接管设备生命周期（第 7 章 7.7）。

## 8.8 一个适配器到底要实现什么

把本章串起来，接入新硬件所需的最小实现清单如下：

| 组件 | 必须实现 | 作用 |
| --- | --- | --- |
| 设备类型 | 继承 `DeviceType` | 定义 `DeviceType` 常量 |
| 配置器/选项 | `IBusInitOptionsConfigurator` + `IBusOptions` | 解析并承载参数 |
| 工厂 | `ICanFactory` | 创建设备/总线/收发器 |
| Provider | `ICanModelProvider` | 描述设备族、给出默认选项 |
| 能力嗅探（可选） | `ICanCapabilityProvider` | 打开前裁剪能力 |
| 收发器 | `ITransceiver` | 帧 ↔ 厂商报文编解码 |
| 总线 | `ICanBus`（通常 `ICanBus<T>`） | 后台循环、事件、管道、过滤 |
| 注册类 | `ICanRegisterFactory + ICanRegisterProviders + IRawRegisterEndpoint` | 向注册表登记 |
| Endpoint | 静态 `Open` / `Prepare` / `Enumerate` | 解析 endpoint 并打开 |
| 原生绑定 | P/Invoke + Fake 后端 | 与 SDK 交互 / 无硬件测试 |

第 27 章会以 Virtual 适配器为范本，给出完整的「从零实现一个适配器」的 walkthrough。

## 本章小结

- SPI 分四组：Factory、Provider、Registry、Common，分别对应创建、描述、登记、底层资源。
- `ICanFactory.CreateTransceivers` 是「协议模式 → 收发器」的分派点。
- `ICanModelProvider.StaticFeatures` 声明「最大能力集」，运行时再裁剪。
- `ICanCapabilityProvider` 支撑了「不打开即嗅探」。
- `ICanRegister` 是标记接口，靠 `ICanRegisterFactory`/`ICanRegisterProviders`/`IRawRegisterEndpoint` 组合能力。
- `IBufferAllocator` 管内存、`IOwnership` 管生命周期。
- 接入新硬件的实现清单是固定的「十件套」。

## 延伸阅读

- [第 6 章 注册表与自动发现](06-registry.md)
- [第 13 章 适配器共性模式](13-adapter-patterns.md)
- [第 27 章 编写自定义适配器](27-custom-adapter.md)

---

[← 上一章：门面与端点系统](07-endpoints-facade.md) | [返回目录](README.md) | [下一章：收发流水线与背压 →](09-async-pipeline.md)

