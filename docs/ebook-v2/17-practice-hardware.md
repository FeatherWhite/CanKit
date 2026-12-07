# 第 17 章 实战三 · 从「自娱自乐」到「接得上真实硬件」

> 「能跑」「不崩」之后，最后一道关口是：**代码之外的世界。**
> 这一章的重点不是"怎么写 P/Invoke"，而是**每一步怎么验收**。

## 17.1 分水岭：边界是唯一无法单元测试的地方

回顾第 13 章的三层：

| 层 | 可测试性 |
| --- | --- |
| L1 纯逻辑 | 完全可控 |
| L2 边界替身 | 可控（用假后端） |
| **L3 真实边界** | **不可控** |

**L3 的特殊性在于**：

> 它的问题**不会在你机器上出现**——它们只出现在用户的机器上。
> 而且它们的表现往往是「找不到文件」「参数错误」这类**看起来与你无关**的信息。

所以这一章的目标不是「写出能跑的代码」，而是：

> **让每一次失败都指向一个具体的、用户可以自己完成的修复动作。**

## 17.2 五步接入，以及每一步的验收条件

| 步 | 做什么 | **验收条件** |
| :-: | --- | --- |
| ① | 原生绑定（`DllImport` + 结构体） | 用 `sizeof(T)` 与 C 头文件对照，**尺寸一致** |
| ② | 平台守卫 | 在没有该库的机器上调用 → 得到**可读错误**，而非崩溃 |
| ③ | 收发器（帧 ↔ 厂商报文） | 用假后端做「写入 → 读回」，**数据字节级一致** |
| ④ | 适配器（Endpoint + 注册） | `Enumerate()` 能列出该厂商的设备；未知 scheme 报错含已知列表 |
| ⑤ | Fake 后端 | `FAKE` 构建下全部测试可跑；`Release` 构建里**不含**假实现 |

**注意每一行都是一条「可以判对错」的条件**——这是把「写代码」变成「求解」的关键。

如果某一步的验收条件你写不出来，说明**你还不确定这一步要解决什么问题**。

## 17.3 三个必须做对的编组约定

这三个是第 12 章的模式 40 的具体化，在此给出**检查动作**：

### 约定一：结构体布局必须与 C 侧逐字段一致

```csharp
[StructLayout(LayoutKind.Sequential)]
internal unsafe struct VendorMsg
{
    public uint Id;
    [MarshalAs(UnmanagedType.U1)] public VendorFlags Flags;   // ← 显式 1 字节
    public byte Len;
    public fixed byte Data[64];                                // ← 内联定长
}
```

**检查动作**：打印 `sizeof(VendorMsg)`，与 C 侧 `sizeof` 对照。不一致就说明有字段宽度或对齐问题。

### 约定二：接收数组必须标 `[Out]`

```csharp
[DllImport(Dll)]
static extern unsafe int vendor_read(int handle, [Out] VendorMsg* buffer, int count, int timeout);
//                                               ^^^^^ 少了它，原生填充不会复制回托管内存
```

**症状**：**永远读到初始值**——表现为「收不到任何数据」，但没有任何异常。

**检查动作**：用假后端写入一条数据，然后读回并断言内容正确。

### 约定三：分批调用只看「本次返回值」

```csharp
// ✅
var written = vendor_write(handle, batch);
if (written < batch.Length) break;      // 本次没写满 → 驱动满了
```

**症状**：数据量超过两倍批量上限时，后半批被**静默丢弃**。

**检查动作**：造 3 倍批量上限的数据，断言全部送达。

## 17.4 平台守卫：把「环境问题」变成「可操作提示」

第 12 章给出了消息模板（模式 38）。这里给出**守卫的实现骨架**与它的三条纪律：

```csharp
internal static class VendorPlatformGuard
{
    private static bool _checked;

    public static void Ensure()
    {
        if (_checked) return;                                  // 纪律一：只探测一次

        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            throw new NativeCallException("Ensure", "Vendor adapter requires Windows.");

        try { _ = VendorNative.probe(); }
        catch (DllNotFoundException)     { throw BuildError("vendor.dll", "Vendor runtime", null); }
        catch (BadImageFormatException e){ throw BuildError("vendor.dll", "Vendor runtime", e); }

        _checked = true;
    }
}
```

**三条纪律**：

1. **只探测一次**（避免重复加载尝试与重复错误）；
2. **在首次使用时调用**（而不是静态构造）——太早会拖累不用它的人（第 12 章低阶 2）；
3. **区分缺库与位数不符**（两种情况的修复动作不同：一个是"去装"，一个是"去装对的那一版"）。

## 17.5 Fake 后端：让 L3 的「代码部分」可测

**注意这里的重要区分**：

> **Fake 后端不能让 L3 可测**——它只能让 L3 中**属于你的那部分代码**（收发器、适配器、编解码）可测。
> 真实驱动的行为、真实总线的时序，仍然只能靠真硬件验证。

但这一步的收益依然巨大，因为它覆盖了**最容易出错的那部分**：

| 用 Fake 能测到 | 用 Fake 测不到 |
| --- | --- |
| 结构体布局（写入/读回一致） | 驱动实际如何解释你的结构体 |
| 编解码正确性 | 总线上实际出现什么波形 |
| 分批逻辑（3 倍批量） | 驱动的真实缓冲深度 |
| 收发闭环 | 真实时序与抖动 |

**实现要点**：

```csharp
// Native/VendorNative.Fake.cs
#if FAKE
internal static class VendorNative
{
    public static unsafe int vendor_write(int handle, VendorMsg* msg) { /* 投递到配对通道 */ }
    public static unsafe int vendor_read(int handle, [Out] VendorMsg* buf, int n, int t) { /* 从队列取 */ }
    public static int probe() => 0;
}
#endif
```

**验收动作**：

```bash
# 用 FAKE 构建跑全部测试
dotnet build -c Fake
dotnet test

# 检查 Release 产物里不含假实现
# （例如搜索 FAKE 特有的类型名 / 方法名）
```

## 17.6 接入完成的判定条件

```
□ 在没装驱动的机器上：给出可读错误，且程序不崩
□ 在装了驱动的机器上：Enumerate() 能列出设备
□ 用 Fake 后端：全部测试通过
□ Release 产物：不含 Fake 代码
□ 用 3 倍批量的数据：全部送达（不静默丢弃）
□ 用假后端做「写入→读回」：字节级一致
□ 断开设备：FaultOccurred 触发，且挂起的异步接收立刻抛出
□ 恢复设备后重新打开：能继续工作
```

最后两条尤其重要——它们把第 16 章的成果（错误传播）在**真实边界**上验证了一遍。

## 17.7 练习

**练习 1**：为一个你要对接的外部依赖，写出「五步 + 验收条件」表。

**练习 2**：为它写出「边界失败诊断模板」（模式 38），并找一个同事读一遍——看他能否自己修好。

**练习 3**：列出该依赖中属于 L3 的部分，区分「你的代码」与「真实行为」，并说明各自怎么验证。

**练习 4**：写出你的「接入完成判定条件」清单（不要少于 6 条）。

## 本章小结

- 真实边界（L3）的问题**只出现在用户机器上**，所以目标不是「能跑」，而是「**失败可操作**」。
- 五步接入，**每一步都要有可判对错的验收条件**。
- 三个必须做对的编组约定：**布局对齐、`[Out]` 回写、分批只看本次返回值**。
- 每个约定都配一个**检查动作**（对照 `sizeof`、写入读回、3 倍批量）。
- 平台守卫要**只探测一次**、**在首次使用时**、**区分缺库与位数不符**。
- Fake 后端**只能让 L3 中属于你的代码可测**——这个边界要认清，不要过度自信。
- 判定条件里必须有两条「异常路径」（断开设备、恢复设备）。

## 延伸阅读

- 方法到此已经在代码世界里走完一遍。把它带到代码之外 → [第 18 章 迁移](18-transfer.md)。

---

[← 上一章：实战二 · 从「能跑」到「不崩」](16-practice-stability.md) | [返回目录](README.md) | [下一章：迁移 · 把降阶法用在代码之外 →](18-transfer.md)
