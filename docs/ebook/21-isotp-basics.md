# 第 21 章 ISO-TP 协议基础

> CAN 单帧最多 8 字节（FD 最多 64 字节），但诊断、编程、标定等场景常常需要传输几百甚至几千字节。ISO-TP（ISO 15765-2）就是解决这个问题的传输层协议。

## 21.1 为什么需要 ISO-TP

CAN 数据链路层把每帧限制在 8（或 64）字节。若上层要传一个 4096 字节的诊断请求，就必须：

1. **分段**（Segmentation）：把大消息拆成多帧发送；
2. **重组**（Reassembly）：接收方按序把多帧拼回原消息；
3. **流控**（Flow Control）：接收方告诉发送方「发多快」「我还能收多少」。

ISO-TP 正是为此设计的**传输层**协议，也是 UDS（ISO 14229）诊断的底座。

## 21.2 四种帧类型

ISO-TP 用每个 CAN 帧数据的**第一个字节的高 4 位**（PCI，Protocol Control Information）区分帧类型：

```csharp
public enum PciType : byte { SF = 0x0, FF = 0x1, CF = 0x2, FC = 0x3 }
```

| 类型 | 全称 | 用途 | PCI 高 4 位 |
| --- | --- | --- | --- |
| **SF** | Single Frame | 单帧（消息很短，一帧装得下） | 0 |
| **FF** | First Frame | 首帧（长消息的第一段） | 1 |
| **CF** | Consecutive Frame | 连续帧（长消息的后续段） | 2 |
| **FC** | Flow Control | 流控帧 | 3 |

### 21.2.1 单帧（SF）

```
| 0x0 | 长度(4位) | 数据... |
```

低 4 位是数据长度（经典 CAN 下 0–7 字节，因为 1 字节被 PCI 占用）。

### 21.2.2 首帧（FF）

```
| 0x1 | 长度高4位 | 长度低8位 | 数据... |     (经典 CAN)
| 0x1 | 0x0 | 长度(32位) | 数据... |          (CAN FD，长度超过 4095 时)
```

首帧携带**整个消息的总长度**。

### 21.2.3 连续帧（CF）

```
| 0x2 | SN(4位) | 数据... |
```

`SN`（Sequence Number）从 1 开始，按 16 取模循环（`SN_Mod = 16`）。接收方据此检测丢帧。

### 21.2.4 流控帧（FC）

```
| 0x3 | FS(4位) | BS | STmin |
```

- **FS**（Flow Status）：`CTS`（继续发）、`WT`（等待）、`OVFLW`（溢出）。

```csharp
public enum FlowStatus : byte { CTS = 0x0, WT = 0x1, OVFLW = 0x2 }
```

## 21.3 一次典型的「长消息」传输

```
发送方                              接收方
  │── FF (长度=200) ────────────────▶│
  │◀─────────────── FC (CTS, BS=8, STmin=10ms) ──│
  │── CF (SN=1) ────────────────────▶│
  │── CF (SN=2) ────────────────────▶│
  │   ...（每 8 帧后）               │
  │◀─────────────── FC (CTS, ...) ───────────────│
  │── CF (SN=...) ──────────────────▶│
  │◀── FC/或重组完成 ────────────────│
```

关键流程：

1. 发送方先发 **FF**，告知总长度；
2. 接收方回 **FC**，其中的 **BS**（Block Size）说明「每收到多少帧就再等我一次」，**STmin** 说明「两帧之间至少间隔多久」；
3. 发送方按 BS 发 **CF**，每帧 SN 递增；
4. 达到 BS 后，发送方等下一个 **FC**，如此往复直到发完。

## 21.4 流控参数（RxFcPolicy）

CanKit 用 `RxFcPolicy` 表达接收方的流控策略：

```csharp
public sealed class RxFcPolicy
{
    public int BS { get; set; } = 8;                                 // 块大小，0=无限（不必再等 FC）
    public TimeSpan STmin { get; set; } = TimeSpan.FromMilliseconds(10);  // 最小帧间隔
    public bool AllowWT { get; set; } = true;                        // 是否允许回 WT（等待）
}
```

- **BS = 0**：接收方不再发 FC，发送方可以连续发完；
- **STmin**：防止接收方缓冲溢出，也用于限流；
- **AllowWT**：接收方暂时处理不过来时可回 `WT` 让发送方等待。

## 21.5 六个定时参数

ISO-TP 定义了多个超时（`N_` 系列），CanKit 在 `IsoTpOptions` 中一一暴露：

```csharp
public class IsoTpOptions
{
    public bool CanPadding { get; set; }
    public TimeSpan? GlobalBusGuard { get; set; }

    public CanProtocolMode Protocol { get; set; }
    public TimeSpan N_As { get; set; }   // 发送方：FC 不用于 N_As；在 CanKit 中用于各阶段超时
    public TimeSpan N_Ar { get; set; }
    public TimeSpan N_Bs { get; set; }   // 发送方：等 FC 的超时
    public TimeSpan N_Br { get; set; }   // 接收方：发完 FC 到收到下一 CF 的等待
    public TimeSpan N_Cs { get; set; }   // 发送方：CF 之间
    public TimeSpan N_Cr { get; set; }   // 接收方：CF 之间

    public IsoTpEndpoint Endpoint { get; set; } = new();
}
```

（注：ISO-TP 标准中 `N_As/N_Ar` 分别指「发送/接收方等待 CAN 帧被确认」的时间，CanKit 的实现按自身调度模型使用这些字段。）

## 21.6 CAN FD 下的 ISO-TP

CAN FD 让单帧容量从 7/8 字节跃升到 63/64 字节（1 字节给 PCI），并支持最高 64 字节的整帧传输。因此：

- **SF 最大长度**：经典 CAN = 7（或含扩展地址时 6）；CAN FD = 62（含扩展地址时 61）。
- **CF 有效载荷**：经典 CAN = 7（或 6）；CAN FD = 63（或 62）。

CanKit 的 `IsoTpChannelCore` 精确计算这两个上限：

```csharp
int CalcSfMax(bool fd, bool extendAddress) => fd ? 62 : (extendAddress ? 6 : 7);
int CalcCfMax(bool fd, bool extendAddress) => (fd ? 63 : 7) - (extendAddress ? 1 : 0);
```

## 21.7 寻址格式

ISO-TP 支持多种寻址方式，`IsoTpEndpoint` 用枚举表达：

```csharp
public enum AddressingFormat { Normal, NormalFixed, Extended, Mixed }
public enum TargetType { Physical, Functional }
```

| 格式 | 说明 | 地址携带方式 |
| --- | --- | --- |
| **Normal** | 标准寻址 | 通过不同 CAN ID 区分源/目标 |
| **NormalFixed** | 固定 29 位 ID（`0x18DAxxyy`） | ID 内嵌 SA/TA |
| **Extended** | 扩展寻址 | 数据首字节携带目标地址 |
| **Mixed** | 混合寻址 | 数据首字节携带扩展地址 |

`TargetType` 区分**物理寻址**（点对点）与**功能寻址**（广播，一对多）。

## 本章小结

- ISO-TP 是 CAN 的传输层，负责大消息的分段/重组/流控。
- 四种帧型：SF、FF、CF、FC，用 PCI 高 4 位区分。
- 流控由 `FS/BS/STmin` 控制；SN 按 16 取模。
- 六个 `N_` 定时参数控制各阶段超时。
- CAN FD 把 SF/CF 容量提升到 62/63 字节。
- 寻址格式有 Normal / NormalFixed / Extended / Mixed 四种。

## 延伸阅读

- ISO 15765-2 标准。
- [第 22 章 ISO-TP 实现剖析](22-isotp-internals.md)

---

[← 上一章：Virtual 虚拟适配器](20-virtual.md) | [返回目录](README.md) | [下一章：ISO-TP 实现剖析 →](22-isotp-internals.md)
