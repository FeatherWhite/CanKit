# 第 7 章 门面与端点系统

> 使用者接触 CanKit 的第一行代码往往是 `CanBus.Open("socketcan://can0", cfg => cfg.Baud(500_000))`。本章拆解这行代码背后的全部机关。

## 7.1 门面 CanBus

`CanBus` 是一个静态门面类，提供四类入口：

```csharp
public static class CanBus
{
    // ① 按 endpoint 打开
    public static ICanBus Open(string endpoint, Action<IBusInitOptionsConfigurator>? configure = null);

    // ② 按 endpoint 嗅探能力（不打开）
    public static Capability QueryCapabilities(string endpoint, Action<IBusInitOptionsConfigurator>? configure = null);

    // ③ 按 DeviceType 打开（强类型路径）
    public static ICanBus Open(DeviceType deviceType, Action<IBusInitOptionsConfigurator>? configure = null);
    public static Capability QueryCapabilities(DeviceType deviceType, ...);

    // ④ 泛型强类型打开
    public static TBus Open<TBus, TBusOptions, TInitCfg>(DeviceType deviceType, Action<TInitCfg>? configure = null)
        where TBus : class, ICanBus
        where TBusOptions : class, IBusOptions
        where TInitCfg : IBusInitOptionsConfigurator;

    // ⑤ 发送队列装饰器
    public static QueuedCanBus WithQueuedTx(this ICanBus inner, QueuedCanBusOptions? options = null);
}
```

其中 endpoint 版本是最常用的：

```csharp
public static ICanBus Open(string endpoint, Action<IBusInitOptionsConfigurator>? configure = null)
{
    if (BusEndpointEntry.TryOpen(endpoint, configure, out var bus) && bus != null)
        return bus;
    throw new CanFactoryException(CanKitErrorCode.DeviceCreationFailed,
        $"No endpoint handler registered for '{endpoint}'.");
}
```

它把工作委派给 `BusEndpointEntry`（`CanKit.Core.Endpoints`），后者再转发给注册表。

## 7.2 Endpoint 语法

CanKit 的 endpoint 采用类似 URI 的语法：

```
scheme://path?key=value&key2=value2#fragment
```

各适配器的约定示例：

| 适配器 | Endpoint 示例 |
| --- | --- |
| PCAN | `pcan://PCAN_USBBUS1`、`pcan://?ch=PCAN_PCIBUS1` |
| Kvaser | `kvaser://0`、`kvaser://?ch=0` |
| SocketCAN | `socketcan://can0`、`socketcan://can0#netlink`、`?rcvbuf=<bytes>` |
| ZLG | `zlg://USBCANFD-200U?index=0#ch1` |
| Vector | `vector://YourAppName/0` |
| ControlCAN | `controlcan://USBCAN2?index=0#ch0` |
| Virtual | `virtual://alpha/0` |

四段各有分工：

- **scheme**：选择适配器（`pcan` / `kvaser` / ...），可带别名（`pcanbasic`、`peak`）。
- **path**：设备名或会话名 + 通道（如 `USBCANFD-200U`、`alpha/0`）。
- **query**：键值对参数（如 `index=0`、`ch=0`、`rcvbuf=...`）。
- **fragment**：适配器特有模式（如 SocketCAN 的 `#netlink`）。

## 7.3 CanEndpoint：解析器

`CanEndpoint` 用 `System.Uri` 完成解析，并做了几处贴合 CAN 场景的调整：

```csharp
public static CanEndpoint Parse(string endpoint)
{
    if (string.IsNullOrWhiteSpace(endpoint)) throw new ArgumentNullException(nameof(endpoint));

    var uri = new Uri(endpoint, UriKind.Absolute);
    var schemePart = uri.Scheme;

    // 关键：把 Host 与 Path 合并回 "路径"，因为 CAN 的 "can0"、"0" 会被 Uri 当成 Host
    var trim = uri.AbsolutePath.Trim('/');
    var pathPart = uri.Host + (string.IsNullOrEmpty(trim) ? "" : "/" + trim);

    var frag = string.IsNullOrWhiteSpace(uri.Fragment) ? null : uri.Fragment.TrimStart('#');

    var query = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
    var q = uri.Query.TrimStart('?');
    if (!string.IsNullOrWhiteSpace(q))
    {
        foreach (var pair in q.Split(new[] { '&' }, StringSplitOptions.RemoveEmptyEntries))
        {
            var kv = pair.Split(new[] { '=' }, 2);
            var k = Uri.UnescapeDataString(kv[0]);
            var v = kv.Length > 1 ? Uri.UnescapeDataString(kv[1]) : string.Empty;
            query[k] = v;
        }
    }

    return new CanEndpoint(schemePart, pathPart, query, frag, endpoint);
}
```

需要注意的细节：

- **`Host` 被并入 `Path`**：因为 `socketcan://can0` 里 `can0` 会被 `Uri` 解析为 Host，而 CAN 语义上它是「通道名」，属于 path。
- **query 键不区分大小写**（`OrdinalIgnoreCase`）。
- **`Original` 保留原始字符串**，便于日志与错误信息。
- 提供 `TryGet(key, out value)` 便捷读取。

## 7.4 打开流程

调用 `CanBus.Open(endpoint, ...)` 后的完整链路：

```
CanBus.Open(endpoint, configure)
  └─ BusEndpointEntry.TryOpen(...)
       └─ CanRegistry.Registry.TryOpenEndPoint(...)
            ├─ CanEndpoint.Parse(endpoint)
            ├─ 在 _handlers 中查 ep.Scheme（持锁查，锁外调用）
            │    └─ 未命中 → 返回 false → CanBus 抛 CanFactoryException
            └─ 命中 → 调用 h(ep, configure)
                 └─ 适配器提供的 Open 函数（如 PcanEndpoint.Open）
```

注册表实现的要点是**「锁内查表、锁外调用」**：

```csharp
public bool TryOpenEndPoint(string endpoint, Action<IBusInitOptionsConfigurator>? configure, out ICanBus? bus)
{
    var ep = CanEndpoint.Parse(endpoint);
    Func<CanEndpoint, Action<IBusInitOptionsConfigurator>?, ICanBus>? h;
    lock (_sync)
    {
        if (!_handlers.TryGetValue(ep.Scheme, out h)) { bus = null; return false; }
    }
    // 锁外执行：打开总线可能很慢，不能阻塞其他读操作
    bus = h(ep, configure);
    return true;
}
```

这避免了「打开设备（可能耗时数百毫秒）」时长时间持锁。

## 7.5 Prepare：只构造配置，不打开设备

`socketcan://can0` 的能力嗅探（`QueryCapabilities`）不需要真的打开硬件。为此 CanKit 把「打开」拆成两个阶段：

- **Prepare**：解析 endpoint、构造 Provider 与设备/通道配置，**不开设备**；
- **Open**：在 Prepare 的基础上真正创建并打开通道。

`PreparedBusContext` 承载 Prepare 的产物：

```csharp
public sealed class PreparedBusContext
{
    public ICanModelProvider Provider { get; }
    public IDeviceOptions DeviceOptions { get; }
    public IDeviceInitOptionsConfigurator DeviceConfigurator { get; }
    public IBusOptions BusOptions { get; }
    public IBusInitOptionsConfigurator BusConfigurator { get; }

    public void Deconstruct(out ICanModelProvider provider, out IDeviceOptions deviceOptions,
        out IDeviceInitOptionsConfigurator deviceConfigurator,
        out IBusOptions busOptions, out IBusInitOptionsConfigurator busConfigurator) { ... }
}
```

`CanBus.QueryCapabilities` 的逻辑因此变得清晰：

```csharp
public static Capability QueryCapabilities(string endpoint, Action<IBusInitOptionsConfigurator>? configure = null)
{
    if (!BusEndpointEntry.TryPrepare(endpoint, configure, out var prepared) || prepared == null)
        throw new CanFactoryException(CanKitErrorCode.DeviceCreationFailed,
            $"No endpoint handler registered for '{endpoint}'.");

    // 优先使用 Provider 级嗅探器；否则退回静态能力
    if (prepared.Provider is ICanCapabilityProvider sniffer)
        return sniffer.QueryCapabilities(prepared.BusOptions);

    return new Capability(prepared.Provider.StaticFeatures);
}
```

以 PCAN 为例，`PcanProvider`（实现 `ICanCapabilityProvider`）会真的去问驱动「这个通道支持 FD 吗」，然后据此裁剪能力位：

```csharp
internal static Capability QueryCapabilities(PcanChannel handle, CanFeature originFeatures)
{
    if (Api.GetValue(handle, PcanParameter.ChannelFeatures, out uint feature) == PcanStatus.OK)
    {
        var feats = (PcanDeviceFeatures)feature;
        CanFeature dyn = originFeatures;
        if ((feats & PcanDeviceFeatures.FlexibleDataRate) == 0)
            dyn &= ~CanFeature.CanFd;      // 硬件不支持 FD → 去掉该能力
        originFeatures = dyn;
    }
    return new(originFeatures);
}
```

> 注意：`Prepare` 阶段仍可能触发**原生库加载**（因为要问驱动）。因此 `QueryCapabilities` 在驱动未安装时可能失败——这也是 CHANGELOG 中「原生库缺失异常包装」这项改动的背景（第 23 章）。

## 7.6 Open(DeviceType)：不写字符串的强类型路径

除 endpoint 外，CanKit 也支持按 `DeviceType` 打开：

```csharp
var bus = CanBus.Open(DeviceType.FromId("PCANBasic"), cfg => cfg.Baud(500_000));
```

其内部走的是完全不同的路径——**不经过注册表的 `_handlers`，而是直接解析 Provider → Factory → Device → Bus**：

```csharp
public static TBus Open<TBus, TBusOptions, TInitCfg>(DeviceType deviceType, Action<TInitCfg>? configure = null)
    where TBus : class, ICanBus
    where TBusOptions : class, IBusOptions
    where TInitCfg : IBusInitOptionsConfigurator
{
    var provider = CanRegistry.Registry.Resolve(deviceType);

    var (deviceOptions, _) = provider.GetDeviceOptions();
    var (chOptions, chInitCfg) = provider.GetChannelOptions();

    // 类型安全检查（编译期无法保证，运行期兜底）
    if (chOptions is not TBusOptions typedChOptions)
        throw new CanOptionTypeMismatchException(CanKitErrorCode.ChannelOptionTypeMismatch, ...);

    configure?.Invoke(typedInitCfg);

    var device = provider.Factory.CreateDevice(deviceOptions);
    return Open<TBus, TBusOptions, TInitCfg>(device, typedChOptions, typedInitCfg);
}
```

三个泛型参数分别对应总线类型、选项类型、初始化配置器类型。这条路径允许你直接拿到 `VirtualBus`、`PcanBus` 这样的具体类型。

## 7.7 生命周期绑定：IOwnership

无论走哪条路径，最终都会到核心的 `Open<TBus,...>(device, options, cfg)`。它做了一件关键的事——**把设备的所有权绑到总线上**：

```csharp
public static TBus Open<TBus, TBusOptions, TInitCfg>(ICanDevice device, TBusOptions options, TInitCfg cfg)
{
    var provider = CanRegistry.Registry.Resolve(device.Options.DeviceType);
    var transceiver = provider.Factory.CreateTransceivers(device.Options, cfg);
    var channel = provider.Factory.CreateBus(device, options, transceiver, provider);

    if (channel is not TBus typedBus) throw new CanBusCreationException(...);

    // 挂载生命周期：释放总线时自动释放设备
    if (typedBus is IOwnership own)
        own.AttachOwner(new DeviceOwner(device));

    return typedBus;
}

private sealed class DeviceOwner(ICanDevice device) : IDisposable
{
    private ICanDevice? _device = device;
    public void Dispose() { try { _device?.Dispose(); } finally { _device = null; } }
}
```

于是使用者只需 `using var bus = ...`，设备和通道会被一并释放，无需手动管理两层生命周期（第 4 章的 `IOwnership` 在此落地）。

## 7.8 枚举端点

`BusEndpointEntry.Enumerate(...)` 汇总各适配器的发现结果：

```csharp
public static IEnumerable<BusEndpointInfo> Enumerate(params string[]? vendorsOrSchemes)
{
    if (vendorsOrSchemes == null || vendorsOrSchemes.Length == 0)
        return CanRegistry.Registry.EnumerateEndPoints(null);
    return CanRegistry.Registry.EnumerateEndPoints(vendorsOrSchemes);
}
```

`EnumerateEndPoints` 的实现有一处**必须小心的并发细节**：迭代器（`yield`）不能写在 `lock` 里，且不能在遍历字典时被并发注册修改。因此它先在锁内**快照**：

```csharp
public IEnumerable<BusEndpointInfo> EnumerateEndPoints(IEnumerable<string>? vendorsOrSchemes)
{
    KeyValuePair<string, Func<IEnumerable<BusEndpointInfo>>>[] enumerators;
    Dictionary<string, string> alias;
    lock (_sync)
    {
        enumerators = _enumerators.ToArray();                 // 快照，避免遍历中被改
        alias = new Dictionary<string, string>(_enumeratorAlias, StringComparer.OrdinalIgnoreCase);
    }
    // 锁外迭代
    foreach (var e in enumerators) { ... }
}
```

使用示例：

```csharp
using CanKit.Core.Endpoints;

foreach (var ep in BusEndpointEntry.Enumerate("pcan", "kvaser", "socketcan", "zlg", "virtual"))
{
    Console.WriteLine($"{ep.Title ?? ep.Endpoint} -> {ep.Endpoint}");
}
```

每家适配器的枚举实现通常调用厂商 SDK 的「找设备」接口（第 14–20 章）。Virtual 适配器则硬编码返回 `alpha/0..2`、`beta/0..2` 六个端点（第 20 章）。

## 7.9 QueuedTx：发送队列装饰器

`WithQueuedTx()` 用装饰器模式给任意总线套一层「发送队列」：

```csharp
public static QueuedCanBus WithQueuedTx(this ICanBus inner, QueuedCanBusOptions? options = null)
{
    options ??= new QueuedCanBusOptions();
    return new QueuedCanBus(inner, options);
}
```

它把并发 / 高频的 `Transmit` 调用排队串行化，适合「多线程都往同一条总线写」的场景（`QueuedTxCanBus.cs`，详见第 9 章的并发话题）。

## 本章小结

- `CanBus` 是静态门面，核心入口是 `Open(endpoint, configure)` 与 `QueryCapabilities`。
- Endpoint 采用 `scheme://path?query#fragment` 语法，`CanEndpoint` 用 `Uri` 解析并把 Host 并入 Path。
- 打开流程「锁内查表、锁外调用」，避免持锁执行耗时操作。
- `Prepare` 阶段只构造配置不开设备，支撑了 `QueryCapabilities`。
- `Open<TBus,...>` 通过 `IOwnership` 把设备生命周期绑定到总线，实现 `using` 一处释放。
- `WithQueuedTx` 用装饰器为高频写入场景提供串行化发送队列。

## 延伸阅读

- [第 6 章 注册表与自动发现](06-registry.md)
- [第 8 章 SPI 扩展接口](08-spi-interfaces.md)
- [附录 A Endpoint 参考手册](a-endpoint-reference.md)

---

[← 上一章：注册表与自动发现](06-registry.md) | [返回目录](README.md) | [下一章：SPI 扩展接口 →](08-spi-interfaces.md)


