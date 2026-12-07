# 第 32 章 里程碑 4：门面与端点系统

> **目标**：用一行 `MiniBus.Open("mini://hub0/ch0", cfg => cfg.BitRate(500_000))` 打开通道。
> **验收**：Endpoint 解析正确；未知 scheme 给出清晰异常。

## 32.1 设计思路

本章对应 CanKit 第 7 章。三件事：

1. **Endpoint 解析器**：把 `scheme://path?query#fragment` 解析为结构化对象；
2. **门面 `MiniBus`**：对外唯一入口；
3. **打开流程**：解析 → 查注册表 → 调适配器 `Open`。

## 32.2 MiniEndpoint：解析器

```csharp
namespace MiniCan.Core;

public readonly struct MiniEndpoint
{
    private MiniEndpoint(string scheme, string path,
        IReadOnlyDictionary<string, string> query, string? fragment, string original)
    {
        Scheme = scheme; Path = path; Query = query; Fragment = fragment; Original = original;
    }

    public string Scheme { get; }
    public string Path { get; }
    public IReadOnlyDictionary<string, string> Query { get; }
    public string? Fragment { get; }
    public string Original { get; }

    public static MiniEndpoint Parse(string endpoint)
    {
        if (string.IsNullOrWhiteSpace(endpoint))
            throw new ArgumentNullException(nameof(endpoint));

        var uri = new Uri(endpoint, UriKind.Absolute);

        // 关键：把 Host 并入 Path —— "mini://hub0/ch0" 里 hub0 会被 Uri 当成 Host
        var trim = uri.AbsolutePath.Trim('/');
        var path = uri.Host + (string.IsNullOrEmpty(trim) ? "" : "/" + trim);

        var query = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var q = uri.Query.TrimStart('?');
        if (!string.IsNullOrWhiteSpace(q))
        {
            foreach (var pair in q.Split('&', StringSplitOptions.RemoveEmptyEntries))
            {
                var kv = pair.Split('=', 2);
                var key = Uri.UnescapeDataString(kv[0]);
                var val = kv.Length > 1 ? Uri.UnescapeDataString(kv[1]) : string.Empty;
                query[key] = val;
            }
        }

        var fragment = string.IsNullOrWhiteSpace(uri.Fragment) ? null : uri.Fragment.TrimStart('#');
        return new MiniEndpoint(uri.Scheme, path, query, fragment, endpoint);
    }

    public bool TryGet(string key, out string? value) => Query.TryGetValue(key, out value);

    public override string ToString() => Original;
}
```

这是 CanKit `CanEndpoint.Parse` 的忠实缩影，包括那个最容易忽略的点：**`Uri` 会把 `hub0` 解析为 Host，必须并回 Path**（第 7 章）。

## 32.3 门面：MiniBus

```csharp
namespace MiniCan.Core;

/// <summary>打开通道、查询能力的静态门面。</summary>
public static class MiniBus
{
    /// <summary>按 endpoint 打开通道。</summary>
    public static IMiniBus Open(string endpoint, Action<IMiniBusInitConfigurator>? configure = null)
    {
        var ep = MiniEndpoint.Parse(endpoint);

        if (!MiniRegistry.Instance.TryGetAdapter(ep.Scheme, out var adapter))
            throw new MiniFactoryException(MiniErrorCode.DeviceCreationFailed,
                $"No adapter registered for scheme '{ep.Scheme}'. " +
                $"Known: {string.Join(", ", MiniRegistry.Instance.Schemes)}");

        return adapter.Open(ep, configure);
    }

    /// <summary>不打开通道，仅查询能力。</summary>
    public static MiniFeature QueryFeatures(string endpoint, Action<IMiniBusInitConfigurator>? configure = null)
    {
        var ep = MiniEndpoint.Parse(endpoint);

        if (!MiniRegistry.Instance.TryGetAdapter(ep.Scheme, out var adapter))
            throw new MiniFactoryException(MiniErrorCode.DeviceCreationFailed,
                $"No adapter registered for scheme '{ep.Scheme}'.");

        var ctx = adapter.Prepare(ep, configure);
        return ctx.Provider.StaticFeatures;
    }
}
```

注意错误信息里列出了**已知的 scheme 列表**——这是 CanKit 同款的「可诊断错误」（第 12 章）。

## 32.4 打开流程

```
MiniBus.Open("mini://hub0/ch0?baud=500000", cfg => cfg.BitRate(500000))
  │
  ├─ MiniEndpoint.Parse(...)                  → Scheme=mini, Path=hub0/ch0, Query={baud:500000}
  ├─ MiniRegistry.TryGetAdapter("mini")       → MemoryAdapter
  └─ adapter.Open(ep, configure)
       ├─ Prepare(ep, configure)              → 填选项、执行 configure lambda
       ├─ new MemoryTransceiver(...)          → 创建设备/收发器（M5）
       └─ new MemoryBus(options, transceiver) → 创建总线（M5）
```

「解析 → 查表 → 委派」这条链路与 CanKit 完全一致（第 7 章）。

## 32.5 让适配器从 endpoint 取参数

适配器在 `Prepare` 里从 **path 与 query** 取参数。约定如下：

```
mini://hub0/ch0      → Path = "hub0/ch0"   （hub 名 / 通道号）
mini://hub0?ch=1     → Query["ch"] = "1"
mini://hub0#echo     → Fragment = "echo"
```

一个典型的解析实现（M5 会用到）：

```csharp
internal static (string hub, int channel) ParseTarget(MiniEndpoint ep)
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
```

## 32.6 验收测试

```csharp
[Fact]
public void Parse_Host_Becomes_Path()
{
    var ep = MiniEndpoint.Parse("mini://hub0/ch0");
    Assert.Equal("mini", ep.Scheme);
    Assert.Equal("hub0/ch0", ep.Path);       // 注意：hub0 来自 Host
}

[Fact]
public void Parse_Query_Is_Case_Insensitive()
{
    var ep = MiniEndpoint.Parse("mini://hub0?CH=1");
    Assert.True(ep.TryGet("ch", out var v));
    Assert.Equal("1", v);
}

[Fact]
public void Parse_Fragment()
{
    var ep = MiniEndpoint.Parse("mini://hub0/ch1#echo");
    Assert.Equal("echo", ep.Fragment);
}

[Fact]
public void Open_Unknown_Scheme_Throws()
{
    var ex = Assert.Throws<MiniFactoryException>(() => MiniBus.Open("nope://x"));
    Assert.Equal(MiniErrorCode.DeviceCreationFailed, ex.ErrorCode);
}
```

## 32.7 验收清单

- [ ] `MiniEndpoint.Parse` 把 Host 并入 Path
- [ ] query 键大小写不敏感，支持 `?ch=1`
- [ ] fragment 可解析（`#echo`）
- [ ] `MiniBus.Open` 对未知 scheme 抛带错误码的异常，且列出已知 scheme
- [ ] `MiniBus.QueryFeatures` 能在不打开通道时返回能力
- [ ] 全部测试通过

> **注意**：此时 `Open` 仍会因 `MemoryAdapter.Open` 抛 `NotImplementedException` 而失败——这是预期的，M5 将补上。

## 32.8 与 CanKit 的差异

| 项 | CanKit | MiniCan | 备注 |
| --- | --- | --- | --- |
| 打开函数存放 | 注册表存委托 `_handlers` | 适配器实例上的方法 | 效果等价 |
| 设备生命周期 | `IOwnership` 自动绑定 | 手动（M5 由总线持有） | 见第 7 章 |
| 枚举端点 | `BusEndpointEntry.Enumerate` | 本章未做，可在 M8 加 | 见第 7 章 |

## 本章小结

- 门面只做「解析 → 查表 → 委派」，逻辑极薄，便于测试与替换。
- Endpoint 解析的关键是 `Uri.Host` 与 `Path` 的合并。
- 适配器从 path/query/fragment 三处取参数，形成稳定的约定。
- 错误信息包含已知 scheme 列表，显著降低排障成本。

## 延伸阅读

- [第 7 章 门面与端点系统](07-endpoints-facade.md)、[附录 A Endpoint 参考手册](a-endpoint-reference.md)。

---

[← 上一章：里程碑 3 注册表](31-hands-on-registry.md) | [返回目录](README.md) | [下一章：里程碑 5 实现第一个适配器 →](33-hands-on-adapter.md)

