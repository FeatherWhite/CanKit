# 第 24 章 性能与内存优化

> CAN 是典型的**高吞吐、低延迟、热路径**场景。CanKit 在 0.5.x 反复做性能改进（CHANGELOG 中大量 "Performance" 条目）。本章总结其优化手法。

## 24.1 优化哲学

CanKit 的性能策略可以概括为四条：

1. **零分配**：热路径避免堆分配（`stackalloc`、`Span`、`in`）。
2. **池化**：必须分配时，从对象池租借并归还。
3. **零拷贝**：用 `fixed` + `Unsafe.CopyBlock` 直接写原生内存。
4. **确定性背压**：宁可**受控丢帧**，不可内存无限增长。

## 24.2 CanFrame 是值类型

第 5 章提到，`CanFrame` 是 `readonly record struct`。其性能收益：

- **无堆分配**：一次创建不产生 GC 压力；
- **可内联传参**：方法签名用 `in CanFrame` / `ReadOnlySpan<CanFrame>`，避免拷贝与装箱；
- **可放数组/栈**：`CanFrame[]` 或 `Span<CanFrame>` 是连续内存。

对比：若 `CanFrame` 是引用类型，收发一帧就要分配一个对象，高频场景下 GC 会成为瓶颈。

## 24.3 IBufferAllocator：两种策略

```csharp
public interface IBufferAllocator
{
    IMemoryOwner<byte> Rent(int length, bool zeroFill = false);
    bool FrameNeedDispose { get; }
}
```

### 24.3.1 DefaultBufferAllocator（简单、无副作用）

```csharp
public sealed class DefaultBufferAllocator : IBufferAllocator
{
    public IMemoryOwner<byte> Rent(int length, bool zeroFill = false)
        => new Owner(length == 0 ? Array.Empty<byte>() : new byte[length]);

    public bool FrameNeedDispose { get; } = false;   // 释放无副作用
}
```

每次 `new byte[]`，`Dispose` 是 no-op。适合对分配不敏感的场景。

### 24.3.2 ArrayPoolBufferAllocator（池化、须归还）

```csharp
public sealed class ArrayPoolBufferAllocator : IBufferAllocator
{
    private readonly ArrayPool<byte> _pool;
    private readonly bool _clearOnReturn;

    public ArrayPoolBufferAllocator(ArrayPool<byte>? pool = null, bool clearOnReturn = false)
    {
        _pool = pool ?? ArrayPool<byte>.Shared;
        _clearOnReturn = clearOnReturn;
    }

    public IMemoryOwner<byte> Rent(int length, bool zeroFill = false)
    {
        if (length == 0) return new Owner(_pool, Array.Empty<byte>(), 0, false);
        var buffer = _pool.Rent(length);
        if (zeroFill) Array.Clear(buffer, 0, length);
        return new Owner(_pool, buffer, length, _clearOnReturn);
    }

    public bool FrameNeedDispose => true;    // 必须释放以归还池

    private sealed class Owner : IMemoryOwner<byte>
    {
        private ArrayPool<byte>? _pool;
        private byte[]? _buffer;
        // ...
        public void Dispose()
        {
            // 用 Interlocked.Exchange 保证「只归还一次」且线程安全
            var buf = Interlocked.Exchange(ref _buffer, null);
            var pool = Interlocked.Exchange(ref _pool, null);
            if (buf != null && buf.Length != 0 && pool != null)
                pool.Return(buf, _clearOnReturn);
        }
    }
}
```

`Owner.Dispose` 用 `Interlocked.Exchange` 把字段置空并取回旧值，**天然幂等且线程安全**——重复 Dispose 不会二次归还。

### 24.3.3 选择建议

| 场景 | 推荐分配器 | 是否需 Dispose |
| --- | --- | --- |
| 低频、简单 | `DefaultBufferAllocator` | 不需要 |
| 高频、吞吐敏感 | `ArrayPoolBufferAllocator` | **需要** |

选择由 `FrameNeedDispose` 统一告知，业务代码无需硬编码判断。

## 24.4 零拷贝：stackalloc + fixed + Unsafe

发送热路径的典型三段式（第 13 章）：

```csharp
var pMsg = stackalloc PcanBasicNative.TpcanMsg[1];   // 栈分配，零 GC
fixed (byte* ptr = item.Data.Span)                   // 固定托管内存
{
    Unsafe.CopyBlock(pMsg->DATA, ptr, dlc);          // 直接内存拷贝，无中间数组
    ...
    st = (PcanStatus)PcanBasicNative.CAN_Write((UInt16)ch.Handle, pMsg);
}
```

- `stackalloc`：厂商报文结构放栈上，不进堆；
- `fixed`：拿到托管 `Span` 的原生指针，避免逐元素拷贝；
- `Unsafe.CopyBlock`：字节块直接拷贝，编译器可优化为 `memcpy` 级操作。

接收侧同样用 `Unsafe.CopyBlockUnaligned` 把原生缓冲拷进池化内存。

## 24.5 背压：用 Channel 换取确定性

第 9 章的 `AsyncFramePipe` 用 `System.Threading.Channels` 的有界通道实现背压：

```csharp
var opt = new BoundedChannelOptions(capacity.Value)
{
    SingleReader = false,
    SingleWriter = false,
    FullMode = BoundedChannelFullMode.DropOldest    // 满时丢最旧
};
```

性能收益：

- `Publish` 用 `TryWrite`（**非阻塞**），后台接收循环永不被慢消费者卡住；
- 有界内存，避免「消费停摆 → 内存爆炸」；
- `DropOldest` 保留最新数据，符合 CAN 实时性语义。

## 24.6 发送侧：指数回退

`QueuedCanBus`（第 9 章）在驱动繁忙时用**指数回退**（`BackoffInitial` → `BackoffFactor` → `BackoffMax`）而非忙等，避免 CPU 空转。

## 24.7 版本中的性能改进轨迹

CHANGELOG 记录了持续的优化：

- `0.2.0`：减少所有适配器收发路径的 GC 压力；Kvaser/PCAN 接收吞吐提升。
- `0.2.1`：重写 SocketCAN 接收循环，降低负载下开销。
- `0.4.0`：重写后台异步读任务；减少若干方法参数的值拷贝。
- `0.5.0`：统一帧类型减少热路径转换；用分配器路径降低接收分配。
- `0.5.6`：注册表并发安全 + 稳定快照。

这些条目集中在「**减少分配、减少拷贝、减少锁竞争**」三件事上，正是高性能通信库的核心。

## 24.8 使用建议

```csharp
// 1) 高吞吐接收 → 设置有界缓冲
using var bus = CanBus.Open(ep, cfg =>
    cfg.Baud(500_000).SetAsyncBufferCapacity(4096));

// 2) 明确使用池化分配器（高频场景）
cfg.BufferAllocator(new ArrayPoolBufferAllocator());

// 3) 批量发送优于逐帧发送
var batch = new[] { f1, f2, f3, f4 };
bus.Transmit(batch);           // 一次系统调用处理多帧

// 4) 多线程写入 → 用队列装饰器
var q = bus.WithQueuedTx(new QueuedCanBusOptions { Capacity = 8192 });

// 5) 复用 CanFrame（值类型），不要在热路径反复构造大对象
```

## 24.9 关于 Benchmark

仓库 `samples/CanKit.Sample.Benchmark` 提供吞吐测量示例。建议在自己的硬件上测量：

- **发送吞吐**：每秒成功写入帧数；
- **接收吞吐**：每秒消费帧数；
- **丢帧率**：`AsyncFramePipe` 的 `onDropped` 统计；
- **周期发送抖动**：`SoftwarePeriodicTx.GetJitterStats()`。

## 本章小结

- CanKit 的性能哲学：零分配、池化、零拷贝、确定性背压。
- `CanFrame` 为值类型，从根本上消除热路径的帧分配。
- `IBufferAllocator` 有「简单」与「池化」两套实现，`FrameNeedDispose` 提示是否需释放。
- 发送/接收用 `stackalloc` + `fixed` + `Unsafe.CopyBlock` 实现零拷贝。
- 有界 Channel 提供受控丢帧；发送侧用指数回退。
- CHANGELOG 的优化轨迹聚焦于「减少分配/拷贝/锁竞争」。

## 延伸阅读

- [第 5 章 统一帧模型](05-frame-model.md)、[第 9 章 收发流水线与背压](09-async-pipeline.md)。
- [第 26 章 实战案例巡礼](26-practice-cases.md) —— Benchmark 示例。

---

[← 上一章：原生互操作与 Fake 后端](23-native-interop.md) | [返回目录](README.md) | [下一章：测试与质量保障 →](25-testing-quality.md)
