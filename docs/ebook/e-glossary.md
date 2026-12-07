# 附录 E 术语表

> 本书与 CanKit 源码中出现的关键术语速查。

## E.1 CAN 协议相关

| 术语 | 说明 |
| --- | --- |
| **CAN** | Controller Area Network，控制器局域网络 |
| **CAN 2.0 / 经典 CAN** | 载荷 ≤ 8 字节的传统 CAN |
| **CAN FD** | Flexible Data rate，载荷可达 64 字节并支持速率切换 |
| **CAN XL** | 更新的 CAN 标准（CanKit 中预留 `CanXl`） |
| **ID / 标识符** | 报文标识符，决定优先级；标准 11 位、扩展 29 位 |
| **标准帧 / 扩展帧** | 分别使用 11 位 / 29 位 ID（`FrameFlags.Ext`） |
| **RTR** | Remote Transmission Request，远程请求帧 |
| **BRS** | Bit Rate Switch，数据段速率切换（`FrameFlags.Brs`） |
| **ESI** | Error State Indicator，发送端错误状态（`FrameFlags.Esi`） |
| **DLC** | Data Length Code，数据长度编码 |
| **显性 / 隐性** | 总线的两个逻辑电平；显性覆盖隐性 |
| **仲裁** | 多节点同时发送时的优先级裁决 |
| **TEC / REC** | 发送 / 接收错误计数器 |
| **Error Active / Passive / Bus Off** | 控制器错误状态机 |
| **采样点** | 每比特内采样位置（千分比，如 875 = 87.5%） |
| **TQ / Ntq** | 时间量子 / 每比特的时间量子数 |
| **BRP / TSEG1 / TSEG2 / SJW** | 位时序参数（分频器 / 段 1 / 段 2 / 同步跳转宽度） |

## E.2 CanKit 架构相关

| 术语 | 说明 |
| --- | --- |
| **Adapter / 适配器** | 某个厂商/后端的具体实现工程 |
| **Endpoint** | `scheme://path?query#fragment` 形式的入口标识 |
| **scheme** | endpoint 的协议前缀（如 `socketcan`、`pcan`） |
| **API 层** | `CanKit.Abstractions.API.*`，面向使用者 |
| **SPI 层** | `CanKit.Abstractions.SPI.*`，面向适配器实现者 |
| **Provider** | `ICanModelProvider`，描述设备族与默认选项 |
| **Factory** | `ICanFactory`，创建设备/总线/收发器 |
| **Transceiver / 收发器** | `ITransceiver`，帧 ↔ 厂商报文编解码 |
| **Register / 注册类** | 适配器声明自身资源的类，带 `[CanRegistryEntry]` |
| **Registry / 注册表** | `CanRegistry`，统一登记与解析 |
| **Entry / 注册入口** | `ICanRegistryEntry`，一段注册逻辑 |
| **DeviceType** | 可扩展的「字符串 Id 枚举」，标识设备类型 |
| **Capability / CanFeature** | 能力模型（位标志 + 自定义键值对） |
| **Software Fallback / 软件回退** | 硬件不支持时用软件实现该功能 |
| **NativeHandle** | 底层原生句柄（不透明） |

## E.3 运行时相关

| 术语 | 说明 |
| --- | --- |
| **AsyncFramePipe** | 基于 Channel 的异步接收管道（背压核心） |
| **Backpressure / 背压** | 消费慢时对生产者的抑制机制 |
| **DropOldest** | 缓冲满时丢弃最旧元素 |
| **QueuedCanBus** | 发送队列装饰器（并发安全 + 指数回退） |
| **SoftwarePeriodicTx** | 软件周期发送实现 |
| **HwCyclic / CyclicTx** | 硬件周期发送能力 |
| **PreciseDelay** | 跨平台高精度延迟（粗睡 + 自旋） |
| **BitTimingSolver** | 位时序求解器 |
| **IBufferAllocator** | 载荷内存分配策略 |
| **FrameNeedDispose** | 该分配器创建的帧是否需要 Dispose |
| **IOwnership** | 生命周期绑定（总线释放时释放 owner） |
| **CanExceptionPolicy** | 异常分级策略 |
| **CanBusExceptionDispatcher** | 异常分派中枢 |
| **CanKitLogger** | 可插拔日志门面 |
| **Fake 后端** | `#if FAKE` 的无硬件模拟实现 |

## E.4 上层协议相关

| 术语 | 说明 |
| --- | --- |
| **ISO-TP** | ISO 15765-2，CAN 传输层（分段/重组/流控） |
| **SF / FF / CF / FC** | 单帧 / 首帧 / 连续帧 / 流控帧 |
| **PCI** | Protocol Control Information，帧前导控制信息 |
| **SN** | Sequence Number，连续帧序号（模 16） |
| **BS** | Block Size，流控块大小 |
| **STmin** | 连续帧最小间隔 |
| **FS / CTS / WT / OVFLW** | 流控状态：继续 / 等待 / 溢出 |
| **N_As/N_Ar/N_Bs/N_Br/N_Cs/N_Cr** | ISO-TP 各阶段定时参数 |
| **UDS** | ISO 14229，统一诊断服务（构建在 ISO-TP 之上） |
| **Datagram** | ISO-TP 重组后的完整消息（`IsoTpDatagram`） |

## E.5 缩写对照

| 缩写 | 全称 |
| --- | --- |
| API | Application Programming Interface |
| SPI | Service Provider Interface |
| FD | Flexible Data rate |
| DLC | Data Length Code |
| TEC/REC | Transmit/Receive Error Counter |
| BCM | Broadcast Manager（SocketCAN 的周期发送子系统） |
| PDU | Protocol Data Unit |
| CTS/WT | Clear To Send / Wait |

---

[← 附录 D 常见问题与故障排查](d-faq-troubleshooting.md) | [返回目录](README.md)
