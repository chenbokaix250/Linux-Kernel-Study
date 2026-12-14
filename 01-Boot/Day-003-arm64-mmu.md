# Day 003 | ARM64 MMU 与内核页表

基线 Linux v6.12.121，ARM64。2026-12-14。承接 [Day 002](Day-002-setup-arch-memblock.md)。采用前次实际读取的 stable 同标签源码，未独立验证官方 tarball 哈希。实验为待执行方案。

## 1. 学习目标与边界

本章建立从 CPU 发出虚拟地址到物理内存访问的完整模型，并追踪 Linux 如何构建内核线性映射。学习后应能手工拆解地址、解释页表层级折叠、区分普通内存与设备内存、定位启动期映射异常，并理解修改有效页表为何需要同步。重点是 EL1 Stage-1；用户缺页、页回收、Stage-2 和 SMMU 分别留待后续专题。MMU 并不分配 DDR，也不负责设备 DMA 的地址转换。Memblock 决定早期物理区间的可用性，页表决定 CPU 可以通过哪些虚拟地址访问这些区间，两者相互依赖但语义不同。

## 2. 固定标签源码地图

前次已实际读取以下四个文件：
- [mmu.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/mm/mmu.c)：内核映射建立与属性更新。
- [pgtable-hwdef.h](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/include/asm/pgtable-hwdef.h)：硬件描述符及层级计算。
- [pgtable-prot.h](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/include/asm/pgtable-prot.h)：保护属性组合。
- [memory.rst](https://github.com/gregkh/linux/blob/v6.12.121/Documentation/arch/arm64/memory.rst)：地址布局和转换模型。

延伸阅读入口（本章未逐函数核验）：[head.S](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/head.S)、[tlbflush.h](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/include/asm/tlbflush.h)、[pgtable.h](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/include/asm/pgtable.h)。官方基线入口：https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.12.121.tar.xz 。

## 3. 硬件转换模型

CPU 执行 load/store 或取指时产生 VA。地址转换缓存 TLB 命中时使用缓存的物理地址与属性；未命中时硬件依据转换控制寄存器和根表进行 table walk。描述符可能指向下一级表，也可能直接描述一段物理地址。无效描述符、权限不匹配等情况会产生异常，而不是自动分配物理页。缺页处理属于操作系统异常路径，不是硬件遍历器本身的功能。

TTBR0_EL1 通常关联用户地址空间根表，TTBR1_EL1 关联内核地址空间；TCR_EL1 控制地址宽度、粒度、遍历缓存属性等；MAIR_EL1 提供 AttrIndx 对应的内存属性。SCTLR_EL1 包含 MMU 使能等控制。常规地址布局中 VA[55] 决定 TTBR 选择；仍须满足实际地址宽度和标签配置，不能只检查这一位便断言地址有效。ASID 用于区分不同地址空间的非全局缓存转换，降低切换时全量失效的需求。KPTI 等配置会改变内核映射切换细节。

```mermaid
flowchart TD
 VA[CPU virtual address] --> TLB{TLB hit}
 TLB -->|yes| P[Cached translation and attributes]
 TLB -->|no| R[TTBR and TCR]
 R --> W[Hardware table walk]
 W --> P
 W -->|invalid| F[Translation fault]
 P --> C{Permission check}
 C -->|allowed| PA[Physical access]
 C -->|denied| F2[Permission fault]
```

## 4. 页表层级与数据结构

Linux 通用软件层级为 PGD、P4D、PUD、PMD、PTE。以 4 KiB、48-bit VA 为教学基线，硬件 L0 至 L3 分别对应 PGD、PUD、PMD、PTE，P4D 折叠。每个完整表页有 512 个 8 字节描述符。PGD 单项覆盖 512 GiB，PUD 1 GiB，PMD 2 MiB，PTE 4 KiB。覆盖范围不是该级一定允许 block descriptor 的意思。

源码宏 ARM64_HW_PGTABLE_LEVEL_SHIFT(n) 的计算为 (PAGE_SHIFT - 3) * (4 - n) + 3。PAGE_SHIFT=12 时，L0、L1、L2、L3 分别得到 39、30、21、12。不同粒度和 VA_BITS 会改变层级及索引宽度；源码还包含五级转换与 LPA2 条件，不能把四级模型当作所有 ARM64 的固定配置。memory.rst 中的布局是典型示例，实际以构建配置与运行时特性为准。

| VA 位 | 含义 |
|---|---|
| 47:39 | PGD index |
| 38:30 | PUD index |
| 29:21 | PMD index |
| 20:12 | PTE index |
| 11:0 | 页内偏移 |

例如 VA 0xffff800012345678，索引依次为 256、0、145、325，偏移 0x678。若末级映射的物理页基址为 0x48000000，则最终 PA 为 0x48000678。这是构造的教学映射，不代表真实机器。若在 PMD 处遇到 2 MiB block，则使用 VA 的低 21 位作为块内偏移，不再读取 PTE。页表描述符存储的是物理地址编码与属性，不能将其整个数值直接当作物理地址。

```mermaid
flowchart LR
 A[PGD] --> B[PUD]
 B -->|table| C[PMD]
 B -->|block| X[1 GiB]
 C -->|table| D[PTE]
 C -->|block| Y[2 MiB]
 D --> Z[4 KiB]
```

## 5. 初始化调用链

v6.12.121 的 paging_init 不是第一次开启 MMU。进入 C 初始化之前已具备必要的早期映射。本章关注 setup_arch 阶段进一步完善内核映射。mmu.c 中的实际函数为：

```c
void __init paging_init(void)
{
    map_mem(swapper_pg_dir);
    memblock_allow_resize();
    create_idmap();
    declare_kernel_vmas();
}
```

map_mem 建立 RAM 线性映射；memblock_allow_resize 允许早期区间数组扩展；create_idmap 建立后续所需的恒等映射；declare_kernel_vmas 声明内核虚拟区域。不要把 idmap 理解为所有 DDR 永久 VA=PA。恒等映射服务于特定转换环境，正常内核指针通常是高地址。

```mermaid
flowchart TD
 A[paging_init] --> B[map_mem]
 A --> C[memblock_allow_resize]
 A --> D[create_idmap]
 A --> E[declare_kernel_vmas]
 B --> F[__map_memblock]
 F --> G[__create_pgd_mapping]
 G --> H[__create_pgd_mapping_locked]
 H --> I[alloc_init_p4d]
 I --> J[alloc_init_pud]
 J --> K[alloc_init_cont_pmd]
 K --> L[init_pmd]
 L --> M[alloc_init_cont_pte]
 M --> N[init_pte]
```

图中为函数调用关系，不代表每次必然遍历到 PTE：满足 block 条件时会提前终止。折叠层的 helper 也不意味着存在额外物理表页。

early_pgtable_alloc 使用 memblock_phys_alloc_range(PAGE_SIZE, PAGE_SIZE, 0, MEMBLOCK_ALLOC_NOLEAKTRACE)，失败 panic。这里需要页对齐的物理表页，正常 Buddy 尚未承担全部分配工作。后续运行期 __pgd_pgtable_alloc 使用 __get_free_page；pgd_pgtable_alloc 还按层级执行相应页表构造器。不要在普通驱动里直接复用早期分配函数。

## 6. 映射算法与边界

__create_pgd_mapping_locked 首先检查 PA 与 VA 的页内偏移一致，否则 WARN 并返回。然后将起始地址向下对齐，将结束地址向上对齐，按 pgd_addr_end 分段递归。每一层只处理本级边界内的区间，并同步推进 phys，避免跨表项时地址错位。

alloc_init_pud 在支持 PUD block、VA/PA/结束边界满足 PUD 对齐且未禁止 block 时调用 pud_set_huge，否则继续向下。init_pmd 类似选择 pmd_set_huge 或 PTE 路径。下面是解释性伪代码，不是原始 C：

```c
if (block_supported && aligned_range && !no_block)
    install_block();
else
    allocate_or_reuse_next_table();
```

大块映射降低表页开销和 TLB 压力，但细粒度权限修改更困难。Contiguous hint 则是多个相邻描述符共同表达可合并的转换，不等于单个 block。源码 alloc_init_cont_pmd 按连续区间边界分段，满足对齐且未禁止时加入 PTE_CONT。NO_BLOCK_MAPPINGS 与 NO_CONT_MAPPINGS 分别限制两种优化；NO_EXEC_MAPPINGS 则控制不可执行映射相关的层级属性。map_mem 在 can_set_direct_map() 条件成立时禁用 block 与 contiguous，以支持需要更细粒度的直接映射操作。

### NOMAP 与线性映射

map_mem 临时把内核 text 到 __init_begin 区间标记 NOMAP，以免普通 RAM 循环建立不合适的可写别名；随后针对该区间单独处理线性别名权限。普通内存循环对起止边界向内取整：

```c
start = PAGE_ALIGN(start);
end = end & PAGE_MASK;
if (start >= end)
    continue;
```

这段是版本相关的关键细节。假设可映射区间结束在 0x10001800，下一段为 NOMAP，向上取整至 0x10002000 会覆盖相邻保留区间的一部分；向内取整至 0x10001000 则避免这种覆盖，代价是舍弃边界不足一页的范围。reserved 不必然等于 NOMAP，普通保留内存仍可能在线性映射中。NOMAP 也不代表所有总线主设备都无法访问该物理地址。

## 7. 描述符与权限

pgtable-hwdef.h 定义 PTE_VALID、PTE_TYPE_PAGE、PTE_AF、PTE_NG、PTE_PXN、PTE_UXN、PTE_CONT 等位。AttrIndx 位于传统描述符的 [4:2]，用于选择 MAIR 属性；AF 表示访问标志；nG 区分非全局转换；PXN、UXN 分别限制特权态和用户态执行。AP 位参与访问权限，DBM 与脏页管理相关。软件还复用部分位记录 dirty、special、devmap 等状态；无效描述符的解释与有效描述符不同。LPA2、PIE 等扩展可能改变部分字段语义，因此不能手写一个固定掩码适配所有平台。

pgtable-prot.h 中 PAGE_KERNEL 是普通内核数据映射，PAGE_KERNEL_RO 为只读数据，PAGE_KERNEL_ROX 为只读可执行映射。PROT_DEVICE_nGnRE 与 PROT_NORMAL 使用不同 AttrIndx；前者面向设备访问语义，后者面向普通内存。Device-nGnRE 的 nG/nR/E 分别涉及不聚合、不重排、允许早期写应答；不是简单的关闭 cache。驱动访问寄存器应使用 ioremap 及 readl/writel 等适当接口，不能将 MMIO 当作普通 RAM 指针。

## 8. 并发、屏障与 TLB

页表本身也是共享内存，硬件 walker 和多个 CPU 都可能观察它。mmu.c 的 __create_pgd_mapping 使用 fixmap_lock 保护共享临时映射相关的构建路径。新表通过 init_clear_pgtable 清零，并执行 dsb(ishst)，保证清零对页表遍历可见。init_pte 使用 __set_pte_nosync 写入，源码注释明确相关屏障延迟到 alloc_init_cont_pte 结束。不能把单个 nosync helper 当成可独立使用的完整更新接口。

pgattr_change_is_safe 检查已有效映射的更新：PFN 不得直接改变；有效 contiguous 映射不能直接修改；non-global 转 global 不安全；只允许限定属性变化，Normal 与 Normal-Tagged 有特定例外。该函数返回 true 并不意味着可以省略调用方要求的 TLB 维护。对于需要 break-before-make 的变化，概念顺序是先使旧描述符无效、按架构要求同步并失效旧转换，再安装新描述符并完成必要同步。具体 TLBI 范围、ASID、屏障和并发协议必须使用对应内核 helper，不应将概念顺序直接写成通用驱动代码。

常见故障包括：旧 TLB 仍指向已经释放的页；不同 VA 对同一 PA 使用不兼容内存属性；页表尚未初始化便发布父级描述符；错误地将只读代码建立可写别名。锁保护软件修改者，屏障保证观察顺序，TLBI 处理缓存转换，三者不可互相替代。用户页表的锁、RCU 与 mmu_gather 机制留待后续专题。

## 9. Android、Yocto 与车载工程实践

Android GKI 与上游 stable 不必然具有相同配置、补丁及页大小。先确认 uname、实际 PAGE_SIZE、构建配置和厂商分支，再用本章建立的模型分析。尤其不要在 16 KiB Android 环境硬编码 4096 字节、12 位偏移或 512 项表。Yocto 可通过内核配置片段选择页粒度及调试选项，必须同时核对 bootloader、设备树、用户态 ABI 和驱动假设。

异构 SoC 中需要区分 CPU VA、CPU PA、DMA address/IOVA 三个域。CPU 页表正常不意味着设备可 DMA；设备 DMA 成功也不意味着 CPU 缓存内容最新。共享缓冲区应按 DMA API、IOMMU、缓存一致性协议和平台安全边界设计。对 MCU/DSP 保留区，先核查 DT reserved-memory、no-map、物理地址和所有权，再检查实际映射方式；不要为了消除 fault 直接删除 no-map 或关闭 IOMMU。

休眠恢复后若出现访问异常，应区分 CPU 地址转换上下文恢复、设备寄存器供电、IOMMU 上下文和共享内存一致性。一个同步 external abort 不等同于 translation fault。先保留 ESR/FAR、异常 PC、设备电源状态和恢复阶段日志，再判断责任层。这里仅给出通用排查方法，不涉及任何厂商私有方案。

## 10. 可复现实验（未执行）

实验 A：在 ARM64 Linux VM 中确认页大小与配置。准备 Linux v6.12.121 源码、AArch64 交叉工具链、qemu-system-aarch64，以及包含 ARM64 静态 busybox 和 /init 的 initramfs。以下为 Linux 构建主机示例，Mac 可在 Linux VM 中执行。

```sh
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- defconfig
scripts/config --enable DEBUG_FS --enable PTDUMP_DEBUGFS
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- olddefconfig
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- -j"$(nproc)" Image
qemu-system-aarch64 -machine virt -cpu cortex-a57 -m 2048 -smp 2 \
  -nographic -kernel arch/arm64/boot/Image -initrd rootfs.cpio.gz \
  -append 'console=ttyAMA0 rdinit=/init memblock=debug'
```

initramfs 的 /init 需可执行，挂载 proc、sysfs 后启动 shell；若没有该文件，启动会失败。进入 guest 后执行：

```sh
uname -a
getconf PAGE_SIZE
cat /proc/iomem
cat /proc/meminfo
mount -t debugfs none /sys/kernel/debug
cat /sys/kernel/debug/kernel_page_tables
```

若 busybox 不提供 getconf，可改用支持该命令的 rootfs；若 ptdump 文件不存在，检查最终 .config、debugfs 和权限。预期可观察映射区间、权限及映射粒度，具体输出不得预先当作实测。记录内核版本、配置、QEMU 版本、启动参数和原始日志。

实验 B：用 Python 验证地址索引，不需要特权：

```python
va = int("ffff800012345678", 16)
for shift in (39, 30, 21, 12):
    print(shift, (va >> shift) & 0x1ff)
print(hex(va & 0xfff))
```

实验 C：在独立 guest 对比两种内核配置的页表 dump。先记录默认配置；再启用支持细粒度直接映射的调试选项（以 Kconfig 实际依赖为准），重新构建，比较 block 与 PTE 区间数量。不得直接修改生产系统页表。若要测试 NOMAP，使用 QEMU 导出的 DTB 增加一个位于 guest RAM 内且不与内核/initrd 重叠的 reserved-memory 节点，分别测试有无 no-map，保留原始 DTB，比较 memblock 日志与 ptdump。地址必须按实际 guest 内存布局选择，不能照搬教学地址。

## 11. 调试决策与复习

启动失败先确定是否已进入 C 初始化；若日志显示页表分配 panic，检查 memblock 可分配区间及保留范围；若映射函数 WARN，检查 VA/PA 页内偏移和对齐；若运行期 fault，结合 ESR 的异常类别、FAR 有效性、PC 和页表 dump 区分地址缺失、权限、外部总线异常。/proc/iomem 展示资源布局，不是页表 dump；/proc/meminfo 展示内存统计，也不能证明某个 VA 有效。调试输出可能受权限与地址隐藏限制。

复习题：
1. 为什么 PGD 覆盖 512 GiB 不意味着它能直接建立 512 GiB block？
2. 4 KiB 页下 PMD block 的偏移是多少位？（21 位。）
3. 为什么 reserved 区域可能仍然具有线性映射？（保留与映射是不同属性。）
4. 为什么页表清零后需要屏障？（硬件 walker 必须看到初始化完成的表。）
5. 为什么锁不能替代 TLBI？（锁不负责清除其他 CPU 缓存的转换。）
6. DMA address 能否直接当作 CPU PA？（不能普遍成立，可能经过 IOMMU 或总线转换。）
7. 为什么不能把 4 KiB 页表索引公式直接用于 16 KiB 内核？（页内偏移和每级索引宽度不同。）

验收：能够从 paging_init 追到 PTE 或 block 分支；能够手工拆解地址；能够解释 NOMAP 向内对齐、权限别名与 BBM；能够提供 VM 的配置和原始实验日志。当前文档完成，实验待执行。下一课 Day 004：initcall、链接段与驱动初始化顺序。
