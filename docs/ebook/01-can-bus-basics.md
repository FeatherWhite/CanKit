# 第 1 章 CAN 总线基础

> 本章为全书的物理与协议底座。如果你已经熟悉 CAN，可快速略读，重点关注 `CAN FD`、`位时序` 与 `错误状态机` 三节——它们会在后续章节反复出现。

## 1.1 什么是 CAN

CAN（Controller Area Network）是一种**差分信号、多主（multi-master）、广播式**的串行总线。它的核心特性包括：

- **差分传输**：使用 CAN_H / CAN_L 两根线，抗干扰能力强，适合汽车等电磁环境恶劣的场景。
- **多主仲裁**：任意节点都可以在总线空闲时发起传输，通过「显性/隐性位」逐位仲裁解决冲突。
- **广播 + 标识符过滤**：报文没有「目的地址」，只有标识符（ID）；接收方根据 ID 决定是否接收。
- **优先级由 ID 决定**：ID 数值越小，优先级越高。
- **错误检测与自动重发**：位错误、填充错误、CRC 错误、应答错误、格式错误五大检测机制齐全。

### 1.1.1 显性位与隐性位

CAN 总线上用差分电压表示两种电平：

| 逻辑值 | 名称 | 总线状态 |
| --- | --- | --- |
| 0 | 显性（Dominant） | 有节点拉低即有效，**覆盖隐性** |
| 1 | 隐性（Recessive） | 所有节点都释放时才成立 |

仲裁的本质就是「显性覆盖隐性」：节点发送报文时边发边听，一旦发现自己发隐性却读回显性，说明有更高优先级报文在竞争，立即退出并转为接收。

## 1.2 报文帧结构

### 1.2.1 经典 CAN（CAN 2.0A/B）

一个标准数据帧（11 位 ID）结构如下：

```
| SOF | Identifier(11) | RTR | IDE | r0 | DLC(4) | Data(0..8) | CRC | ACK | EOF | IFS |
```

扩展帧（29 位 ID）则把标识符拆成 11 位 + 18 位，并在中间插入 SRR / IDE：

```
| SOF | Base ID(11) | SRR | IDE | Extended ID(18) | RTR | r1 | r0 | DLC(4) | Data | CRC | ACK | EOF | IFS |
```

关键字段：

- **SOF**：起始位（显性）。
- **Identifier**：报文标识符，同时也是优先级。
- **RTR**（Remote Transmission Request）：区分数据帧与远程请求帧。
- **IDE**（Identifier Extension）：区分标准 / 扩展帧。
- **DLC**（Data Length Code）：4 位，经典 CAN 取值 0–8，表示数据字节数。
- **CRC**：15 位循环冗余校验 + 1 位界定符。
- **ACK**：应答位，其余收到正确报文的节点拉到显性。
- **EOF**：帧结束（7 个隐性位）、IFS（帧间隔）。

### 1.2.2 CAN FD（Flexible Data rate）

CAN FD 在经典 CAN 基础上做了两项关键升级：

1. **更长的数据载荷**：DLC 可编码到 64 字节。
2. **速率切换（BRS）**：仲裁阶段用「标称速率」（Nominal Bit Rate），数据阶段可切换到更高的「数据速率」（Data Bit Rate），从而提升有效带宽。

CAN FD 帧额外引入两个标志：

- **BRS**（Bit Rate Switch）：是否切换到数据速率。
- **ESI**（Error State Indicator）：发送方是否处于错误被动状态。

DLC 与字节长度的映射（这是 CAN FD 的经典「非线性」编码）：

| DLC | 0–8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 字节 | 0–8 | 12 | 16 | 20 | 24 | 32 | 48 | 64 |

CanKit 的 `CanFrame` 精确实现了这张表，见第 5 章的 `DlcToLen` / `LenToDlc`。

## 1.3 位时序（Bit Timing）

CAN 节点必须在每一位上对总线采样，并把采样点对准位中部。一个比特被划分为若干**时间量子 TQ**（Time Quantum）：

```
     |<----------------- 1 Bit (Ntq × TQ) ----------------->|
     | SyncSeg |        TSEG1        |      TSEG2      |
        1 TQ          (波前段)             (波后段)
                                              ↑ 采样点
```

- **SyncSeg**：同步段，固定 1 TQ。
- **TSEG1**：传播段 + 相位缓冲段 1。
- **TSEG2**：相位缓冲段 2。
- **SJW**（Synchronization Jump Width）：重同步时允许的最大调整量。
- **BRP**（Baud Rate Prescaler）：分频器。

几个关键公式：

```
Ntq       = 1 + TSEG1 + TSEG2            （每比特的时间量子数）
BitRate   = f_clock / (BRP × Ntq)        （比特率）
采样点    = (1 + TSEG1) / Ntq × 100%     （Sample Point）
```

**采样点**非常重要：CAN 通常要求采样点在 75%–87.5% 之间，CAN FD 数据段往往更高。CanKit 的 `BitTimingSolver`（第 11 章）就是根据目标比特率与目标采样点反推 `BRP/TSEG1/TSEG2/SJW` 的算法。

## 1.4 错误处理与状态机

### 1.4.1 五种错误类型

CAN 控制器能检测五类错误：

1. **位错误（Bit Error）**：发出的位与回读的位不一致（仲裁段除外）。
2. **填充错误（Stuff Error）**：连续 5 个相同电平后未出现相反位。
3. **CRC 错误**：接收计算的 CRC 与报文中 CRC 不符。
4. **格式错误（Form Error）**：固定格式位（如 EOF、CRC 界定符）出现非法电平。
5. **应答错误（Ack Error）**：发送方未检测到显性 ACK。

### 1.4.2 错误计数器与状态迁移

每个节点维护两个计数器：

- **TEC**（Transmit Error Counter，发送错误计数）
- **REC**（Receive Error Counter，接收错误计数）

状态迁移规则（简化）：

```
Error Active  --(TEC 或 REC > 127)-->  Error Passive
Error Passive --(TEC > 255)-->          Bus Off
Bus Off       --(恢复序列)-->           Error Active
```

- **Error Active**：正常发送错误帧（主动错误标志，6 个连续显性位）。
- **Error Passive**：只能发被动错误标志（6 个连续隐性位），不再干扰总线。
- **Bus Off**：节点完全脱网，需复位或满足恢复条件才能重新加入。

CanKit 用 `BusState` 枚举表达这些状态，并通过 `ICanErrorInfo` 暴露错误计数、错误位置、协议违规类型等丰富信息（见第 4、12 章）。

```csharp
public enum BusState
{
    None       = 0,
    ErrActive  = 1,
    ErrWarning = 2,
    ErrPassive = 3,
    BusOff     = 4,
    Unknown    = int.MaxValue
}
```

## 1.5 从 CAN 到上层协议

CAN 只规定了数据链路层与物理层。实际工程中，人们在其上叠加了众多上层协议：

| 协议 | 用途 |
| --- | --- |
| **ISO-TP（ISO 15765-2）** | 传输层分段 / 重组，支持 > 8 字节消息（诊断 UDS 的基础） |
| **UDS（ISO 14229）** | 统一诊断服务 |
| **CANopen** | 工业设备行规（CiA 301） |
| **J1939** | 商用车网络协议 |
| **OBD-II** | 排放诊断 |

CanKit 在核心库之外，专门提供了 `CanKit.Transport.IsoTp` 与 `CanKit.Protocol.IsoTp`（第 21–22 章），示范了如何把上层协议架设在统一的 `ICanBus` 之上。

## 1.6 为什么需要一个「统一库」

一个真实项目往往要面对：

- **多硬件**：研发用 Peak，产线用周立功，整车厂要求 Vector。
- **多平台**：Windows 开发，Linux 部署（SocketCAN）。
- **多协议**：经典 CAN 与 CAN FD 并存，未来还有 CAN XL。
- **无硬件测试**：CI 环境没有真实设备。

如果每种组合都手写一遍，代码量爆炸且极易出错。CanKit 的价值就在于：**把这些差异收敛到「适配器」一层，向上暴露一致的 API，向下屏蔽厂商细节**。这正是本书接下来要剖析的架构。

## 本章小结

- CAN 是差分、多主、广播总线，优先级由 ID 决定，显性位仲裁。
- 经典 CAN 载荷 ≤ 8 字节；CAN FD 通过 BRS 提速并把载荷扩展到 64 字节。
- 位时序由 `BRP/TSEG1/TSEG2/SJW` 描述，采样点通常要求 75%–87.5%。
- 错误计数与 Error Active / Passive / Bus Off 状态机保证了网络自愈能力。
- ISO-TP、UDS、CANopen 等构建在 CAN 之上，需要统一通道抽象支撑。

## 延伸阅读

- ISO 11898-1：CAN 数据链路层与物理信令。
- ISO 11898-2：高速 CAN 物理层。
- CiA 601：CAN FD 位时序建议。
- [第 5 章 统一帧模型](05-frame-model.md)、[第 11 章 位时序求解器](11-bit-timing.md)、[第 12 章 错误处理与诊断](12-errors-diagnostics.md)。

---

[← 上一章：前言](00-preface.md) | [返回目录](README.md) | [下一章：CanKit 项目概览 →](02-project-overview.md)
