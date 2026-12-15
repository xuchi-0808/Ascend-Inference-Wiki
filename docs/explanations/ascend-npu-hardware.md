---
description: 结合昇腾 A2、A3 和 A5，图解大模型推理中的计算核、内存带宽、任务调度、集合通信与超节点互联。
template: illustrated.html
date: 2026-12-15
tags:
  - NPU
  - 硬件架构
  - 性能
  - 集合通信
---

# 昇腾 NPU 硬件指南——从计算核到超节点

## 1 推理中的硬件分工

在昇腾服务器上，CPU 运行推理框架，把矩阵乘法、归一化等计算任务交给 NPU（神经网络处理器）执行。通常把 CPU 一侧称为主机（Host），把 NPU 一侧称为设备（Device）。

在推理框架中，这些操作称为**算子**。Host 侧提交任务时，会告诉 NPU 执行哪段程序、从哪里读数据、把结果写到哪里。NPU 上的硬件调度器 STARS 把任务分发给相应的计算核。这里我们主要先关注两个计算单元，后续也会重复出现相关的介绍：

- **矩阵计算单元（Cube）** 做矩阵乘加。大模型中，线性层的矩阵乘法主要由它完成。
- **向量计算单元（Vector）** 可以同时处理多个元素。比如做 RMSNorm 归一化时，对一行数据求平方和、给各个元素乘上缩放系数，都可以交给 Vector。

## 2 内存容量、带宽与算力

**内存容量**表示 NPU 的内存能容纳多少数据，通常以 GB 为单位。**内存带宽**表示每秒能读写多少数据，通常以 GB/s 或 TB/s 为单位。

**计算量**表示完成一项计算任务所需的运算次数。以浮点运算为例，单位为 FLOP，一次乘加计为 2 FLOP。**算力**表示每秒能完成的运算次数，浮点算力通常以 TFLOPS 为单位。

### 2.1 推理中常见的数据格式

下表列出了推理中常见的浮点格式，其中指数位数主要影响数值范围，小数位数主要影响精度。

| 浮点格式 | 总位数 | 符号位 | 指数位 | 小数位 |
| --- | ---: | ---: | ---: | ---: |
| FP32 | 32 | 1 | 8 | 23 |
| FP16 | 16 | 1 | 5 | 10 |
| BF16 | 16 | 1 | 8 | 7 |
| FP8（E4M3） | 8 | 1 | 4 | 3 |
| FP8（E5M2） | 8 | 1 | 5 | 2 |
| FP4（E2M1） | 4 | 1 | 2 | 1 |

量化模型常用 `W4A8` 这样的写法，表示权重用 4 位，激活值用 8 位。估算模型占用的内存时，还要算上缩放因子。以 [MXFP4](https://arxiv.org/pdf/2310.10537#page=3) 为例，每组 32 个数，每个数占 4 位，共占 16 字节。加上这一组共用的 1 字节缩放因子，合计 17 字节。

华为还为昇腾 NPU 设计了 [HiFloat](https://arxiv.org/pdf/2602.12635v3#page=2) 系列浮点格式。HiF4 采用分层缩放，计入缩放因子后，每个数平均占 4.5 位。HiF8 用 8 位表示一个数，指数和小数各占的位数则随数值变化。

数据格式也影响算力。[《昇腾 950 NPU 架构白皮书》表 3-1](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=14) 列出了同一颗 950DT 在不同精度下的 Cube 峰值。以 32 个矩阵核（AIC）的配置为例，FP16 和 BF16 都是 432 TFLOPS，FP8 是 865 TFLOPS，MXFP4 是 1730 TFLOPS。

估算耗时时，要看算子实际用什么格式做乘法。如果先把 4 位权重还原成 FP16 再相乘，矩阵乘法这一步就得按 FP16 的算力来算。

## 3 从 Roofline 图看算子的性能上限

![昇腾 950DT 的 FP16 Roofline 图。绿点表示算术强度为 10 FLOP/B 时的性能上限为 40 TFLOPS。红蓝两线在 108 FLOP/B、432 TFLOPS 处相交。](../assets/ascend-npu-hardware/roofline-950dt.svg)

[Roofline 图](https://www2.eecs.berkeley.edu/Pubs/TechRpts/2008/EECS-2008-134.html)的横轴是**算术强度**，表示每传输 1 字节数据能完成多少次浮点运算。这里为简化计算，只考虑内存读取量。

先看拐点左侧的红色实线。此时，算子的理论性能上限等于 `算术强度 × 内存带宽`。即使用满了内存带宽，也无法达到 Cube 的峰值算力。这就是我们常说的**访存带宽受限（memory-bound）**。

沿着红色实线往右看，算术强度越高，性能上限也越高。到了拐点，性能上限恰好达到 Cube 的峰值算力（图中为 432 TFLOPS）。再往右，即使算术强度继续提高，性能上限也不再增长。图中的蓝色实线对应的就是**算力受限（compute-bound）**。

## 4 计算核中的数据搬运与复用

线性层一次处理多行输入时，每一行都要乘以同一个权重矩阵。如果把一块权重搬进计算核后能连续用它处理多行输入，就能少读几次内存，提高算术强度。

昇腾 A2（910B）和 A3（910C）采用[分离架构](https://www.hiascend.com/doc_center/source/en/CANNCommunityEdition/850/opdevg/Ascendcopdevg/atlas_ascendc_10_0008.html)。下图以 A2 为例，上方是 **AIC**，下方是**向量核（AIV）**。两者各有自己的标量计算单元（Scalar）和缓冲区，共享左侧的二级缓存（L2 Cache）。

![昇腾 A2 的 AIC 与 AIV，灰色实线表示数据流向，橙色虚线表示指令流向](../assets/ascend-npu-hardware/ascend-a2-core.png)

图引自[昇腾社区《Ascend C 算子开发指南》](https://www.hiascend.com/document/detail/zh/CANNCommunityEdition/latest/programug/Ascendcopdevg/docs/zh/guide/programming_guide/debug_and_tuning/performance_tuning.md)。

两类核都从图左侧的全局内存（Global Memory，GM）取数。GM 是计算核可以访问的全局地址空间，对应的物理内存是 NPU 上的高带宽内存（HBM）。图中的灰色箭头表示数据流向，箭头上的黄色标记表示负责搬运数据的单元。

- **矩阵乘法**用到的两个矩阵通常很大，得分块搬。以图中经过 L1 的路径为例，MTE2 先把矩阵块搬进 L1，MTE1 再把左右两个矩阵的分块分别送到 L0A 和 L0B。Cube 做乘加，把每轮的部分和累加到 L0C。一个输出块算完后，FixPipe 负责将 L0C 中的累加结果写回 GM。如果累加结果与输出矩阵的数据类型不同，**FixPipe 可以在搬运数据的同时完成类型转换**。
- **向量运算**的路径短一些。MTE2 把数据从 GM 搬到统一缓冲区（Unified Buffer，UB）。Vector 从 UB 取数，计算结果也放在 UB 里，最后由 MTE3 写回 GM。

前面说的权重块就可以留在 L1 里。换一批输入行时，MTE1 还能从 L1 取到这块权重，MTE2 就省了一次从 GM 到 L1 的搬运。

以左矩阵为例，如果 L0A 中只分配了一个缓冲区，那么 MTE1 就需要等 Cube 用完当前的矩阵块，才能将下一个矩阵块从 L1 搬入 L0A，否则就会覆盖正在使用的数据。

如果在 L0A 中分配两个缓冲区，Cube 使用第一个缓冲区中的数据进行计算时，MTE1 就可以同时将下一轮计算所需的数据搬入第二个缓冲区。下一轮，Cube 从第二个缓冲区取数，MTE1 则向第一个缓冲区搬运数据。

这种交替使用两个缓冲区，使数据搬运与计算能够并行执行的方式，称为**双缓冲（Double Buffer，DB）**。

将前面的计算核结构图简化一下，只保留主要的数据通路，就得到了下图。

如果矩阵乘法后面紧接着一个激活函数，Cube 的计算结果保存在 L0C 中，而 Vector 需要从 UB 中读取数据。那么，数据是如何从 L0C 传递到 UB 的呢？

![昇腾 A2、A3 的典型数据流。AIC 通过 FixPipe 写回结果，AIV 通过 MTE2 将结果读入 UB，两条路径都经过 L2。](../assets/ascend-npu-hardware/ascend-a2-a3-dataflow.svg)

本图参考昇腾社区《Ascend C 算子开发指南》中的[“典型的数据流”](https://www.hiascend.com/doc_center/source/zh/CANNCommunityEdition/850/opdevg/Ascendcopdevg/atlas_ascendc_10_0008.html#ZH-CN_TOPIC_0000002534415713__section147001014511)绘制。

**在 A2、A3 上，L0C 和 UB 之间没有直连通路**。AIC 先通过 FixPipe 把结果写回 GM，AIV 再通过 MTE2 从同一地址把结果读入 UB。图中这两条路径都经过 L2。

AIV 从 GM 读取中间结果时，并不一定需要访问图左侧的 HBM。如果此时中间结果仍然保留在 L2 中，AIV 就可以直接从 L2 中读取，这就是**缓存命中**。

L2 Cache 的命中率对算子性能也有很大影响。在实际分析 Profiling 数据时，如果一时没有头绪，也可以留意一下 L2 Cache 的命中率是否有所下降。这种情况虽然不常见，但在实际调优中确实遇到过。

## 5 A2、A3 和 A5 的芯片规格与架构

下表对比了三代 NPU 的单芯片规格，每代各选一种配置。910B 和 910C 的 FP16 总算力取自产品白皮书，Cube 和 Vector 的分项算力为近似值。950DT 选用[架构白皮书表 3-1](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=14)中的 32C64V 配置，即 32 个 AIC 和 64 个 AIV。

| 每颗物理 NPU | A2 · 910B | A3 · 910C | A5 · 950DT |
| --- | ---: | ---: | ---: |
| AIC / AIV 数量 | [24 / 48](https://arxiv.org/pdf/2604.03298#page=3) | [48 / 96](https://arxiv.org/pdf/2506.12708v2#page=11) | [32 / 64](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=13) |
| FP16 总峰值 | [376 TFLOPS](https://e-file.huawei.com/marketingcloud/pep/asset/20000001/Material/b0b253c4d5da4e05ba80a39e3dc65fd2/M3T1A669N1268492946326892689/Atlas%20800T%20A2%20%E8%AE%AD%E7%BB%83%E6%9C%8D%E5%8A%A1%E5%99%A8%20%E6%8A%80%E6%9C%AF%E7%99%BD%E7%9A%AE%E4%B9%A6%2016.pdf#page=45) | [752 TFLOPS](https://e-file.huawei.com/marketingcloud/pep/asset/20000001/Material/90b631ded60d42b09bedfc9b790f355b/M3T1A669N1268493243019300870/Atlas%20800T%20A3%20%E8%B6%85%E8%8A%82%E7%82%B9%20%E6%8A%80%E6%9C%AF%E7%99%BD%E7%9A%AE%E4%B9%A6%2007.pdf#page=66) | [486 TFLOPS](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=13) |
| FP16 Cube 峰值 | 约 354 TFLOPS | 约 708 TFLOPS | 432 TFLOPS |
| FP16 Vector 峰值 | 约 22 TFLOPS | 约 44 TFLOPS | 54 TFLOPS |
| 内存容量 | 64 GB | 128 GB | 96 GB |
| 内存带宽 | 1.6 TB/s | 3.2 TB/s | 4 TB/s |

表中这款 910C 的 FP16 算力常写作 **752T**，指的是 Cube 和 Vector 的峰值之和（708 + 44）。如果只用 Cube 做 FP16 矩阵乘法，算力上限约为 **708 TFLOPS**。

对比前两列，910C 的核数、算力、内存容量和带宽恰好都是 910B 的两倍。对照下面两张芯片结构图，就能看出原因。

### 5.1 A2（910B）

![910B 通过片内环形总线连接计算核、L2、AI CPU、STARS 和对外接口](../assets/ascend-npu-hardware/ascend-910b.svg)

图中央的环形总线（Ring Bus）连接芯片内部的各个模块。往下看有两个对外接口，PCIe 连到服务器的 Host CPU，HCCS 连到其他 NPU。八卡 A2 服务器里，8 颗 NPU 就是通过 HCCS 两两直连的。

图里有两处标着 CPU。下方的 Host CPU 运行推理框架，右上角的 **AI CPU** 则在 NPU 内部，可以分担 Host CPU 的一部分工作。

比如调优 Attention 算子时，常会听到 **Tiling 下沉**。大矩阵要分块计算，每块取多大、分给哪些核来算，需要根据输入形状和核内缓冲区的大小来确定。制定分块方案的过程叫作 Tiling。把这部分工作从 Host CPU 移到 AI CPU 上做，就是这里说的下沉。矩阵乘法本身仍由 Cube 完成。

### 5.2 A3（910C）

A2 的 910B 只有一块计算裸片（Die），A3 的 910C 则把两块封装在了一起。下图中，左右两个 Die 各有一条环形总线。每个 Die 都有 24 个 AIC 和 48 个 AIV，和一颗 910B 一样。

![910C 的两个计算 Die 通过 SIO 相连，每侧各有 24 个 AIC 和 48 个 AIV](../assets/ascend-npu-hardware/ascend-910c.svg)

按 [CloudMatrix384 论文图 3](https://arxiv.org/pdf/2506.12708v2#page=11) 给出的规格，每个 Die 都连着 64 GB 的本地内存（HBM），带宽为 1.6 TB/s。两个 Die 同时读取各自的本地数据时，合计带宽上限就是表中的 **3.2 TB/s**。

两个 Die 通过 **SIO** 互联，单向带宽最高可达 [270 GB/s](https://arxiv.org/pdf/2506.12708v2#page=11)。在一颗 910C 内做两路张量并行（局部 TP2）时，两个 Rank 分别运行在两个 Die 上，组内通信可以走 SIO。

### 5.3 A5（950DT）

和 910C 一样，950DT 也封装了两个计算 Die。不过在推理框架里，910C 的[两个 Die 各有一个 Device ID](https://www.hiascend.com/doc_center/source/zh/canncommercial/900/API/hcclug/hcclug_000066.html)，而[整颗 950DT 只对应一个 Device ID](https://docs.vllm.ai/projects/ascend/zh-cn/main/tutorials/models/GLM5.3-Flash.html#4)。

因此，推理框架无法在单颗 950DT 上按 Die 做局部 TP2。两个 Die 上的计算核由芯片内部的 [STARS](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=28) 统一调度。

![昇腾 950DT 的两个 AI Die 通过 D2D 互联，每个 AI Die 上下各连接一个内存模块，外侧连接一个 IO Die](../assets/ascend-npu-hardware/ascend-950.svg)

上图参考《昇腾 950 NPU 架构白皮书》[图 3-1](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=12) 绘制。中间是两个计算 Die（AI Die），两侧是负责对外通信的 IO Die。图中的 D2D（Die-to-Die）表示 Die 之间的互联。

每个 AI Die 直连两个内存模块。950DT 采用**统一内存架构（UMA）**，四个内存模块共用一个地址空间。以上表的配置为例，算子无论在哪个 AI Die 上运行，都能访问全部 96 GB 内存。

两个 AI Die 各有自己的 L2 缓存，也能[访问对方的 L2](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=26)，缓存一致性由硬件维护。

在 AI Die 内部，1 个 AIC 和 2 个 AIV 组成一个 AI Core，这种组合简称 **1C2V**。前面说的 32C64V，就是整颗芯片上有 32 个这样的 AI Core。

这一代的 Cube 新增了对 HiF8、MXFP8、MXFP4 等低精度格式的支持。AIV 在原有的 SIMD（单指令多数据）基础上增加了 SIMT（单指令多线程）模式。遇到分支较多或访存不规则的算子，用 SIMT 写起来更灵活。

![950DT 的一个 AI Core。FixPipe 将 L0C 中的矩阵块按行平分，分别写入两个 AIV 各自的 256 KB UB](../assets/ascend-npu-hardware/ascend-950dt-ai-core.svg)

本图参考白皮书[图 4-1](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=17)、[图 4-9](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=25) 和 Ascend C 的 [FixPipe 双目标模式](https://asc.gitcode.com/api/SIMD-API/basic_api/cube_compute_ISASI/cube_store_key_features/L0C_to_UB_dual_target_mode.html) 绘制。

图中的两个 AIV 各有一块 256 KB 的 UB。[白皮书表 4-2](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=25) 里写的 512 KB 是两块 UB 的总容量。给单个 AIV 做分块时，能用的 UB 最多只有 **256 KB**。

前面讲过，在 A2、A3 上，矩阵乘法的结果要先写回 GM，再由 AIV 读入 UB 做激活。沿着图右侧的蓝线看，**950DT 在同一个 AI Core 内增加了一条直连通路，FixPipe 可以把 L0C 中的结果直接写入 AIV 的 UB**。

我们举个例子，看看这条直连通路能省去哪些数据搬运。

假设矩阵乘法的结果只用于后续的 SiLU 激活。我们可以把这两步融合成一个算子，由 Cube 负责矩阵乘法，Vector 负责激活。这就是一种 **CV 融合**。

如上图所示，Cube 每算出一个矩阵块，FixPipe 就将其按行分成两半，分别写入两个 AIV 的 UB。由于 SiLU 是逐元素计算的，两个 AIV 各自对收到的那一半数据做激活，再将激活后的结果写回 GM。

相比 A2、A3 上的做法，这条直连通路省去了中间结果的**一次 GM 写入和一次 GM 读取**。

### 5.4 三代 NPU 的 L2 缓存回填粒度

L2 以**缓存行（Cache Line）**为单位管理数据，每条缓存行对应一段连续的内存。算子读取数据时，如果没有命中 L2，硬件就会从 HBM 取回数据填入 L2，这个过程叫作**回填**。

在 A2、A3 上，L2 按[整条缓存行](https://asc.gitcode.com/guide/programming_guide/advanced_programming/memory_model/cache_coherence.html)回填，一次取回 512 B。A5 的缓存行仍然是 512 B，但每条缓存行分成了 [4 个扇区（Sector）](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=26)，每个扇区都可以单独回填。这样，**最小回填粒度就从 512 B 降到了 128 B**。

以 Gather 算子为例。假设表中每行有 64 个 FP16 元素，占 128 B，行首地址按 128 B 对齐。下图中，Gather 按索引读取的这一行正好落在第 2 个扇区（Sector 1），读取时没有命中 L2。

![Gather 只需要缓存行内偏移 128～255 B 的数据。A2、A3 按整行回填 512 B，其中 25% 有效。A5 只回填所需的 128 B，全部有效。](../assets/ascend-npu-hardware/ascend-l2-refill.svg)

这次回填，A5 只需从 HBM 读取 128 B，比 A2、A3 少读 384 B，回填数据量减少了 75%。

当 Gather 的索引很分散，每条缓存行只用到一个扇区时，这项优化尤其有用。如果一条缓存行里的 4 个扇区都会用到，两种方式最终都要读满 512 B。

## 6 任务调度器 STARS

在 910B 和 950 的架构图里，都能看到 STARS（System Task and Resource Scheduler）。把 950 上的 STARS 放大看，上面是一排任务队列，下面连着计算核、数据搬运单元和通信单元。

![昇腾 950 的 STARS 2.0 从队列取出任务，分发给 AIV、AIC、SDMA、CCU 等单元](../assets/ascend-npu-hardware/ascend-950-stars.svg)

本图参考《昇腾 950 NPU 架构白皮书》[图 4-11](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=27) 绘制。

Host 侧把任务提交到任务流（Stream）中。同一条流上的任务按顺序执行，不同流上的任务可以并发执行。STARS 会从各条流中预取任务，等任务的依赖条件满足、所需的执行单元可用时，再把任务分发出去。

在 A5 上，[STARS 2.0](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=28) 与 AIC、AIV 之间有一条专用的高速控制总线（HSCB），如图左下方所示。STARS 可以通过这条总线向多个计算核广播调度指令，无需与访存请求争用片上网络（NoC）。**STARS 调度 AIC 和 AIV 的开销由此降到了纳秒级。**

相比 A2、A3，A5 还多了图中右下方的集合通信加速单元（CCU）。STARS 2.0 最多可以并发调度 32 个 CCU 任务。在多卡推理中，CCU 执行通信任务的同时，AIC 和 AIV 可以继续执行不依赖这次通信结果的计算任务。

## 7 HCCL 的任务展开与通信引擎

多卡推理时，线性层的矩阵乘法可以分给多张卡来算。比如沿输入特征维度切分，每张卡只算出每个输出元素的一部分。把各卡算出的部分和逐项相加，叫作**求和规约**。做一次 **AllReduce 求和**，所有参与计算的卡都能拿到规约后的完整结果。

在昇腾上，这类操作由集合通信库 **HCCL** 提供。框架只调用了一次 AllReduce，实际执行时却要安排多次数据搬运、卡间同步和求和。把通信算法拆成这些具体步骤的过程叫作**任务展开**。

调优时常见的环境变量 [`HCCL_OP_EXPANSION_MODE`](https://raw.gitcode.com/cann/hccl/raw/v9.2.2/docs/zh/user_guide/hccl_env/HCCL_OP_EXPANSION_MODE.md) 就用来选择展开模式。下表列出 HCCL 的四种[通信引擎](https://www.hiascend.com/doc_center/source/zh/CANNCommunityEdition/910beta1/programug/commopdev/hcclopdev_000005.html)。其中 TS 是任务调度器（Task Scheduler）的简称。具体能选哪些模式，还取决于硬件型号、CANN 版本和通信算子。

| 通信引擎          | 谁来组织和执行通信                                     | 对推理的影响                                 |
| ------------- | --------------------------------------------- | -------------------------------------- |
| Host CPU + TS | Host CPU 逐项提交搬运、同步等任务，NPU 上的调度器分发任务           | 不占用计算核，任务多时 Host 侧的下发开销也大              |
| AI CPU + TS   | Host 侧先提交一个在 AI CPU 上运行的程序，由 AI CPU 展开并提交后续任务 | 减少 Host 侧的下发次数，小消息对 AI CPU 的启动和展开开销更敏感 |
| AIV           | 在 AIV 上执行通信程序，搬运数据并完成所需的计算                    | 可以降低通信时延，也会和其他算子**争用** AIV             |
| CCU           | 专用的集合通信加速单元执行通信指令                             | 可减少通信对计算核和内存带宽的占用                      |

### 7.1 A5 上的 CCU 规约与模式选择

在 A3 上用 AIV 执行 AllReduce 求和时，AIV 要把各卡的部分和逐项相加。到了 A5，这一步也可以交给 CCU（Collective Communication Unit）内置的规约单元。CCU 还有一块片上暂存区（Memory Slice，简称 MS），可以保存累加过程中的部分和。

![昇腾 950 的 CCU 架构，以及 AIV 和 CCU MS 模式下两种求和规约的数据路径](../assets/ascend-npu-hardware/ascend-950-ccu.svg)

上半部分参考《昇腾 950 NPU 架构白皮书》[图 4-14](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=33) 绘制。下半部分以单机内的 AllReduce 为例，对比了两种保存部分和的方式。

假设各卡的数据分批到达。在图中的 AIV 实现里，部分和保存在 HBM 中。每收到一批新数据，AIV 都要从 HBM 读出上一次的部分和，累加后再写回。

在 `CCU_MS` 模式下，其他卡的数据可以直接搬到 CCU 的片上暂存区。规约单元把部分和留在这里，等这一块数据全部加完，再把结果写回 HBM。

在 950DT 上也可以用 `HCCL_OP_EXPANSION_MODE` 选择 CCU。按 [HCCL 9.2.2 的说明](https://raw.gitcode.com/cann/hccl/raw/v9.2.2/docs/zh/user_guide/hccl_env/HCCL_OP_EXPANSION_MODE.md)，950DT 默认使用 `AICPU_TS`，由 AI CPU 展开任务，STARS 负责调度。如果框架为某个通信域单独指定了展开模式，则优先使用该配置。

在这个版本中，图里的 `CCU_MS` 仅支持单机通信。另一种模式 `CCU_SCHED` 由 CCU 调度卡间传输，数据不经过片上暂存区。CCU 资源不足时，两种模式都可能回退到 AI CPU。

vLLM Ascend 给出了在 950DT 上部署 Kimi K3 的两种示例。Prefill 和 Decode [混合部署](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/docs/source/tutorials/models/Kimi-K3.md#L180)时不设置这个变量，[分开部署](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/docs/source/tutorials/models/Kimi-K3.md#L711)时两侧都设置了 `HCCL_OP_EXPANSION_MODE=CCU_SCHED`。

## 8 多卡互联

### 8.1 A2 服务器的八卡直连与跨机通信

以 [Atlas 800I A2](https://e.huawei.com/cn/products/computing/ascend/atlas-800i-a2) 的全互联（Full Mesh）机型为例，机内的 8 颗 NPU 通过 HCCS 两两直连，共有 `8 × 7 ÷ 2 = 28` 条链路。用这 8 张卡做 AllReduce，部分和可以全部通过 HCCS 传输。如果两台服务器各用 4 张卡，两边还得通过 RoCE 网络交换部分和。

![两台 A2 服务器各有 8 颗 NPU，机内通过 HCCS 两两直连，跨机通过 8 个 200 Gb/s 网口接入 RoCE 网络](../assets/ascend-npu-hardware/ascend-a2-interconnect.svg)

图中服务器 A 的 NPU 0 和 NPU 1 之间只有一条直连链路。按[每条链路双向合计 56 GB/s](https://hlpp-conference.github.io/hlpp-2025/assets/slides/technical/ts3_3_symtensor.pdf#page=9)、收发对称计算，NPU 0 沿这条链路向 NPU 1 发送数据时，单向带宽上限是 **28 GB/s**。

如果 NPU 0 同时向另外 7 颗 NPU 发送数据，7 条链路的单向带宽合计可达 `7 × 28 = 196 GB/s`。再算上接收方向，就是单卡双向带宽 **392 GB/s**。

跨机时，数据通过支持 RoCE 的以太网口传输。每个网口的速率是 200 Gb/s，折合单向 25 GB/s。整台服务器的 8 个网口同时发送，理论上限是 **200 GB/s**，和机内一颗 NPU 的 196 GB/s 相近。

### 8.2 A3 超节点的两级 HCCS 交换网络

到了 A3，HCCS 的互联范围从一台服务器扩展到了整个**超节点**。以 CloudMatrix384 为例，48 个计算节点各有 8 颗 910C，这 384 颗 NPU 通过[两级 HCCS 交换网络](https://www.hiascend.com/doc_center/source/zh/mindcluster/70rc1/clustersched/dlug/dl_affinity_0007.html)互联。

华为云将 910C 与 HCCS 的组合称为[**灵衢 1.0**](https://support.huaweicloud.com/resmgmt-modelarts/resmgmt-a5_0002.html)。这一代灵衢总线（Unified Bus，简称 UB）采用 [HCCS 协议](https://support.huaweicloud.com/develop-modelarts/develop-modelarts-14191.html)，两级交换都由 [1520 交换芯片](https://support.huaweicloud.com/resmgmt-modelarts/usermanual-server-0037.html)完成。

![CloudMatrix384 的 48 个计算节点通过 HCCS-L2 互联，每个节点内的 8 颗 910C 和 4 颗 Host CPU 接入 7 颗一级 1520 交换芯片](../assets/ascend-npu-hardware/ascend-a3-cloudmatrix384.svg)

上图参考 CloudMatrix384 论文的[图 4](https://arxiv.org/pdf/2506.12708v2#page=12)和[图 5](https://arxiv.org/pdf/2506.12708v2#page=13)绘制。论文把这两级交换芯片都标为 UB Switch。这里的 UB 指灵衢总线，前面介绍 AIV 时的 UB 则指统一缓冲区（Unified Buffer）。

同一节点内，两颗 910C 之间的数据只经过本节点的一级交换芯片（HCCS-L1）。跨节点时，两端的一级交换芯片要通过二级交换芯片（HCCS-L2）互联，数据一共经过三次交换（L1 → L2 → L1）。

这两条路径的性能差多少？[论文表 1](https://arxiv.org/pdf/2506.12708v2#page=9) 测量了**单个计算 Die** 从另一颗 910C 读取数据的带宽和时延。

| 读取指标 | 同一节点内 | 同一超节点内跨节点 |
| --- | ---: | ---: |
| 单向读取带宽 | 167 GB/s | 164 GB/s |
| 读取 512 B 的时延 | 1.2 μs | 1.9 μs |

在同一超节点内，跨节点读取的带宽只下降了约 2%，但读一次 512 B 要多等 0.7 μs。如果下一次读取依赖上一次的结果，这些等待时间就会逐次累积。

位于不同超节点的 NPU 之间可以通过独立的 [RoCE 网络](https://arxiv.org/pdf/2506.12708v2#page=10)通信。

### 8.3 A5 超节点的刀片内直连与跨刀片交换

A5 采用[**灵衢 2.0**](https://support.huaweicloud.com/resmgmt-modelarts/resmgmt-a5_0002.html)，昇腾 950 系列 NPU 之间使用 [UB 2.0 协议](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=29)通信。

在 Atlas 950 SuperPoD 液冷超节点里，8 颗 950DT 装在一块计算刀片上，8 块刀片装在同一个计算柜里，共 64 颗 NPU。[昇腾官网列出的 1024 卡配置](https://www.hiascend.com/zh/hardware/cluster)包含 16 个计算柜和 4 个灵衢互联柜。

同样是 8 颗 NPU，A3 节点内的 910C 通过交换芯片互联，A5 刀片内的 950DT 则通过 UB 两两直连。刀片之间通过[多级交换网络（Clos）](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=36)互联。

![两个计算柜各有 8 块计算刀片，分别接入柜内的 L1。两柜的 L1 都连接到上方的两台 L2 交换设备。右侧放大计算柜 B 的 8 号刀片，展示 8 颗 950DT 之间的直连链路](../assets/ascend-npu-hardware/ascend-950-superpod.svg)

同一计算柜内，两块计算刀片之间的数据只需经过柜内的灵衢互联刀片（L1）。从计算柜 A 发往计算柜 B 时，数据先经过 A 柜的 L1，再由灵衢互联柜里的 L2 交换设备转发到 B 柜的 L1，最后送达目标刀片。

左图参考[华为云的多柜组网图](https://support.huaweicloud.com/resmgmt-modelarts/resmgmt-a5_0003.html)绘制，仅展示两个计算柜之间的部分链路。右图参考 [vLLM Ascend 团队公布的单柜拓扑（图 10）](https://vllm.ai/blog/2026-12-14-atlas-950-superpod-deepseek-v41-flash#unifiedbus-inside-a-64-npu-cabinet)绘制。

同一颗 950DT，为什么[白皮书](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf#page=15)给出的双向互联带宽是 **2016 GB/s**，而[超节点产品规格](https://www.hiascend.com/zh/hardware/cluster)里写的是 **1.68 TB/s**？

![950DT 的 18 个 UB 端口中，7 个用于刀片内直连，8 个接入交换网络。这 15 个端口的双向带宽合计为 1680 GB/s](../assets/ascend-npu-hardware/ascend-950dt-ub-ports.svg)

白皮书统计的是芯片的全部 18 个 UB 端口，每个端口单向最高 56 GB/s，双向合计 112 GB/s。超节点的产品规格只统计[用于卡间互联的 15 个端口](https://vllm.ai/blog/2026-12-14-atlas-950-superpod-deepseek-v41-flash#unifiedbus-inside-a-64-npu-cabinet)，其中 7 个用于刀片内直连，8 个接入交换网络。双向带宽合计 `15 × 112 = 1680 GB/s`，也就是 **1.68 TB/s**。

一颗 NPU 向其他刀片发送数据时，用的是接入交换网络的这 8 个端口。它们在芯片侧的单向发送带宽合计最高为 `8 × 56 = 448 GB/s`。跨柜时，实际速率还受光模块限制。

### 8.4 三代 NPU 的双向互联带宽

| 机型 | 8 颗 NPU 如何互联 | 如何连接更多 NPU | 每颗物理 NPU 的双向互联带宽 |
| --- | --- | --- | ---: |
| A2 · Atlas 800I A2 | 机内 HCCS 直连 | 跨机走 RoCE | 392 GB/s |
| A3 · CloudMatrix384（灵衢 1.0） | 节点内一级 HCCS 交换 | 超节点内跨节点走两级 HCCS 交换 | 784 GB/s |
| A5 · Atlas 950 SuperPoD（灵衢 2.0） | 刀片内 UB 直连 | 超节点内跨刀片走 UB 交换 | 1680 GB/s |

A2 的 392 GB/s 已经包含收发两个方向。[CloudMatrix384 论文图 4](https://arxiv.org/pdf/2506.12708v2#page=12) 中每颗 910C 的 392 GB/s 是**单向**带宽，换算成双向就是 `392 × 2 = 784 GB/s`。

### 8.5 补充案例：专家并行时，数据要发到哪些卡上

在混合专家模型（MoE）中，把不同的专家部署到多张卡上，称为**专家并行（EP）**。路由器为每个 token 选好专家后，框架要把这个 token 的激活值发给相应的专家，算完再把结果收回来。

用 **AllToAll** 时，选中的专家在哪几张卡上，激活值就发到哪几张卡。用 **AllGather** 时，每张卡先收齐组内所有 token 的激活值，再挑出本地专家需要的部分。A2 的跨机带宽本来就有限，为什么 vLLM Ascend 有时还会[选用 AllGather](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/tests/ut/core/test_ascend_forward_context.py#L340-L356)？

假设前面两台 A2 服务器 A 和 B 的 16 张卡组成一个 EP 组（EP16）。现在，A 的 0 号卡要把一个 token 分给 8 个专家。两台服务器各有 4 个专家被选中，恰好分布在各自的 1～4 号卡上。只看分发这一步，从 A 到 B 要传几份激活值？

- **AllToAll** 会[为每个选中的专家准备一份激活值](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/vllm_ascend/ops/fused_moe/token_dispatcher.py#L653-L734)。其中 4 份在 A 内部通过 HCCS 分发，另外 **4 份**通过 RoCE 发往 B。
- **AllGather** 可以采用 [HCCL 的 Pipeline 算法](https://raw.gitcode.com/cann/hccl/raw/v9.2.2/docs/zh/user_guide/coll_algo_intro/Pipeline.md)。A 的 0 号卡只需通过 RoCE 把 **1 份**激活值发到 B 的 0 号卡。两台服务器的 0 号卡各自通过 HCCS 把数据分给本机其余 7 张卡。

在这个例子里，AllGather 把数据分给了 15 张卡，比 AllToAll 多了 7 张。按相同的传输精度计算，**经过 RoCE 的激活值数据量却只有 AllToAll 的四分之一**。如果一批 token 大多要发往对端的多张卡，而瓶颈又在 RoCE 上，多用一些机内带宽就可能缩短分发时间。

换到 A3，每个 Die 运行一个 Rank，单个计算节点里的 8 颗 910C 就能组成 EP16。即使扩展到多个节点，同一超节点内的通信也能走 HCCS。两种方式都不需要占用 RoCE 带宽，这时 [AllToAll](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/tests/ut/core/test_ascend_forward_context.py#L432-L451) 按需分发的优势就更明显了。假设选中的 8 个专家分别在另外 8 个 Rank 上，AllToAll 只需把激活值发给这 8 个 Rank，AllGather 则要发给其余 15 个。

上面算的是一个 token 的流量，vLLM Ascend 实际上[按批次选择通信方式](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/vllm_ascend/ascend_forward_context.py#L366-L519)。以 A5 为例，在 AllGather 和 AllToAll 之间做选择时，框架会比较 EP 组的 Rank 数和每个 token 选中的专家数。同样是选 8 个专家，EP8 会选 AllGather，扩到 EP16 就会选 AllToAll。

## References

- Microscaling Data Formats for Deep Learning. arXiv:2310.10537. [PDF](https://arxiv.org/pdf/2310.10537).
- Unleashing Low-Bit Inference on Ascend NPUs: A Comprehensive Evaluation of HiFloat Formats. arXiv:2602.12635v3. [PDF](https://arxiv.org/pdf/2602.12635v3).
- 《昇腾 950 NPU 架构白皮书》. Huawei, 2026. [PDF](https://public-download.obs.cn-east-2.myhuaweicloud.com/ascend/%E6%98%87%E8%85%BE950%20NPU%E6%9E%B6%E6%9E%84%E7%99%BD%E7%9A%AE%E4%B9%A6.pdf).
- Roofline: An Insightful Visual Performance Model for Floating-Point Programs and Multicore Architectures. UC Berkeley EECS-2008-134, 2008. [Report](https://www2.eecs.berkeley.edu/Pubs/TechRpts/2008/EECS-2008-134.html).
- 《Ascend C 算子开发指南》 (CANN 8.5.0, English Edition). Huawei. [Doc](https://www.hiascend.com/doc_center/source/en/CANNCommunityEdition/850/opdevg/Ascendcopdevg/atlas_ascendc_10_0008.html).
- 《Ascend C 算子开发指南》 (Latest Edition: Performance Tuning). Huawei. [Doc](https://www.hiascend.com/document/detail/zh/CANNCommunityEdition/latest/programug/Ascendcopdevg/docs/zh/guide/programming_guide/debug_and_tuning/performance_tuning.md).
- 《Ascend C 算子开发指南》 (CANN 8.5.0, Chinese Edition). Huawei. [Doc](https://www.hiascend.com/doc_center/source/zh/CANNCommunityEdition/850/opdevg/Ascendcopdevg/atlas_ascendc_10_0008.html).
- ENEC: A Lossless AI Model Compression Method Enabling Fast Inference on Ascend NPUs. arXiv:2604.03298. [PDF](https://arxiv.org/pdf/2604.03298).
- Serving Large Language Models on Huawei CloudMatrix384. arXiv:2506.12708v2. [PDF](https://arxiv.org/pdf/2506.12708v2).
- 《Atlas 800T A2 训练服务器技术白皮书》 (文档版本 16, 表 5-1). Huawei, 2026. [PDF](https://e-file.huawei.com/marketingcloud/pep/asset/20000001/Material/b0b253c4d5da4e05ba80a39e3dc65fd2/M3T1A669N1268492946326892689/Atlas%20800T%20A2%20%E8%AE%AD%E7%BB%83%E6%9C%8D%E5%8A%A1%E5%99%A8%20%E6%8A%80%E6%9C%AF%E7%99%BD%E7%9A%AE%E4%B9%A6%2016.pdf).
- 《Atlas 800T A3 超节点技术白皮书》 (文档版本 07, 表 7-1). Huawei, 2026. [PDF](https://e-file.huawei.com/marketingcloud/pep/asset/20000001/Material/90b631ded60d42b09bedfc9b790f355b/M3T1A669N1268493243019300870/Atlas%20800T%20A3%20%E8%B6%85%E8%8A%82%E7%82%B9%20%E6%8A%80%E6%9C%AF%E7%99%BD%E7%9A%AE%E4%B9%A6%2007.pdf).
- 《rank table 配置资源信息（Atlas A3 训练/推理系列产品）》 (CANN 9.0.0). Huawei. [Doc](https://www.hiascend.com/doc_center/source/zh/canncommercial/900/API/hcclug/hcclug_000066.html).
- vLLM Ascend《GLM-5.3-Flash》部署教程. [Doc](https://docs.vllm.ai/projects/ascend/zh-cn/main/tutorials/models/GLM5.3-Flash.html).
- 《L0C 到 UB 双目标模式》. Ascend C API, Huawei. [Doc](https://asc.gitcode.com/api/SIMD-API/basic_api/cube_compute_ISASI/cube_store_key_features/L0C_to_UB_dual_target_mode.html).
- 《Cache 一致性》. Ascend C Programming Guide, Huawei. [Doc](https://asc.gitcode.com/guide/programming_guide/advanced_programming/memory_model/cache_coherence.html).
- 《HCCL_OP_EXPANSION_MODE》. HCCL 9.2.2, Huawei. [Doc](https://raw.gitcode.com/cann/hccl/raw/v9.2.2/docs/zh/user_guide/hccl_env/HCCL_OP_EXPANSION_MODE.md).
- 《通信引擎》. CANN 9.1.0 beta1, Huawei. [Doc](https://www.hiascend.com/doc_center/source/zh/CANNCommunityEdition/910beta1/programug/commopdev/hcclopdev_000005.html).
- vLLM Ascend《Kimi-K3》教程. [GitHub](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/docs/source/tutorials/models/Kimi-K3.md).
- Atlas 800I A2 推理服务器. Huawei. [Product page](https://e.huawei.com/cn/products/computing/ascend/atlas-800i-a2).
- SymTensor. HLPP 2025 Technical Talk. [PDF](https://hlpp-conference.github.io/hlpp-2025/assets/slides/technical/ts3_3_symtensor.pdf).
- 《Atlas 900 A3 SuperPoD 超节点》 (MindCluster 7.0 RC1). Huawei. [Doc](https://www.hiascend.com/doc_center/source/zh/mindcluster/70rc1/clustersched/dlug/dl_affinity_0007.html).
- 华为云 ModelArts《A5 超节点介绍》. [Doc](https://support.huaweicloud.com/resmgmt-modelarts/resmgmt-a5_0002.html).
- 华为云 ModelArts《算子重执行》. [Doc](https://support.huaweicloud.com/develop-modelarts/develop-modelarts-14191.html).
- 华为云 ModelArts《开启超节点 HCCL 通信算子级重执行机制》. [Doc](https://support.huaweicloud.com/resmgmt-modelarts/usermanual-server-0037.html).
- Atlas 950 SuperPoD 液冷超节点. Huawei. [Product page](https://www.hiascend.com/zh/hardware/cluster).
- 华为云 ModelArts《A5 的组网拓扑》. [Doc](https://support.huaweicloud.com/resmgmt-modelarts/resmgmt-a5_0003.html).
- Serving DeepSeek-V4.1-Flash on Atlas 950 SuperPoD with vLLM Ascend. vLLM Blog, 2026-12-14. [Blog](https://vllm.ai/blog/2026-12-14-atlas-950-superpod-deepseek-v41-flash).
- vLLM Ascend: `tests/ut/core/test_ascend_forward_context.py`, commit 73b3bc2. [GitHub](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/tests/ut/core/test_ascend_forward_context.py).
- vLLM Ascend: `vllm_ascend/ops/fused_moe/token_dispatcher.py`, commit 73b3bc2. [GitHub](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/vllm_ascend/ops/fused_moe/token_dispatcher.py).
- 《Pipeline 算法》. HCCL 9.2.2, Huawei. [Doc](https://raw.gitcode.com/cann/hccl/raw/v9.2.2/docs/zh/user_guide/coll_algo_intro/Pipeline.md).
- vLLM Ascend: `vllm_ascend/ascend_forward_context.py`, commit 73b3bc2. [GitHub](https://github.com/vllm-project/vllm-ascend/blob/73b3bc22e2bb38f9860c27f6be5c5064b1f508b8/vllm_ascend/ascend_forward_context.py).
