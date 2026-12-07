# 第 6 章 注册表与自动发现

> `CanRegistry` 是 CanKit 的「中枢神经」：所有适配器的 Provider、Factory 与 Endpoint 都注册在这里。本章解析它的数据结构、自动发现机制与注册管道。

## 6.1 为什么需要注册表

第 3 章已经点明：若不用注册表，门面就要硬编码所有适配器。注册表的价值是**把「有哪些适配器」这件事从编译期解耦到运行期**。

CanKit 的注册表需要回答四类查询：

| 查询 | 输入 | 输出 |
| --- | --- | --- |
| 解析设备 | `DeviceType` | `ICanModelProvider` |
| 取工厂 | `factoryId`（如 `"PCAN"`） | `ICanFactory` |
| 打开通道 | endpoint（如 `"pcan://..."`） | `ICanBus` |
| 嗅探准备 | endpoint | `PreparedBusContext` |
| 枚举设备 | scheme（如 `"pcan"`） | `IEnumerable<BusEndpointInfo>` |

## 6.2 注册表的数据结构

`CanRegistry` 内部就是若干张被同一把锁保护的字典：

```csharp
public partial class CanRegistry
{
    private static readonly Lazy<CanRegistry> _registry =
        new(BuildRegistry, LazyThreadSafetyMode.ExecutionAndPublication);

    public static CanRegistry Registry => _registry.Value;

    // 单一锁保护所有字典
    private readonly object _sync = new();

    private readonly Dictionary<string, ICanFactory> _factories = new();

    private readonly Dictionary<string, Func<IEnumerable<BusEndpointInfo>>> _enumerators =
        new(StringComparer.OrdinalIgnoreCase);          // scheme → 枚举函数

    private readonly Dictionary<string, string> _enumeratorAlias =
        new(StringComparer.OrdinalIgnoreCase);          // 别名 → 规范 scheme

    private readonly Dictionary<string, Func<CanEndpoint, Action<IBusInitOptionsConfigurator>?, ICanBus>> _handlers =
        new(StringComparer.OrdinalIgnoreCase);          // scheme → 打开函数

    private readonly Dictionary<string, Func<CanEndpoint, Action<IBusInitOptionsConfigurator>?, PreparedBusContext>> _prepareHandlers =
        new(StringComparer.OrdinalIgnoreCase);          // scheme → 准备函数

    private readonly Dictionary<DeviceType, ICanModelProvider> _providers = new();
}
```

两个设计要点：

1. **`Lazy<T>` + `ExecutionAndPublication`**：注册表在首次访问时惰性构建，且构建过程线程安全（只执行一次）。
2. **`_handlers` 存的是委托（函数），不是实例**。这样「打开一个通道」被抽象成一个 `(CanEndpoint, configure) → ICanBus` 的函数，完全与具体适配器类型解耦。

## 6.3 自动发现：扫描程序集

注册表构建分两步。第一步 `BuildRegistry`（在 `CanRegistry.cs` 中）解决「有哪些程序集要扫描」：

```csharp
private static CanRegistry BuildRegistry()
{
    try
    {
        var genType = Entry().GetType("CanKit.Core.Internal.AdapterPreloadList", false);

        if (genType?
                .GetField("Assemblies", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static)?
                .GetValue(null) is string[] names)
        {
            foreach (var n in names.Where(s => !string.IsNullOrWhiteSpace(s)))
            {
                try { SafeLoad(new AssemblyName(n)); }
                catch { /* 忽略单次加载错误 */ }
            }
        }
    }
    catch { /* 忽略预加载反射错误 */ }

    var asms = AppDomain.CurrentDomain.GetAssemblies()
        .Where(a => !a.IsDynamic)
        .ToArray();

    return new CanRegistry(asms);
}
```

这里有两点值得展开：

### 6.3.1 AdapterPreloadList：解决「程序集未被加载」

.NET 的默认行为是**按需加载程序集**。如果用户代码只 `using` 了 `CanKit.Core` 而从未显式引用 `CanKit.Adapter.PCAN`，那么 `CanKit.Adapter.PCAN` 程序集可能根本没被加载，反射自然扫不到它。

CanKit 的解法是生成一个 `CanKit.Core.Internal.AdapterPreloadList`（由 MSBuild 任务在编译期生成），其中列出所有被引用的适配器程序集名。注册表构建时先按这个清单**主动加载**这些程序集，再扫描。

> 这就是 README 中「CanKit.Core auto-discovers adapter assemblies from your references (via a small generated preload list)」的含义——无需手动注册。

### 6.3.2 Entry()：找到「入口程序集」

`SafeLoad` 需要一个入口程序集来承载预加载清单：

```csharp
private static Assembly Entry()
{
    var entry = Assembly.GetEntryAssembly();
    if (entry != null) return entry;

    var withEntry = AppDomain.CurrentDomain.GetAssemblies()
        .FirstOrDefault(a => a.EntryPoint != null);
    if (withEntry != null) return withEntry;

    return Assembly.GetExecutingAssembly();
}
```

在单元测试等没有 `EntryAssembly` 的场景下，它会退回到「任意有入口点的程序集」，再退回到当前程序集，保证鲁棒性。

## 6.4 注册管道：Registers × Entries

第二步是执行注册管道（`CanRegistry.AutoDiscovery.cs`）。它先扫描出两类东西：

- **Registers**（`ICanRegister` 的实现，通常由适配器提供）；
- **Entries**（`ICanRegistryEntry` 的实现，是「如何注册」的逻辑）。

`DiscoverRegisters` / `DiscoverEntries` 都靠反射筛选带 `[CanRegistryEntry]` 特性的类型：

```csharp
private static IEnumerable<(int Order, ICanRegister Register, string Desc)> DiscoverRegisters(Assembly asm)
{
    foreach (var type in SafeGetTypes(asm))
    {
        var attr = type.GetCustomAttribute<CanRegistryEntryAttribute>(inherit: false);
        if (attr?.Enabled == true && typeof(ICanRegister).IsAssignableFrom(type)
            && !type.IsAbstract && !type.IsGenericTypeDefinition)
        {
            ICanRegister? reg = null;
            try { reg = (ICanRegister?)Activator.CreateInstance(type); }
            catch { /* 忽略创建失败 */ }
            if (reg is null) continue;
            yield return (attr.Order, reg, attr.Name);
        }
    }
}
```

然后执行**双重循环**：对每个 Register，依次运行所有 Entry（按 `Order` 升序）：

```csharp
private void ExecuteRegistrationPipeline(Assembly[] assemblies)
{
    var registers = new List<(int Order, ICanRegister Register, string Desc)>();
    var entries = new List<(int Order, ICanRegistryEntry Entry, string Desc)>();

    foreach (var asm in assemblies)
    {
        registers.AddRange(DiscoverRegisters(asm));
        entries.AddRange(DiscoverEntries(asm));
    }

    // 对每个 register，按 order 运行每个 entry
    foreach (var (_, reg, rName) in registers.OrderBy(r => r.Order))
    {
        foreach (var (order, entry, eDesc) in entries.OrderBy(e => e.Order))
        {
            try { entry.Register(rName, reg); }
            catch (Exception ex)
            {
                CanKitLogger.LogWarning($"Entry '{eDesc}' failed for Register '{rName}'. Order={order}", ex);
            }
        }
    }
}
```

这是一种**「数据（Register）× 算法（Entry）」的矩阵式注册**：适配器只声明「我有什么」（实现了哪些 `ICanRegisterXxx` 接口），注册逻辑由 Core 提供的 Entry 统一处理。**单个 Entry 抛异常不会中断整体注册**，只记录警告。

`SafeGetTypes` 还处理了 `ReflectionTypeLoadException`（某程序集部分类型加载失败时，取能加载的那部分）。

## 6.5 内置的三个注册入口

Core 自带三个 `ICanRegistryEntry`，它们的 `Order` 决定了执行顺序：

| Entry | Order | 作用 |
| --- | --- | --- |
| `RegisterFactoriesEntry` | **-100** | 若 register 实现 `ICanRegisterFactory`，注册工厂 |
| `RegisterProvidersEntry` | **-50** | 若 register 实现 `ICanRegisterProviders`，注册 Provider |
| `RegisterEndpointsEntry` | **0** | 若 register 实现 `IRawRegisterEndpoint`，注册 endpoint |

以 `RegisterFactoriesEntry` 为例：

```csharp
[CanRegistryEntry(CanRegistryEntryKind.Adapter, "Factories", Order = -100)]
internal sealed class RegisterFactoriesEntry : ICanRegistryEntry
{
    public void Register(string name, ICanRegister register)
    {
        if (register is not ICanRegisterFactory fr) return;
        var (id, factory) = fr.Factory;
        if (string.IsNullOrWhiteSpace(id)) return;
        try { CanRegistry.Instance!.RegisterFactory(id, factory); }
        catch (Exception ex) { CanKitLogger.LogWarning($"Factory registration failed. Id='{id}'...", ex); }
    }
}
```

这种设计的好处：**适配器只需实现接口，无需知道注册细节**。将来若要新增「注册维度」（比如某种新资源），只要加一个 Entry 即可。

## 6.6 一个适配器的注册声明

以 PCAN 的 `PcanCoreRegister` 为例，它同时实现了三个 SPI 接口，一次性声明工厂、Provider 与 endpoint：

```csharp
[CanRegistryEntry(CanRegistryEntryKind.Adapter, "PCAN")]
internal sealed class PcanCoreRegister : ICanRegisterFactory, ICanRegisterProviders, IRawRegisterEndpoint
{
    public (string FactoryId, ICanFactory Factory) Factory
        => ("PCAN", new PcanFactory());

    public IEnumerable<ICanModelProvider> Providers
        => [new PcanProvider()];

    public RawEndpointRegistration Endpoint
        => new("pcan", PcanEndpoint.Open, PcanEndpoint.Prepare)
        {
            Alias = ["pcanbasic", "peak"],       // 别名
            Enumerate = PcanEndpoint.Enumerate   // 设备枚举
        };
}
```

短短的几行，就完成了「scheme=pcan（及别名 pcanbasic/peak）→ 打开函数」「factoryId=PCAN → 工厂」「DeviceType → Provider」的全部登记。`RawEndpointRegistration` 的定义：

```csharp
public sealed class RawEndpointRegistration(
    string scheme,
    Func<CanEndpoint, Action<IBusInitOptionsConfigurator>?, ICanBus> open,
    Func<CanEndpoint, Action<IBusInitOptionsConfigurator>?, PreparedBusContext> prepare)
{
    public string Scheme { get; init; } = scheme;
    public IReadOnlyList<string> Alias { get; init; } = [];
    public Func<..., ICanBus> Open { get; init; } = open;
    public Func<..., PreparedBusContext> Prepare { get; init; } = prepare;
    public Func<IEnumerable<BusEndpointInfo>>? Enumerate { get; init; }
}
```

`RegisterEndPoint` 会把别名也登记到 `_enumeratorAlias`，因此 `pcanbasic://...` 与 `peak://...` 都能打开同一适配器。

## 6.7 DeviceType：一种「可扩展枚举」

CanKit 需要表达「设备类型」这个枚举值，但又希望**第三方能自由新增**（枚举类型做不到这一点）。解决方案是一个**基于字符串 Id 的递归 record**：

```csharp
public abstract record DeviceType
{
    private static readonly Dictionary<string, DeviceType> _byId = new(StringComparer.OrdinalIgnoreCase);
    private static readonly List<DeviceType> _all = new();

    public static readonly DeviceType Unknown = new Generic("unknown");

    protected DeviceType(string id)
    {
        if (string.IsNullOrWhiteSpace(id)) throw new ArgumentException("id is required", nameof(id));
        Id = id;
        lock (_gate)
        {
            if (_byId.ContainsKey(Id))
                throw new InvalidOperationException($"DeviceType id '{Id}' already registered.");
            _byId[Id] = this;
            _all.Add(this);
        }
    }

    public string Id { get; }

    public static bool TryFromId(string id, out DeviceType value) { ... }
    public static DeviceType FromId(string id) => TryFromId(id, out var v) ? v : throw new KeyNotFoundException(...);
    public static DeviceType Register(string id) => new Generic(id);
    public static IReadOnlyList<DeviceType> List() { ... }

    private sealed record Generic : DeviceType { public Generic(string id) : base(id) { } }
}
```

各适配器在 `Definitions/*DeviceType.cs` 中定义自己的类型，例如：

```csharp
public sealed record PcanDeviceType : DeviceType
{
    public static readonly DeviceType PCANBasic = new PcanDeviceType("PCANBasic");
    // ...
}
```

这套设计的好处：

- **Id 唯一、大小写不敏感**，构造即注册，重复注册会抛异常；
- **支持枚举语义**（`List()` / `FromId()`），又有**扩展能力**（任何人可 `Register("MyDevice")`）；
- 作为 `Dictionary<DeviceType, ICanModelProvider>` 的键，天然支持值相等（record 语义）。

## 6.8 并发安全

CHANGELOG 的 `0.5.6` 明确记录了注册表的并发修复：

> *Concurrent registration, resolution, factory lookup, and endpoint enumeration in `CanRegistry` are now synchronized and enumeration uses stable snapshots.*

其要点：

1. **所有字典由同一把 `_sync` 锁保护**。注释写得很清楚：

   > *Every dictionary in this class is guarded by this lock. Registration happens mostly during startup, but the public read surface (Resolve/Factory/TryOpen*/Enumerate) is reachable from arbitrary threads concurrently with any late (re-)registration.*

2. **枚举使用稳定快照**。因为 C# 迭代器不能在 `lock` 内 `yield`，且不能边遍历边被并发修改，所以 `EnumerateEndPoints` 先 `ToArray()` 快照，再在锁外迭代（见 7.8 节）。

3. **注册入口内部捕获异常**，单个失败不影响全局。

## 本章小结

- `CanRegistry` 是惰性单例，内部用五张字典承载 Provider / Factory / 打开 / 准备 / 枚举的映射。
- `BuildRegistry` 通过生成清单 `AdapterPreloadList` 主动加载适配器程序集，再扫描。
- 注册管道采用「Register（数据）× Entry（算法）」矩阵，`Order` 决定执行顺序。
- 三个内置 Entry 分别处理 Factory（-100）、Provider（-50）、Endpoint（0）。
- 适配器只需一个 `[CanRegistryEntry]` 标注的注册类即可完成全部登记。
- `DeviceType` 是可扩展的「字符串 Id 枚举」，构造即注册。
- 注册表整体并发安全，枚举用快照避免遍历崩溃。

## 延伸阅读

- [第 7 章 门面与端点系统](07-endpoints-facade.md) —— 看注册表如何被门面使用。
- [第 8 章 SPI 扩展接口](08-spi-interfaces.md) —— `ICanRegister` 家族的完整定义。
- [第 27 章 编写自定义适配器](27-custom-adapter.md) —— 亲手写一个注册类。

---

[← 上一章：统一帧模型](05-frame-model.md) | [返回目录](README.md) | [下一章：门面与端点系统 →](07-endpoints-facade.md)


