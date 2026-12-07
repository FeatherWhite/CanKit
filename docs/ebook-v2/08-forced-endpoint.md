# 第 8 章 题五 · 一个字符串要打开所有硬件

> 前四章在解决「内部」的问题。这一章解决**入口**的问题：用户怎么把「我要连哪个设备」告诉你的库。

## 8.1 这道题是被什么逼出来的

**场景**：7 家厂商的设备，各自的「定位信息」完全不同：

| 厂商 | 定位方式 | 额外参数 |
| --- | --- | --- |
| PCAN | 通道名（`PCAN_USBBUS1`） | — |
| Kvaser | 通道号（`0`） | — |
| SocketCAN | 网络接口名（`can0`） | `#netlink` 配置模式、`rcvbuf` |
| ZLG | 型号 + 设备索引 + 通道号 | `USBCANFD-200U?index=0#ch1` |
| Vector | 应用名 + 通道 | `CanKit/0` |
| ControlCAN | 设备类型 + 索引 + 通道 | `USBCAN2?index=0#ch1` |
| Virtual | 会话名 + 通道 | `alpha/0` |

再叠加行为参数：比特率、FD 数据速率、工作模式（正常/只听/回环）、过滤规则、缓冲容量……

**约束**：

| # | 约束 | 为什么不能让步 |
| --- | --- | --- |
| C1 | **一套入口**打开所有厂商 | 否则用户要为每家学一套 API，「统一库」失去意义 |
| C2 | 参数**可打印、可粘贴、可写进配置文件与命令行** | 排障时第一句话永远是「你是怎么打开的？」 |
| C3 | 拼错了要**早报错**，且错误要可读 | 否则用户得到的是一个空引用或莫名失败 |
| C4 | 也要有**强类型入口** | 有些场景需要编译期检查与 IDE 补全 |
| C5 | 新增厂商**不改内核** | 与第 5 章联动 |

**被逼到墙角的那一刻**是 C1 与 C2 的合谋：

> C1 要求「所有厂商走同一个入口」；
> C2 要求「这个入口必须能被序列化成一行文本」。
>
> **那么：怎么把「各不相同」的定位信息，压进「同一个」字符串格式里？**

## 8.2 直觉答案：三种都不行

### 方案 A：一个大而全的参数列表

```csharp
ICanBus Open(DeviceType type, string? channelName, int channelIndex,
             uint bitrate, uint dataBitrate, bool isFd, WorkMode mode,
             FilterRule? filter, int bufferCapacity, ...);
```

**问题**：

- 参数数量会随厂商增长（加一个「Vector 需要 app 名」就破坏所有调用点）；
- 违反 C2（无法打印成一行文本）；
- 调用点难以阅读：`Open(t, n, i, 500000, 2000000, true, Normal, null, 1024)`。

### 方案 B：一个配置对象

```csharp
ICanBus Open(DeviceType type, BusOptions options);
```

**问题**：解决了参数爆炸，但**仍然不可序列化**——你没法把它放进命令行或配置文件；而且 C1 也没完全满足（还是要先选 `DeviceType`）。

### 方案 C：每家一个强类型方法

```csharp
Pcan.Open("PCAN_USBBUS1", ...);
Kvaser.Open(0, ...);
SocketCan.Open("can0", ...);
```

**问题**：

- 违反 C1（用户要知道每家是谁）；
- 违反 C5（新增厂商，用户代码要跟着改）；
- 仍然不可序列化。

**三个方案失败的共同原因**：

> 它们都在试图**枚举**「参数」，而没有先回答一个更基础的问题——
> **「打开设备」这件事，本质上包含哪几类信息？**

**动作一：翻译**

把「参数列表」翻译成「信息类别」：

| 你原来看到的 | 它其实是 |
| --- | --- |
| `channelName`, `channelIndex`, `deviceModel`, `appName` | 都是「打开**哪一个**」 |
| `bitrate`, `dataBitrate`, `isFd`, `mode`, `filter`, `buffer` | 都是「**怎么**打开」 |
| `DeviceType` | 是「**谁来**打开」 |

**三个类别，而不是十个参数。** 这就是翻译带来的收缩。

## 8.3 降阶链

### 低阶问题 1：「打开设备」到底需要哪几类信息？

不要罗列参数，先**归类**：

| 类别 | 回答的问题 | 例子 |
| --- | --- | --- |
| **① 谁来打开**（scheme） | 用哪家适配器 | `pcan` / `socketcan` / `zlg` |
| **② 打开哪个**（定位） | 哪台设备、哪个通道 | `PCAN_USBBUS1` / `can0` / `USBCANFD-200U?index=0#ch1` |
| **③ 怎么打开**（行为） | 速率 / 模式 / 过滤 / 缓冲 | `baud=500000`、`#netlink`、`listen-only` |

**归类的价值**：三类信息**互相独立**——换厂商不影响行为参数，换行为参数不影响定位。

> ✅ 可验证：任意两个参数，能判断它属于哪一类（无歧义）
> ✅ 缩空间：把「枚举 N 个参数」降为「设计 3 个槽位」
> ✅ 不靠灵感：分类

### 低阶问题 2：这三类信息，能否映射到一个已有的文本格式？

看看哪些现成的字符串格式恰好有三个「可独立存放的槽」：

| 格式 | 槽位 | 匹配度 |
| --- | --- | --- |
| `key=value` 配置行 | 1 个键空间 | ❌ 层级不够 |
| `命令 参数1 参数2` | 位置式 | ❌ 不利于扩展 |
| **URI**（`scheme://path?query#fragment`） | **4 个槽** | ✅ 正好够 |

**映射**：

```
scheme://path?query#fragment
   ↓       ↓      ↓      ↓
  ①谁     ②哪个   ③怎么  ③变体（模式开关）
```

例：

```
pcan://PCAN_USBBUS1
socketcan://can0#netlink
zlg://USBCANFD-200U?index=0#ch1
controlcan://USBCAN2?index=0#ch1
virtual://alpha/0
vector://CanKit/0
```

**为什么选 URI 而不是自定义格式**：

1. **它已经是标准**——用户一看就懂，不需要文档；
2. **工具链完备**——`Uri` 类、编辑器高亮、URL 解析库到处都是；
3. **天然可扩展**——加参数只动 `query`，不破坏已有格式。

> ✅ 可验证：7 家厂商的定位都能映射到 URI 的四个槽
> ✅ 缩空间：**确定格式**（这一步之后，语法就定了）
> ✅ 不靠灵感：找现成标准，而不是发明格式

**小结这条普适结构**：

> **配置的本质是「用现成格式表达你的领域」，而不是「为你的领域发明格式」。**

### 低阶问题 3：`scheme` 怎么变成「谁来打开」？

直接复用第 5 章已经建好的表：

```csharp
if (!CanRegistry.Instance.TryGetAdapter(ep.Scheme, out var adapter))
    throw new CanFactoryException(CanKitErrorCode.DeviceCreationFailed,
        $"No adapter registered for scheme '{ep.Scheme}'. Known: {string.Join(", ", ...)}");
```

**这一步本身没有新内容**——它的价值在于：**第 5 章的依赖倒置，在这里直接变成了功能**。

> 如果没有第 5 章，这里就必须写一个 `switch(scheme)`——第 5 章说的「每加一家改一个文件」的税，就会在这里再交一次。
>
> **这是「结构复用」的典型例子**：一个前期投入的结构，会在后续多个地方免掉重复劳动。

> ✅ 可验证：未知 scheme 抛出带「已知列表」的异常
> ✅ 缩空间：确认无需在本章新增映射机制
> ✅ 不靠灵感：复用已有结构

### 低阶问题 4：解析字符串时最容易踩的坑是什么？

先做一次**反推**：如果让你自己写解析，哪里会出错？

| 坑 | 现象 | 原因 |
| --- | --- | --- |
| `can0` 跑到 Host 里去了 | `ep.Path` 是空的 | `Uri` 把 `socketcan://can0` 的 `can0` 解析为 `Host` |
| query 键大小写不一致 | `?CH=1` 取不到 `ch` | 默认字典大小写敏感 |
| 未转义的字符 | `?name=a b` 解析失败 | 需要 URL 解码 |
| fragment 多了个 `#` | 拿到 `#netlink` 而不是 `netlink` | 忘了 `TrimStart('#')` |

**处理**：

```csharp
var uri = new Uri(endpoint, UriKind.Absolute);

// ★ 关键：把 Host 并入 Path
var trim = uri.AbsolutePath.Trim('/');
var path = uri.Host + (string.IsNullOrEmpty(trim) ? "" : "/" + trim);

// query：大小写不敏感 + 解码
var query = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
foreach (var pair in uri.Query.TrimStart('?').Split('&', StringSplitOptions.RemoveEmptyEntries))
{
    var kv = pair.Split('=', 2);
    query[Uri.UnescapeDataString(kv[0])] =
        kv.Length > 1 ? Uri.UnescapeDataString(kv[1]) : string.Empty;
}

var fragment = string.IsNullOrWhiteSpace(uri.Fragment) ? null : uri.Fragment.TrimStart('#');
```

**这一步的普适结构**：

> 当你把领域映射到某个**通用格式**时，一定会有一两处「通用格式的语义与你的领域不一致」。
> **不要对抗它，而要在一个固定的地方做一次转换**（这里是「Host 并入 Path」）。

> ✅ 可验证：`socketcan://can0` 的 `Path == "can0"`
> ✅ 缩空间：确定转换点，避免在 N 处修补
> ✅ 不靠灵感：先自问「哪会错」

### 低阶问题 5：拼错了怎么早报错？（C3）

**报错信息的设计，等价于「可诊断性设计」**。三级做法：

| 级别 | 做法 | 用户看到 |
| --- | --- | --- |
| ❌ 差 | 返回 `null` | 空引用异常，不知道哪错了 |
| ⚠️ 中 | 抛「无效端点」 | 知道错了，但不知道该怎么改 |
| ✅ 好 | 抛「未知 scheme 'pcanb'，已知：pcan, pcanbasic, peak, kvaser, ...」 | **直接指向修法** |

```csharp
throw new CanFactoryException(CanKitErrorCode.DeviceCreationFailed,
    $"No adapter registered for scheme '{ep.Scheme}'. " +
    $"Known: {string.Join(", ", CanRegistry.Instance.Schemes)}");
```

**这条的价值被严重低估**：错误信息是**最常被阅读的文档**。

> 一条好的错误信息，应该让用户**不需要搜索、不需要提问**就能改对。

> ✅ 可验证：错误信息里包含可用选项列表
> ✅ 缩空间：确定报错模板
> ✅ 不靠灵感：站在用户视角把错误信息读一遍

### 低阶问题 6：强类型入口（C4）要不要另起一套？

**不要。** 让强类型入口成为一个**薄封装**，内部仍然走 endpoint：

```csharp
public static class Kvaser
{
    public static ICanBus Open(int channel, Action<IBusInitOptionsConfigurator>? cfg = null)
        => CanBus.Open($"kvaser://{channel}", cfg);
}
```

**收益**：

1. 只有一条代码路径——**不会出现「强类型入口有 bug、字符串入口没有」的情况**；
2. 强类型入口可以随厂商演进（提供更贴合该厂商的参数），而内核不变；
3. 用户可以在两者间自由切换，因为它们**语义完全一致**。

> 这条的普适结构：**当你有两个入口时，让其中一个变成另一个的语法糖**——而不是让它们各自实现一遍。

> ✅ 可验证：`Kvaser.Open(0)` 与 `CanBus.Open("kvaser://0")` 行为一致
> ✅ 缩空间：排除「两套并行实现」
> ✅ 不靠灵感：数一下「实现路径有几条」

### 低阶问题 7：「打开」与「准备」要不要分成两步？

考虑一个真实需求：**在真正打开设备前，先知道它支持什么能力**（例如：「这个通道支不支持 CAN FD？」）。

如果只能「打开才能问」，就会：

- 为了问一个问题，占用设备；
- 若设备被别的进程占用，连「问」都做不到。

**降阶为两步**：

| 步骤 | 做什么 | 不做什么 |
| --- | --- | --- |
| **Prepare** | 解析 endpoint、构造 Provider 与选项、执行用户的 configure | **不创建设备、不打开通道** |
| **Open** | 在 Prepare 的结果上真正打开 | — |

```csharp
public static Capability QueryCapabilities(string endpoint, Action<IBusInitOptionsConfigurator>? configure = null)
{
    if (!BusEndpointEntry.TryPrepare(endpoint, configure, out var prepared) || prepared == null)
        throw new CanFactoryException(...);

    if (prepared.Provider is ICanCapabilityProvider sniffer)
        return sniffer.QueryCapabilities(prepared.BusOptions);   // 问驱动

    return new Capability(prepared.Provider.StaticFeatures);      // 退回静态声明
}
```

**这里有一个必须诚实写清的细节**：`Prepare` 阶段**仍可能加载原生库**（因为要问驱动）。文档必须写明，否则用户会以为它「零副作用」。

> 这条的普适结构：**把「读元数据」与「占资源」分成两步**，让「询问」不必付出「占用」的代价。

> ✅ 可验证：`QueryCapabilities` 不产生设备句柄
> ✅ 缩空间：确定两段式接口
> ✅ 不靠灵感：追问「问问题要不要占用资源」

## 8.4 信号表

| ① 信号（你看到的） | ② 调用什么 | ③ 为什么是它（连接） | ④ 不奏效时怎么降阶 |
| --- | --- | --- | --- |
| 参数数量**随实现方增长**，且互不相关 | **先归类，再定槽位** | 相关性低的信息应放进**独立槽位**，而不是同一个列表 | 若类别无法解耦 → 用「嵌套结构 + 每层独立扩展」 |
| 配置需要**可打印 / 可粘贴 / 可写文件** | **映射到现成的文本格式（URI）** | 用现成标准，比发明格式便宜得多 | 若领域无法映射到 URI → 用「命令 + 子命令 + 键值」 |
| 通用格式与本领域**语义不一致** | **在一个固定点做一次转换** | 转换点越少越好；N 处修补必然漏 | 若转换点太多 → 考虑自定义格式 |
| 用户拼错参数，但错误信息无帮助 | **把可用选项列进错误信息** | 错误信息是最常被阅读的文档 | 非文本界面 → 提供 `Enumerate()` 之类的枚举 API |
| 同一功能有**字符串入口 + 强类型入口** | **让强类型入口成为语法糖** | 两条实现路径 = 两倍 bug 面积 | 若强类型需额外参数 → 允许它先构造 endpoint 再调用 |
| 「询问信息」也要占用资源 | **分成 Prepare / Open 两步** | 询问不该付出占用的代价 | 若探测必然有副作用 → 文档明示 + 提供惰性探测 |
| 已经有了一个「按字符串查实现」的表 | **复用，不要重建** | 结构复用免掉重复劳动与不一致 | 若表结构不匹配 → 加一层适配，而不是复制一份 |

## 8.5 回到源码：每个小问的落点

```csharp
// 低阶 1 + 2 + 4：解析（含 Host 并入 Path 这一关键转换）
public static CanEndpoint Parse(string endpoint)
{
    if (string.IsNullOrWhiteSpace(endpoint)) throw new ArgumentNullException(nameof(endpoint));
    var uri = new Uri(endpoint, UriKind.Absolute);
    var schemePart = uri.Scheme;
    var trim = uri.AbsolutePath.Trim('/');
    var pathPart = uri.Host + (string.IsNullOrEmpty(trim) ? "" : "/" + trim);   // ★
    var frag = string.IsNullOrWhiteSpace(uri.Fragment) ? null : uri.Fragment.TrimStart('#');

    var query = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
    var q = uri.Query.TrimStart('?');
    if (!string.IsNullOrWhiteSpace(q))
        foreach (var pair in q.Split(new[] { '&' }, StringSplitOptions.RemoveEmptyEntries))
        {
            var kv = pair.Split(new[] { '=' }, 2);
            query[Uri.UnescapeDataString(kv[0])] =
                kv.Length > 1 ? Uri.UnescapeDataString(kv[1]) : string.Empty;
        }

    return new CanEndpoint(schemePart, pathPart, query, frag, endpoint);
}

// 低阶 3 + 5：查表 + 可诊断错误
public static ICanBus Open(string endpoint, Action<IBusInitOptionsConfigurator>? configure = null)
{
    if (BusEndpointEntry.TryOpen(endpoint, configure, out var bus) && bus != null)
        return bus;
    throw new CanFactoryException(CanKitErrorCode.DeviceCreationFailed,
        $"No endpoint handler registered for '{endpoint}'.");
}

// 低阶 7：Prepare 与 Open 分离
public static bool TryPrepare(string endpoint, Action<IBusInitOptionsConfigurator>? configure,
    out PreparedBusContext? prepared)
    => CanRegistry.Registry.TryPrepareEndPoint(endpoint, configure, out prepared);

// 低阶 6：强类型入口 = 语法糖
using CanKit.Adapter.Kvaser;
var bus = Kvaser.Open(0, cfg => cfg.TimingFd(1_000_000, 2_000_000));   // 内部仍是 kvaser://0
```

**适配器侧**：从三个槽位各取所需（以 SocketCAN 为例）：

```csharp
var ifname = ep.Path;                                            // ② 哪个：can0
if (string.Equals(ep.Fragment, "netlink", ...)) { /* ③ 怎么：启用 netlink 配置 */ }
if (ep.TryGet("rcvbuf", out var v) && int.TryParse(v, out var n)) { /* ③ 怎么：setsockopt */ }
```

## 8.6 结构提取：这一步可迁移到哪里

### 模式 21：配置即 DSL——先归类，再选现成格式

```
需要设计一个「可外部化」的配置入口：
  ① 先把参数按「回答什么问题」归类（通常 3~4 类就够）
  ② 再找一个恰好有这么多槽位的**现成格式**（URI / 命令行 / 连接串 / 路径）
  ③ 最后为「语义不一致的地方」安排一个固定的转换点
```

**适用场景**：数据库连接串、消息队列地址、云资源标识、插件定位符、CLI 参数。

### 模式 22：双入口时，让强类型成为语法糖

```
你有「字符串入口」与「强类型入口」两个 API：
  不要各自实现；让强类型入口构造字符串后走同一条路径。
  判据：数一下「从用户调用到核心实现」有几条路径 —— 必须只有一条。
```

### 模式 23：把「询问」与「占用」分开

```
一个操作既要能「读元数据」又要「占资源」：
  拆成 Prepare（只读元数据）与 Open（占资源）两阶段；
  并明确声明：Prepare 是否仍有副作用（如加载原生库）。
```

**通用性**：数据库（先取 schema 再连接）、文件系统（先 stat 再 open）、云资源（先 describe 再 create）。

### 模式 24：错误信息即文档

```
准备写一句错误信息时，问：
  用户看到这句话，能自己改对吗？
  不能 → 把「可用选项」「期望格式」「常见原因」加进去。
```

## 8.7 迁移练习

**练习 1（归类）**：挑一个你项目里的配置对象（或一个多参数方法），把参数按「回答什么问题」归类，看能否压缩到 3~4 类。

**练习 2（找标准）**：为你那个配置设计一个可外部化的格式。**优先用现成标准**（URI / 连接串 / kebab-case 命令行），而不是自定义。

**练习 3（转换点）**：列出用现成格式时的 3 处「语义不一致」，并为每处指定**唯一的转换点**。

**练习 4（错误信息）**：找出你项目里频率最高的 3 条错误信息，逐条问：「用户看完能自己改对吗？」不能就重写。

## 本章小结

- 三个直觉方案都失败，因为它们**在枚举参数，而不是在归类信息**。
- 降阶第一步是**归类**：谁来打开、打开哪个、怎么打开——三类，而不是十个参数。
- 选 **URI**，是因为它**已经有四个槽位**，不需要发明新格式。
- 映射到通用格式时必然有语义冲突（`Host` vs `Path`），**安排一个固定的转换点**即可。
- 错误信息要**列出可用选项**——它是最常被阅读的文档。
- 强类型入口应当是**语法糖**，保证只有一条实现路径。
- **Prepare / Open 分离**，让「询问能力」不必付出「占用设备」的代价；副作用要诚实写明。
- 第 5 章的依赖倒置在这里直接变成了功能——**结构会复用**。

## 延伸阅读

- 下一道题：当「支持什么」既不能写死、又必须提前知道，怎么办？→ [第 9 章 题六 · 能力不该写在纸上](09-forced-capability.md)。
- 想看这道题的完整代码：第一版《CanKit 深入解析》第 7 章。

---

[← 上一章：题四 · 误差不该累积](07-forced-periodic.md) | [返回目录](README.md) | [下一章：题六 · 能力不该写在纸上 →](09-forced-capability.md)



