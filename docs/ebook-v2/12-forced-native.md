# 第 12 章 题九 · 原生互操作总在位数上翻车

> 前面几章都在「设计」。这一章对上**真实的边界**：代码之外的世界——驱动、DLL、位数、编组。

## 12.1 这道题是被什么逼出来的

**场景**：7 家厂商的 SDK 全是 C/C++ 的原生库。要通过 P/Invoke 调用它们。

而用户的第一次体验，**大概率是失败**：

- 驱动没装 → `DllNotFoundException`
- 装了 32 位库但进程是 64 位 → `BadImageFormatException`
- 库找得到但函数签名不对 → 调用返回垃圾值或崩溃
- 数组传进去，原生填充了，托管侧却读不到

**约束**：

| # | 约束 | 为什么不能让步 |
| --- | --- | --- |
| C1 | 失败信息必须**可诊断** | 「装什么、装哪一位、放哪里」都要能读出来 |
| C2 | **不能在启动时崩溃** | 用户可能只用 Virtual 适配器；不该因为没装 PCAN 驱动就无法启动 |
| C3 | 编组必须**正确**（不能"大多数时候对"） | 这类 bug 只在特定数据下暴露，排查成本极高 |
| C4 | 生产构建**不能被测试代码污染** | 不能为了可测试性给热路径加虚调用或分支 |

**被逼到墙角的那一刻**是 C1 与 C2 的冲突：

> C1 想在**第一次接触驱动**时就给出完整诊断；
> C2 又不想让「没装驱动」阻止整个程序启动。
>
> **那么：把「探测与报错」放在哪个时刻，才能既早又安全？**

## 12.2 直觉答案：直接 P/Invoke，让它自己抛

```csharp
[DllImport("PCANBasic.dll")]
private static extern TPCANStatus CAN_Initialize(ushort Channel, TPCANBaudrate Btr0Btr1);

// 直接调用
var st = CAN_Initialize(channel, baud);     // 没装驱动 → DllNotFoundException
```

**三个问题：**

### 问题一：`DllNotFoundException` 几乎不可操作

用户看到的是一行**库名 + 系统错误码**。他不知道：

- 这个库属于哪个产品？
- 该装 x86 还是 x64？
- 装完要不要重启？
- 应该放在哪个目录？

**结果**：用户去搜索引擎搜 DLL 名，找到一堆无关页面，最后来提 issue——而 issue 的第一句话就是「PCANBasic.dll 找不到」。

### 问题二：`BadImageFormatException` 更劝退

位数不匹配时抛的是 `BadImageFormatException`，字面意思是「坏的图像格式」——**和 DLL 位数毫无关系**。

用户完全无法从异常名推出「我装的是 32 位，但我的进程是 64 位」。

### 问题三：编组错误不会立刻暴露

这是最危险的一类。三个典型：

| 坑 | 现象 |
| --- | --- |
| 接收数组没标 `[Out]` | 原生填充了，托管侧读到的还是初始值（永远收不到数据） |
| 分批调用用「累计值」判断 | 第二批被误判为「写满」，剩下的帧被丢弃 |
| 结构体没标 `LayoutKind.Sequential` | 字段错位，ID 与数据互换 |

这三个都不会立即崩溃——**它们只是「偶尔不对」**。

**三个问题的共同性质**：

> 它们全都发生在**边界**上：你的代码与外部世界之间的那条缝。
> 边界问题的特点是——**它无法被单元测试覆盖，却每天都有人踩。**

**动作一：翻译**

问一句：**「原生边界上会发生哪几类失败？」**

| 类别 | 触发条件 | 现有异常 | 可诊断性 |
| --- | --- | --- | --- |
| ① 库找不到 | 未安装 / 不在搜索路径 | `DllNotFoundException` | 差 |
| ② 位数不符 | 32 位库 + 64 位进程 | `BadImageFormatException` | 极差 |
| ③ 符号不对 | 库版本不匹配 | `EntryPointNotFoundException` / 崩溃 | 差 |
| ④ 调用失败 | 参数或状态非法 | 返回错误码 | 取决于是否被检查 |
| ⑤ 编组错误 | 结构体/数组/返回值约定不一致 | **无异常** | 无 |

**看这张表最重要的一列：最后一列。**

> 前四类至少会**抛**，第五类**什么都不抛**——它只是偷偷给你错的数据。

这就是为什么本章的重点不只是「包装异常」，还有「把编组约定写对」。

## 12.3 降阶链

### 低阶问题 1：一条「可诊断」的原生加载错误，必须包含哪几项信息？

先反问：**用户需要知道什么，才能自己修好？**

| 用户要回答的问题 | 错误信息里必须有 |
| --- | --- |
| 是哪个库？ | **库名**（`PCANBasic.dll`） |
| 它属于哪个产品？ | **厂商运行时名**（「PCAN-Basic runtime」） |
| 我装错位数了吗？ | **进程位数**（64-bit process） |
| 它该放哪里？ | **搜索路径提示**（DLL search path / 应用目录） |
| 是缺库还是库坏了？ | **失败性质**（not found / invalid image） |

于是可以定一个**模板**：

```csharp
public static string FormatMessage(string libraryName, string vendorRuntime, Exception? cause = null)
{
    var bitness = Environment.Is64BitProcess ? "64-bit" : "32-bit";
    var mismatch = HasBadImage(cause)
        ? $" The loaded image is invalid or does not match this {bitness} process."
        : string.Empty;

    return $"Native library '{libraryName}' could not be loaded.{mismatch} " +
           $"Install the {vendorRuntime} and ensure '{libraryName}' is on the DLL search path " +
           $"for this {bitness} process.";
}
```

**生成的用户可见信息**：

> Native library 'PCANBasic.dll' could not be loaded. The loaded image is invalid or does not match this 64-bit process. Install the PCAN-Basic runtime and ensure 'PCANBasic.dll' is on the DLL search path for this 64-bit process.

**这条把「一次搜索 + 一次提问」省掉了**——用户读完就知道要做什么。

> ✅ 可验证：模板覆盖「缺库」与「位数不符」两种情况
> ✅ 缩空间：确定错误信息的必备字段
> ✅ 不靠灵感：站在用户角度列「我要知道什么」

### 低阶问题 2：探测放在哪个时刻？

三条候选：

| 时机 | 问题 |
| --- | --- |
| 程序启动 / 类型加载时（静态构造） | **违反 C2**：没装驱动就跑不起来 |
| **首次打开该适配器的通道时** | ✅ 只在「真的要用」时才探测 |
| 每次调用原生函数时 | 重复成本，且错误信息重复 |

**选「首次打开时」**，并在实现上做两件事：

1. **只探测一次**（用标志位缓存结果，避免重复加载尝试）；
2. **区分「环境不支持」与「代码错误」**——前者给出可操作错误，后者正常抛出。

```csharp
internal static class PcanPlatformGuard
{
    private static bool _checked;

    public static void Ensure()
    {
        if (_checked) return;
        // ... 平台判断 + 原生库探测
        _checked = true;
    }
}
```

**这条的普适结构**：

> 把「早失败」放在**刚好足够早**的位置：
> 太早 → 影响不用它的人；太晚 → 错误现场离原因太远。

> ✅ 可验证：只用 Virtual 适配器的程序，在没装任何驱动的机器上能正常启动
> ✅ 缩空间：确定探测时机
> ✅ 不靠灵感：列出各时机的代价

### 低阶问题 3：怎么让测试不依赖硬件？

用户真正的痛点是：**CI 上没有硬件，也没有驱动**，但核心逻辑必须被测试。

三条候选：

| 方案 | 做法 | 代价 |
| --- | --- | --- |
| ① 接口注入 | 把原生调用抽成接口，测试注入假实现 | **违反 C4**：生产代码多了虚调用与一层抽象 |
| ② 运行期开关 | 加一个 `if (IsFake)` 分支 | 分支留在生产代码里 |
| ③ **编译期替换** | 原生层提供两份实现，用 `#if FAKE` 选择 | 需要维护两份签名一致的实现 |

**选 ③**。理由：

```csharp
// Native/PcanNative.cs        —— 真实实现（生产构建）
[DllImport("PCANBasic.dll")] internal static extern TPCANStatus CAN_Write(...);

// Native/PcanNative.Fake.cs   —— 假实现（测试构建）
#if FAKE
internal static class PcanBasicNative
{
    public static unsafe TPCANStatus CAN_Write(TPCANHandle channel, TpcanMsg* message)
    {
        /* 写进进程内队列，由配对的通道读走 */
        Api.Submit((PcanChannel)channel, id, message->MSGTYPE, data, isFd: false);
        return TPCANStatus.PCAN_ERROR_OK;
    }
}
#endif
```

**收益（量化）**：

| | 接口注入 | 编译期替换 |
| --- | --- | --- |
| 生产构建的调用形式 | 虚调用（不可内联） | **直接静态调用，可内联** |
| 生产构建的代码体积 | 含假实现 | **假实现根本不存在** |
| 收发器代码是否需要改 | 需要（改成面向接口） | **一行不改** |
| 代价 | 抽象常驻 | 两份签名要人工保持一致 |

**取舍逻辑很清楚**：

> 原生边界是**热路径**（每帧一次调用）。在热路径上引入虚调用，是拿性能换可测试性。
> 而用编译期替换，两样都拿到了——代价只是「两份实现要同步维护」。

> ✅ 可验证：用 `FAKE` 构建跑通全部测试；用 Release 构建检查产物中不含假实现
> ✅ 缩空间：确定可测试性方案
> ✅ 不靠灵感：对「热路径上能不能加抽象」做成本核算

### 低阶问题 4：位数问题怎么系统性解决？

不要在每个适配器里各写一遍判断。先问：**厂商是怎么区分的？**

| 厂商 | 32/64 位库名 |
| --- | --- |
| PCAN | 同名 `PCANBasic.dll`（位数靠部署路径区分） |
| Vector | **不同名**：`vxlapi.dll`（x86）/ `vxlapi64.dll`（x64） |
| ZLG / ControlCAN | 同名（位数靠部署区分） |

**降阶为**：把「库名解析」抽成一处：

```csharp
// 按进程位数选择库名（Vector 的做法）
internal static string VxlApiDllName =>
    Environment.Is64BitProcess ? "vxlapi64.dll" : "vxlapi.dll";
```

**更实用的做法**：在错误信息里**明确报出当前进程位数**，引导用户去装对应版本——这已经能解决 90% 的问题。

> ✅ 可验证：64 位进程加载 32 位库时，错误信息包含「64-bit process」
> ✅ 缩空间：确定位数处理策略
> ✅ 不靠灵感：先调研各厂商的实际约定

### 低阶问题 5：编组的坑，怎么系统性防？

三类坑，各自的「预防动作」：

| 坑 | 预防动作 | 检查方式 |
| --- | --- | --- |
| **接收数组不回写** | 参数标 `[Out]` | 用假后端写数据 → 读回验证 |
| **分批调用误判** | 用**本次**返回值判断，不用**累计值** | 造 > 2 倍批量上限的数据量 |
| **结构体错位** | 标 `LayoutKind.Sequential`；枚举用 `[MarshalAs(UnmanagedType.U1)]` 显式宽度 | 用 `sizeof(T)` 与 C 侧 `sizeof` 对照 |
| **字符串编码** | 显式指定 `CharSet`（ANSI / Unicode） | 用非 ASCII 名称测试 |

**其中第二条值得单独讲**，因为它是**逻辑错误而非编组错误**：

```csharp
// ❌ 错误：用累计值判断「写满」
for (int i = 0; i < frames.Count; i += BATCH_COUNT)
{
    var n = VCI_Transmit(..., batch);        // batch 大小 = BATCH_COUNT
    totalWritten += n;
    if (totalWritten == BATCH_COUNT) break;  // ← 第二批时 totalWritten=64，立刻 break！
}
// 结果：发 128 帧，实际只发出 64 帧，剩下 64 帧静默丢弃

// ✅ 正确：用本次调用的返回值
var n = VCI_Transmit(..., batch);
if (n < batch.Length) break;                 // 本次没写满 → 说明驱动满了
totalWritten += n;
```

**这条的普适结构**：

> 在「分批调用外部接口」时，**判断依据必须是「本次调用的结果」**，而不是「累计值」。
> 因为累计值天然会达到某个阈值，而那个阈值与「本次是否成功」无关。

> ✅ 可验证：造 3 倍批量的数据，验证全部发出
> ✅ 缩空间：确定编组与分批的正确写法
> ✅ 不靠灵感：逐个列举「可能哪里错」

### 低阶问题 6：怎么把五类失败统一包装？

用一个**带错误码的异常**，把「库级错误」与「调用级错误」分开：

```csharp
public enum CanKitErrorCode
{
    NativeCallFailed      = 9000,   // 库加载成功，但调用返回了错误状态
    NativeLibraryNotFound = 9001,   // 库缺失 / 位数不符（加载阶段）——环境问题
}

public class CanNativeCallException : CanBusException
{
    public CanNativeCallException(string operation, string message,
        uint? nativeErrorCode = null, Exception? innerException = null)
        : base(CanKitErrorCode.NativeCallFailed, $"{message} (Operation: {operation})",
               nativeErrorCode, innerException)
    { Operation = operation; }

    public string Operation { get; }      // ← 哪个操作失败
}
```

**两个设计的价值**：

1. **`9000` 与 `9001` 是两个码，不是一个**：
   - `9001`（库加载不了）是**环境问题** → 用户要装东西；
   - `9000`（调用返回错误）是**运行期问题** → 可能是参数、状态、硬件。
   **两者处理方式完全不同，必须在类型层面就分开。**

2. **`Operation` 字段**：把「哪个函数失败」写进异常。否则用户只看到「原生调用失败」，不知道是打开、读、还是写。

还有一个**幂等性**细节：包装函数要能做到「已经包装过的，不再包一层」。

```csharp
public static bool IsFailure(Exception exception)
{
    for (var current = exception; current != null; current = current.InnerException)
    {
        if (current is CanNativeCallException { ErrorCode: CanKitErrorCode.NativeLibraryNotFound })
            return false;                                   // 已包装 → 不再包装
        if (current is DllNotFoundException or BadImageFormatException)
            return true;
    }
    return false;
}
```

> ✅ 可验证：重复包装被阻止（异常链不会套三层）
> ✅ 缩空间：确定异常包装策略
> ✅ 不靠灵感：追问「这个函数会被调用几次」

## 12.4 信号表

| ① 信号（你看到的） | ② 调用什么 | ③ 为什么是它（连接） | ④ 不奏效时怎么降阶 |
| --- | --- | --- | --- |
| 用户报「找不到 XXX.dll」 | **带完整上下文的错误模板**（库名+运行时+位数+路径） | 边界错误的诊断价值 = 用户能否自己修好 | 若用户环境特殊 → 增加「已搜索哪些路径」的输出 |
| `BadImageFormatException` 让人看不懂 | **翻译成「位数不匹配」的人话** | 平台异常名与真实原因之间没有语义关联 | 若无法判断 → 打印进程位数与库位数（若能探测） |
| 没装驱动导致整个程序起不来 | **把探测放在「首次使用」** | 早失败要「刚好足够早」 | 若必须启动即校验 → 提供显式的 `ProbeAll()` 供用户主动调用 |
| CI 上没有硬件/驱动 | **编译期替换（`#if FAKE`）** | 热路径上加虚调用 = 用性能换可测试性；编译期替换两样都保住 | 若无法维护两份实现 → 退化为「可注入的工厂」，接受成本 |
| 要支持 32/64 位 | **库名解析集中一处 + 报出进程位数** | 位数是环境事实（第 9 章），不能散落各处 | 若厂商库名相同 → 靠部署路径 + 明确错误提示 |
| 接收数组永远读到初始值 | **给参数标 `[Out]`** | 编组约定必须显式；默认值不是「安全值」 | 若无法确认 → 用假后端做「写入→读回」验证 |
| 分批调用丢了后半批数据 | **用「本次返回值」判断，不用累计值** | 累计值必然触及阈值，与本次是否成功无关 | 若接口不返回已写数量 → 按固定批量保守推进 |
| 原生失败信息只有「调用失败」 | **错误码分域（加载 vs 调用）+ 操作名** | 两类失败的处理方式完全不同 | 若错误码不足 → 保留 `RawErrorCode` 供查厂商手册 |

## 12.5 回到源码：每个小问的落点

```csharp
// 低阶 1：可诊断的错误模板
public static string FormatMessage(string libraryName, string vendorRuntime, Exception? cause = null)
{
    var bitness = Environment.Is64BitProcess ? "64-bit" : "32-bit";
    var mismatch = HasBadImage(cause)
        ? $" The loaded image is invalid or does not match this {bitness} process."
        : string.Empty;
    return $"Native library '{libraryName}' could not be loaded.{mismatch} " +
           $"Install the {vendorRuntime} and ensure '{libraryName}' is on the DLL search path " +
           $"for this {bitness} process.";
}

// 低阶 2：平台守卫（只探测一次）
internal static class PcanPlatformGuard
{
    private static bool _checked;
    public static void Ensure()
    {
        if (_checked) return;
        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            throw new CanNativeCallException("Ensure", "PCAN adapter requires Windows.");
        // ... 探测 DLL
        _checked = true;
    }
}

// 低阶 3：编译期替换的假实现
// PcanNative.Fake.cs
#if FAKE
internal static class PcanBasicNative
{
    public static unsafe TPCANStatus CAN_Write(TPCANHandle channel, TpcanMsg* message) { /* 进程内回环 */ }
    public static unsafe TPCANStatus CAN_Read(TPCANHandle channel, out TpcanMsg msg, out TPCANTimestamp ts) { ... }
}
#endif

// 低阶 4：位数相关的库名解析
private const string Dll = "PCANBasic.dll";      // PCAN 同名；Vector 则按位数选 vxlapi/vxlapi64

// 低阶 5：分批复位的正确写法（ControlCAN 的修复）
var written = VCI_Transmit(deviceType, deviceIndex, canIndex, batchPtr, batch.Length);
if (written < batch.Length) break;               // ★ 用本次返回值，而不是累计值

// 低阶 5：接收数组回写
[DllImport("ControlCAN.dll")]
static extern unsafe uint VCI_Receive(..., [Out] VCI_CAN_OBJ* pReceive, ...);
//                                     ^^^^^ 少了这个，原生填充不会复制回托管内存

// 低阶 6：错误码分域
public enum CanKitErrorCode
{
    NativeCallFailed      = 9000,   // 调用失败（环境 OK）
    NativeLibraryNotFound = 9001,   // 库加载失败（环境问题）
}

// 低阶 6：包装幂等
public static bool IsFailure(Exception exception)
{
    for (var current = exception; current != null; current = current.InnerException)
    {
        if (current is CanNativeCallException { ErrorCode: CanKitErrorCode.NativeLibraryNotFound })
            return false;                       // 已包装
        if (current is DllNotFoundException or BadImageFormatException)
            return true;
    }
    return false;
}
```

## 12.6 结构提取：这一步可迁移到哪里

### 模式 38：边界失败的诊断模板

```
你要包装一个「外部世界」的失败（DLL / 服务 / 文件 / 证书）：
  用四个字段组成消息模板：
    ① 我找的是什么（名字）
    ② 它属于什么产品/来源（要去装什么）
    ③ 环境变量是什么（位数 / 版本 / 平台）
    ④ 我找过哪里（搜索路径）
  → 用户读完就能自己修，不必搜索或提问。
```

**适用场景**：原生库、证书、插件、模型文件、可执行依赖。

### 模式 39：编译期替换 vs 运行期注入

```
需要为「不可控部分」提供替身（测试/模拟）：
  若该部分是**热路径** → 编译期替换（#if），零生产开销，代价是两份实现同步
  若该部分是**冷路径** → 运行期注入（接口），实现简单，代价是抽象常驻
```

**判据**：数一下「这个调用每秒钟发生多少次」。上万次 → 编译期替换。

### 模式 40：分批调用的判断依据

```
你在循环里分批调用外部接口：
  判断「是否该停止」时，只能用「本次调用的结果」。
  绝不能用「累计值」——它迟早会撞上阈值。
```

**识别信号**：`if (total == BATCH)` 这类写法。

### 模式 41：把「环境问题」与「运行期问题」分成两个错误码

```
同一个子系统的失败可能来自两种根源：
  环境不具备（没装、版本不对、权限不足）→ 用户去修环境
  调用出错（参数、状态、资源）          → 代码或业务去修
  两者必须有不同的错误码，否则调用方无法分支处理。
```

## 12.7 迁移练习

**练习 1（错误模板）**：找一个你项目里「依赖外部文件/服务」的地方，为它的失败写一条包含四要素的模板。

**练习 2（热路径判定）**：列出你项目里所有「调用外部依赖」的点，标注每秒调用次数：

| 调用点 | 每秒次数 | 该用注入还是编译期替换 |
| --- | --- | --- |

**练习 3（分批审计）**：搜索你项目里所有分批调用（`for` + 批量接口），检查停止条件用的是「本次值」还是「累计值」。

**练习 4（错误码分域）**：检查你的错误码，是否有「环境问题」与「运行期问题」混用同一个码的情况。

## 本章小结

- 原生边界上有**五类失败**，其中第五类（编组错误）**什么都不抛**——最危险。
- 好的边界错误信息包含四要素：**库名、厂商运行时、进程位数、搜索路径**。
- 探测要放在「**首次使用**」——太早影响不用它的人，太晚错误现场太远。
- 热路径上的替身应该用**编译期替换**（零开销），冷路径才用运行期注入。
- 「分批调用」的停止条件只能用**本次返回值**，绝不能用累计值。
- **环境问题与运行期问题必须是两个不同的错误码**，否则调用方无法分支处理。
- 异常包装要**幂等**，否则异常链会越套越深。

## 延伸阅读

- 下一道题：没有硬件、没有驱动、没有流水线，怎么证明这些设计是对的？→ [第 13 章 题十 · 没有硬件怎么证明它对](13-forced-testing.md)。
- 想看这道题的完整代码：第一版《CanKit 深入解析》第 23 章。

---

[← 上一章：题八 · 协议要能架在极简地基上](11-forced-isotp.md) | [返回目录](README.md) | [下一章：题十 · 没有硬件怎么证明它对 →](13-forced-testing.md)



