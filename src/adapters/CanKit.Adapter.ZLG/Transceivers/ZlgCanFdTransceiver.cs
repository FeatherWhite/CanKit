using System;
using System.Buffers;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using CanKit.Abstractions.API.Can;
using CanKit.Abstractions.API.Can.Definitions;
using CanKit.Abstractions.API.Common;
using CanKit.Abstractions.API.Common.Definitions;
using CanKit.Adapter.ZLG.Definitions;
using CanKit.Adapter.ZLG.Native;
using CanKit.Adapter.ZLG.Utils;
using CanKit.Core.Definitions;

namespace CanKit.Adapter.ZLG.Transceivers
{
    public sealed class ZlgCanFdTransceiver : ITransceiver
    {
        public int Transmit(ICanBus<IBusRTOptionsConfigurator> bus,
            IEnumerable<CanFrame> frames)
        {
            unsafe
            {
                int sent = 0;
                var echo = bus.Options.WorkMode == ChannelWorkMode.Echo;
                var handle = ((ZlgCanBus)bus).Handle;
                var fdBuf = stackalloc ZLGCAN.ZCAN_TransmitFD_Data[ZLGCAN.BATCH_COUNT];
                var classicBuf = stackalloc ZLGCAN.ZCAN_Transmit_Data[ZLGCAN.BATCH_COUNT];
                int fdIndex = 0;
                int classicIndex = 0;

                void FlushFd()
                {
                    if (fdIndex > 0)
                    {
                        sent += (int)ZLGCAN.ZCAN_TransmitFD(handle, fdBuf, (uint)fdIndex);
                        fdIndex = 0;
                    }
                }

                void FlushClassic()
                {
                    if (classicIndex > 0)
                    {
                        sent += (int)ZLGCAN.ZCAN_Transmit(handle, classicBuf, (uint)classicIndex);
                        classicIndex = 0;
                    }
                }

                foreach (var f in frames)
                {
                    if (f.FrameKind is CanFrameType.Can20)
                    {
                        FlushFd();
                        if (classicIndex == ZLGCAN.BATCH_COUNT)
                            FlushClassic();
                        f.ToTransmitData(bus.Options.TxRetryPolicy, echo, classicBuf, classicIndex++);
                    }
                    else if (f.FrameKind is CanFrameType.CanFd)
                    {
                        FlushClassic();
                        if (fdIndex == ZLGCAN.BATCH_COUNT)
                            FlushFd();
                        f.ToTransmitFdData(bus.Options.TxRetryPolicy, echo, fdBuf, fdIndex++);
                    }
                }
                FlushClassic();
                FlushFd();
                return sent;
            }

        }
        public int Transmit(ICanBus<IBusRTOptionsConfigurator> bus,
            ReadOnlySpan<CanFrame> frames)
        {
            unsafe
            {
                int sent = 0;
                var echo = bus.Options.WorkMode == ChannelWorkMode.Echo;
                var handle = ((ZlgCanBus)bus).Handle;
                var fdBuf = stackalloc ZLGCAN.ZCAN_TransmitFD_Data[ZLGCAN.BATCH_COUNT];
                var classicBuf = stackalloc ZLGCAN.ZCAN_Transmit_Data[ZLGCAN.BATCH_COUNT];
                int fdIndex = 0;
                int classicIndex = 0;

                void FlushFd()
                {
                    if (fdIndex > 0)
                    {
                        sent += (int)ZLGCAN.ZCAN_TransmitFD(handle, fdBuf, (uint)fdIndex);
                        fdIndex = 0;
                    }
                }

                void FlushClassic()
                {
                    if (classicIndex > 0)
                    {
                        sent += (int)ZLGCAN.ZCAN_Transmit(handle, classicBuf, (uint)classicIndex);
                        classicIndex = 0;
                    }
                }

                foreach (var f in frames)
                {
                    if (f.FrameKind is CanFrameType.Can20)
                    {
                        FlushFd();
                        if (classicIndex == ZLGCAN.BATCH_COUNT)
                            FlushClassic();
                        f.ToTransmitData(bus.Options.TxRetryPolicy, echo, classicBuf, classicIndex++);
                    }
                    else if (f.FrameKind is CanFrameType.CanFd)
                    {
                        FlushClassic();
                        if (fdIndex == ZLGCAN.BATCH_COUNT)
                            FlushFd();
                        f.ToTransmitFdData(bus.Options.TxRetryPolicy, echo, fdBuf, fdIndex++);
                    }
                }
                FlushClassic();
                FlushFd();
                return sent;
            }
        }

        public int Transmit(ICanBus<IBusRTOptionsConfigurator> bus, in CanFrame frame)
        {
            unsafe
            {
                var echo = bus.Options.WorkMode == ChannelWorkMode.Echo;

                if (frame.FrameKind is CanFrameType.Can20)
                {
                    var transmitData = stackalloc ZLGCAN.ZCAN_Transmit_Data[1];
                    frame.ToTransmitData(bus.Options.TxRetryPolicy, echo, transmitData, 0);
                    return (int)ZLGCAN.ZCAN_Transmit(((ZlgCanBus)bus).Handle, transmitData, 1);
                }

                if (frame.FrameKind is not CanFrameType.CanFd)
                {
                    throw new InvalidOperationException("Zlg Fd transceiver requires CanFdFrame or CanClassicFrame.");
                }

                var transmitFdData = stackalloc ZLGCAN.ZCAN_TransmitFD_Data[1];
                frame.ToTransmitFdData(bus.Options.TxRetryPolicy, echo, transmitFdData, 0);
                return (int)ZLGCAN.ZCAN_TransmitFD(((ZlgCanBus)bus).Handle, transmitFdData, 1);
            }
        }

        public IEnumerable<CanReceiveData> Receive(ICanBus<IBusRTOptionsConfigurator> bus, int count = 1, int timeOut = 0)
        {
            if (count < 0) throw new ArgumentOutOfRangeException(nameof(count));
            if (count == 0) yield break;

            var handle = ((ZlgCanBus)bus).Handle;
            var fdPool = ArrayPool<ZLGCAN.ZCAN_ReceiveFD_Data>.Shared;
            var classicPool = ArrayPool<ZLGCAN.ZCAN_Receive_Data>.Shared;
            var fdBuf = fdPool.Rent(ZLGCAN.BATCH_COUNT);
            var classicBuf = classicPool.Rent(ZLGCAN.BATCH_COUNT);
            var stopWatch = Stopwatch.StartNew();
            try
            {
                while (count > 0)
                {
                    uint fdAvail = ZLGCAN.ZCAN_GetReceiveNum(handle, 1);
                    uint classicAvail = ZLGCAN.ZCAN_GetReceiveNum(handle, 0);

                    if (fdAvail == 0 && classicAvail == 0)
                    {
                        if (timeOut == 0)
                            yield break;

                        if (timeOut > 0 && stopWatch.ElapsedMilliseconds >= timeOut)
                            yield break;

                        System.Threading.Thread.Sleep(1);
                        continue;
                    }

                    uint fdRec = 0;
                    uint classicRec = 0;
                    int budget = Math.Min(count, ZLGCAN.BATCH_COUNT);

                    if (fdAvail > 0 && budget > 0)
                    {
                        uint toReadFd = (uint)Math.Min((ulong)fdAvail, (ulong)budget);
                        fdRec = ZLGCAN.ZCAN_ReceiveFD(handle, fdBuf, toReadFd, 0);
                        budget -= (int)fdRec;
                    }

                    if (classicAvail > 0 && budget > 0)
                    {
                        uint toReadClassic = (uint)Math.Min((ulong)classicAvail, (ulong)budget);
                        classicRec = ZLGCAN.ZCAN_Receive(handle, classicBuf, toReadClassic, 0);
                    }

                    if (fdRec == 0 && classicRec == 0)
                    {
                        if (timeOut == 0 || (timeOut > 0 && stopWatch.ElapsedMilliseconds >= timeOut))
                            yield break;

                        System.Threading.Thread.Sleep(1);
                        continue;
                    }

                    // Merge both queues in ascending hardware timestamp order
                    int fi = 0;
                    int ci = 0;
                    while (fi < fdRec && ci < classicRec)
                    {
                        if (fdBuf[fi].timestamp <= classicBuf[ci].timestamp)
                        {
                            yield return new CanReceiveData(fdBuf[fi].frame.FromReceiveData(bus.Options.BufferAllocator))
                            {
                                ReceiveTimestamp = TimeSpan.FromTicks((long)fdBuf[fi].timestamp * 10)
                            };
                            fi++;
                        }
                        else
                        {
                            yield return new CanReceiveData(classicBuf[ci].frame.FromReceiveData(bus.Options.BufferAllocator))
                            {
                                ReceiveTimestamp = TimeSpan.FromTicks((long)classicBuf[ci].timestamp * 10)
                            };
                            ci++;
                        }
                    }

                    while (fi < fdRec)
                    {
                        yield return new CanReceiveData(fdBuf[fi].frame.FromReceiveData(bus.Options.BufferAllocator))
                        {
                            ReceiveTimestamp = TimeSpan.FromTicks((long)fdBuf[fi].timestamp * 10)
                        };
                        fi++;
                    }

                    while (ci < classicRec)
                    {
                        yield return new CanReceiveData(classicBuf[ci].frame.FromReceiveData(bus.Options.BufferAllocator))
                        {
                            ReceiveTimestamp = TimeSpan.FromTicks((long)classicBuf[ci].timestamp * 10)
                        };
                        ci++;
                    }

                    count -= (int)(fdRec + classicRec);
                }
            }
            finally
            {
                fdPool.Return(fdBuf);
                classicPool.Return(classicBuf);
            }
        }
    }
}
