# 第 31 章 里程碑 3：注册表与自动发现

> **目标**：让「有哪些适配器」这件事从编译期解耦到运行期——新增适配器无需改动内核。
> **验收**：适配器注册后可按 scheme 查表打开；无适配器时给出清晰错误。

## 31.1 设计思路

本章对应 CanKit 第 6、8 章。三件事：

1. **一个标记特性** `[MiniRegistryEntry]`，标注适配器的注册类；
2. **一组接口**，让适配器声明「我提供什么」（工厂、端点、能力）；
3. **一个注册表**，反射扫描 + 建表 + 查表。

## 31.2 标记特性

```csharp
namespace MiniCan.Core;

[AttributeUsage(AttributeTargets.Class, Inherited = false)]
public sealed class MiniRegistryEntryAttribute : Attribute
{
    public MiniRegistryEntryAttribute(string scheme) => Scheme = scheme;

    /// <summary>该适配器负责的 endpoint 前缀，如 "mini"。</summary>
    public string Scheme { get; }

    public int Order { get; init; } = 0;
    public bool Enabled { get; init; } = true;
}
```

## 31.3 适配器注册契约

CanKit 用「接口组合」让适配器按需实现能力（第 8 章）。MiniCan 简化成一个接口：

```csharp
namespace MiniCan.Core;

/// <summary>打开/准备一个通道的委托。</summary>
public delegate IMiniBus OpenHandler(MiniEndpoint ep,
    Action<IMiniBusInitConfigurator>? configure);

/// <summary>预打开上下文：仅构造选项，不开设备。</summary>
public sealed class PreparedContext
{
    public required IMiniModelProvider Provider { get; init; }
    public required IMiniBusOptions BusOptions { get; init; }
    public required MiniBusInitConfigurator BusConfigurator { get; init; }
    public required IList<MiniBusOptions> AllOptions { get; init; }
}

/// <summary>适配器向其注册表声明的全部信息。</summary>
public interface IMiniAdapter
{
    /// <summary>endpoint 前缀（如 "mini"）。</summary>
    string Scheme { get; }

    /// <summary>可选别名（如 "memory"）。</summary>
    IReadOnlyList<string> Alias { get; }

    /// <summary>该适配器提供的模型提供者（一般 1 个）。</summary>
    IReadOnlyList<IMiniModelProvider> Providers { get; }

    /// <summary>打开通道。</summary>
    IMiniBus Open(MiniEndpoint ep, Action<IMiniBusInitConfigurator>? configure);

    /// <summary>仅准备配置（供能力探测）。</summary>
    PreparedContext Prepare(MiniEndpoint ep, Action<IMiniBusInitConfigurator>? configure);
}
```

## 31.4 模型提供者

```csharp
namespace MiniCan.Core;

public interface IMiniModelProvider
{
    /// <summary>设备类型标识（用于日志/诊断）。</summary>
    string DeviceType { get; }

    /// <summary>静态能力（最大集合）。</summary>
    MiniFeature StaticFeatures { get; }

    /// <summary>给出默认通道选项 + 已初始化的配置器。</summary>
    (MiniBusOptions Options, MiniBusInitConfigurator Configurator) CreateChannelOptions();
}
```

> CanKit 的 `ICanModelProvider` 还负责返回 **Factory**（创建收发器与总线）。MiniCan 把它并入 `IMiniAdapter.Open`，减少一层间接——这是「抓精髓、舍细节」的取舍。

## 31.5 注册表本体

```csharp
namespace MiniCan.Core;

public sealed class MiniRegistry
{
    private static readonly Lazy<MiniRegistry> _instance =
        new(() => new MiniRegistry(AppDomain.CurrentDomain.GetAssemblies()), true);

    public static MiniRegistry Instance => _instance.Value;

    private readonly Dictionary<string, IMiniAdapter> _adapters =
        new(StringComparer.OrdinalIgnoreCase);                       // scheme -> adapter
    private readonly Dictionary<string, string> _alias =
        new(StringComparer.OrdinalIgnoreCase);                       // alias  -> scheme
    private readonly Dictionary<string, IMiniModelProvider> _providers = new();
    private readonly object _sync = new();

    public MiniRegistry(IEnumerable<Assembly> assemblies)
        => Discover(assemblies);

    // 查找
    public bool TryGetAdapter(string scheme, out IMiniAdapter adapter)
    {
        lock (_sync)
        {
            if (_alias.TryGetValue(scheme, out var canonical)) scheme = canonical;
            return _adapters.TryGetValue(scheme, out adapter!);
        }
    }

    public IReadOnlyList<string> Schemes
    {
        get { lock (_sync) return _adapters.Keys.ToArray(); }
    }
    // 注册与发现见下节
}
```

注意三处与 CanKit 同构的细节：

- **`Lazy<T>` 惰性单例**：首次访问才构建（第 6 章）；
- **`_alias` 别名表**：`memory://` 与 `mini://` 指向同一适配器；
- **所有字典由 `_sync` 保护**：读方法用 `lock` 取快照/查表。

## 31.6 自动发现

发现逻辑用反射扫描程序集，找出所有带 `[MiniRegistryEntry]` 且实现 `IMiniAdapter` 的类型：

```csharp
private void Discover(IEnumerable<Assembly> assemblies)
{
    lock (_sync)
    {
        var found = new List<(int Order, IMiniAdapter Adapter, string Scheme)>();

        foreach (var asm in assemblies)
        {
            foreach (var type in SafeGetTypes(asm))
            {
                var attr = type.GetCustomAttribute<MiniRegistryEntryAttribute>(inherit: false);
                if (attr?.Enabled != true) continue;
                if (!typeof(IMiniAdapter).IsAssignableFrom(type)) continue;
                if (type.IsAbstract || type.IsGenericTypeDefinition) continue;

                IMiniAdapter? adapter = null;
                try { adapter = (IMiniAdapter?)Activator.CreateInstance(type); }
                catch { /* 单个适配器构造失败不影响其它 */ }
                if (adapter is null) continue;

                found.Add((attr.Order, adapter, attr.Scheme));
            }
        }

        // 按 Order 注册；重复 scheme 抛异常（帮助尽早发现冲突）
        foreach (var (_, adapter, scheme) in found.OrderBy(f => f.Order))
        {
            if (_adapters.ContainsKey(scheme))
                throw new InvalidOperationException($"Duplicate scheme '{scheme}'.");

            _adapters[scheme] = adapter;
            foreach (var a in adapter.Alias) _alias[a] = scheme;

            foreach (var p in adapter.Providers)
                _providers[p.DeviceType] = p;
        }
    }
}

/// <summary>某程序集部分类型加载失败时，取能加载的那部分。</summary>
private static IEnumerable<Type> SafeGetTypes(Assembly asm)
{
    try { return asm.GetTypes(); }
    catch (ReflectionTypeLoadException ex) { return ex.Types.Where(t => t != null)!; }
    catch { return Array.Empty<Type>(); }
}
```

四个设计要点：

1. **反射 + 特性**：无需任何手工 `Register(...)` 调用；
2. **`try/catch` 兜底**：单个适配器实例化失败不会让整个注册表崩溃；
3. **`Order` 排序**：允许适配器声明注册优先级；
4. **重复 scheme 立即报错**：把配置错误暴露在启动阶段。

### 31.6.1 程序集可见性的坑

反射只能扫到**已加载**的程序集。如果用户代码从未引用 `MiniCan.Adapter.Memory`，它就不会被加载，注册表自然扫不到。

CanKit 的解法是编译期生成一个「预加载清单」，主动 `Assembly.Load`（第 6 章）。MiniCan 用一个更简单但同样有效的办法：**在门面首次使用前，显式加载已知适配器程序集**。

```csharp
public static class MiniAdapterPreload
{
    /// <summary>在访问 MiniRegistry.Instance 之前调用。</summary>
    public static void EnsureLoaded(params string[] assemblyNames)
    {
        foreach (var name in assemblyNames)
        {
            try { Assembly.Load(new AssemblyName(name)); }
            catch { /* 忽略：该适配器未随应用发布 */ }
        }
    }
}
```

> **CanKit 对照**：这正是第 6 章 `AdapterPreloadList` 解决的问题，也是第 25 章测试里 `SafeLoad(...)` 出现的原因。

## 31.7 编写一个「空」适配器验证注册表

在实现真正的内存适配器（M5）之前，先写一个骨架验证注册表：

```csharp
// src/MiniCan.Adapter.Memory/MemoryAdapter.cs
using MiniCan.Abstractions;
using MiniCan.Core;

namespace MiniCan.Adapter.Memory;

[MiniRegistryEntry("mini", Order = 0)]
public sealed class MemoryAdapter : IMiniAdapter
{
    public string Scheme => "mini";
    public IReadOnlyList<string> Alias => new[] { "memory" };
    public IReadOnlyList<IMiniModelProvider> Providers => new[] { new MemoryProvider() };

    // M5 实现；这里先抛异常
    public IMiniBus Open(MiniEndpoint ep, Action<IMiniBusInitConfigurator>? configure)
        => throw new NotImplementedException("M5 will implement.");

    public PreparedContext Prepare(MiniEndpoint ep, Action<IMiniBusInitConfigurator>? configure)
        => throw new NotImplementedException("M5 will implement.");
}

public sealed class MemoryProvider : IMiniModelProvider
{
    public string DeviceType => "MiniCan.Memory";
    public MiniFeature StaticFeatures => MiniFeature.Classic | MiniFeature.Fd
                                       | MiniFeature.Filters | MiniFeature.CyclicTx;

    public (MiniBusOptions, MiniBusInitConfigurator) CreateChannelOptions()
    {
        var options = new MiniBusOptions { ChannelName = "ch0" };
        var cfg = new MiniBusInitConfigurator().Init(options);
        return (options, cfg);
    }
}
```

## 31.8 验收测试

```csharp
[Fact]
public void Registry_Finds_Memory_Adapter()
{
    MiniAdapterPreload.EnsureLoaded("MiniCan.Adapter.Memory");
    Assert.True(MiniRegistry.Instance.TryGetAdapter("mini", out var adapter));
    Assert.Equal("mini", adapter.Scheme);
}

[Fact]
public void Registry_Resolves_Alias()
{
    MiniAdapterPreload.EnsureLoaded("MiniCan.Adapter.Memory");
    Assert.True(MiniRegistry.Instance.TryGetAdapter("memory", out _));
}

[Fact]
public void Registry_Unknown_Scheme_Returns_False()
{
    Assert.False(MiniRegistry.Instance.TryGetAdapter("nope", out _));
}
```

> **注意**：测试里必须先 `EnsureLoaded`，因为测试宿主可能尚未加载适配器程序集——这与第 25 章 `TestCaseProvider` 的做法一致。

## 31.9 验收清单

- [ ] `[MiniRegistryEntry]` 特性可用
- [ ] `IMiniAdapter` / `IMiniModelProvider` / `PreparedContext` 定义完成
- [ ] `MiniRegistry` 支持 scheme 与 alias 查询
- [ ] 反射扫描能发现 `MemoryAdapter`
- [ ] 重复 scheme 抛异常；未知 scheme 返回 false
- [ ] 全部测试通过

## 本章小结

- 注册表把「有哪些适配器」从编译期解耦到运行期。
- 用「特性 + 反射」实现自动发现，`Order` 控制顺序、`try/catch` 兜底。
- 别名表让 `mini://` 与 `memory://` 等价。
- 程序集可见性是反射发现的常见坑，用预加载解决。
- 先写骨架适配器，把注册表这条链路验证通，再进入 M4/M5。

## 延伸阅读

- [第 6 章 注册表与自动发现](06-registry.md)、[第 8 章 SPI 扩展接口](08-spi-interfaces.md)。

---

[← 上一章：里程碑 2 API 契约](30-hands-on-contracts.md) | [返回目录](README.md) | [下一章：里程碑 4 门面与端点 →](32-hands-on-facade.md)

