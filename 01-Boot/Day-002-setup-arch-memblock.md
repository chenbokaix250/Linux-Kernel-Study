# Day 002 | ARM64 setup_arch、DTB 与 Memblock

基线：Linux v6.12.121，ARM64，2026-12-13。本文以 stable 维护者同标签镜像实际读取的源码为依据，未独立校验 kernel.org tarball 哈希。实验尚未运行。承接 [Day 001](Day-001-arm64-boot.md)。

## 1. 目标与边界

本章研究从固件声明的物理地址区间到运行期页分配器的交接。读完应能解释为什么 DDR 容量、设备树 memory 节点、Memblock memory、Linux MemTotal 和 MemAvailable 不是同一个量；能判断一块物理地址是被删除、被保留还是被标记 NOMAP；能沿启动日志定位内存损失发生的阶段。前置知识是 ARM64 物理/虚拟地址、页对齐、DTB 基本格式及 Day 001 的启动流程。本章不展开页表描述符编码、Buddy 合并算法和设备 DMA 映射，这些分别在后续专题处理。

早期内存管理的困难是自举：页分配器本身需要页描述符、节点和 zone 等元数据，但这些元数据尚无正常分配器可供申请。Memblock 使用物理区间数组记录可管理和已占用的范围，先提供最低限度的分配能力，再交接给正常分配器。它不是 malloc 的内核版本，也不是运行期驱动应调用的通用接口。

## 2. 固定版本源码地图

以下六个文件本次已通过 GitHub 接口读取：

- [arch/arm64/kernel/setup.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/setup.c)：setup_arch、DTB Fixmap。
- [arch/arm64/mm/init.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/mm/init.c)：物理范围裁剪、bootmem_init、mem_init。
- [drivers/of/fdt.c](https://github.com/gregkh/linux/blob/v6.12.121/drivers/of/fdt.c)：扁平设备树扫描。
- [include/linux/memblock.h](https://github.com/gregkh/linux/blob/v6.12.121/include/linux/memblock.h)：数据结构、属性和迭代接口。
- [mm/memblock.c](https://github.com/gregkh/linux/blob/v6.12.121/mm/memblock.c)：区间算法、分配与释放。
- [Documentation/core-api/boot-time-mm.rst](https://github.com/gregkh/linux/blob/v6.12.121/Documentation/core-api/boot-time-mm.rst)：早期分配器契约。

官方基线：[kernel.org Git](https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/tree/?h=v6.12.121)。阅读时使用固定标签而非 master，避免把其他版本的 reserved-memory 实现混入本文。

## 3. 架构与初始化顺序

```mermaid
flowchart TD
 A[Firmware DTB] --> B[setup_machine_fdt]
 B --> C[early DT scan]
 C --> D[memblock.memory]
 B --> E[memblock.reserved]
 D --> F[arm64_memblock_init]
 E --> F
 F --> G[paging_init]
 G --> H[bootmem_init]
 H --> I[NUMA sparsemem zones CMA]
 I --> J[mem_init later]
 J --> K[memblock_free_all]
 K --> L[Buddy allocator]
```

这是关键阶段图，不是完整调用树。setup_arch 中先设置 init_mm 的边界及命令行指针，初始化 Fixmap 和 early ioremap，再调用 setup_machine_fdt。之后解析早期参数，移除启动恒等映射，处理 Xen/EFI 等分支，才进入 arm64_memblock_init 和 paging_init。ACPI 表处理以及条件性的 unflatten_device_tree 位于 paging_init 与 bootmem_init 之间。最后还有 KASAN、标准资源注册、PSCI 与 CPU 发现等工作。mem_init 属于后续通用初始化阶段，并非 bootmem_init 内部直接调用。

这一顺序有三个约束：第一，DTB 必须先可读，才能知道内存在哪里；第二，正式线性映射建立前必须知道哪些范围可映射；第三，Sparsemem 元数据和 zone 初始化需要早期分配能力，必须在释放空闲页之前完成。将任一阶段随意后移可能造成元数据覆盖、错误映射或物理页重复分配。

## 4. DTB 如何变成物理内存区间

setup_machine_fdt 使用 fixmap_remap_fdt 将固件传入的物理地址映射到临时虚拟地址。如果映射成功，先保留 DTB 所占物理区间。然后 early_init_dt_scan 验证并扫描设备树。失败分支打印严重错误并循环 cpu_relax；此时常规异常处理环境尚未完全就绪。完成早期修改后，再将 DTB 映射为只读。

注意这里传递的是原始 dt_phys，不能对 Fixmap 虚拟地址直接使用普通线性映射的 __pa 转换。这是调试早期地址问题的重要边界：内核虚拟地址并非都属于线性映射。

early_init_dt_scan_memory 遍历根节点的直接子节点，筛选 device_type 为 memory 且可用的节点，优先读取 linux,usable-memory，缺失时读取 reg。每个元组由根节点的 #address-cells 和 #size-cells 决定长度。解析出 base 与 size 后跳过零长度区间，交给 early_init_dt_add_memory_arch；hotpluggable 属性另行标记。这里的 cell 是大端 32 位单元，不等于 CPU 指针宽度。

示意 DTS（仅教学片段，不是完整可启动设备树）：

```dts
/ {
    #address-cells = <2>;
    #size-cells = <2>;
    memory@40000000 {
        device_type = "memory";
        reg = <0x0 0x40000000 0x0 0x40000000>;
    };
    reserved-memory {
        #address-cells = <2>;
        #size-cells = <2>;
        ranges;
        buffer@60000000 {
            reg = <0x0 0x60000000 0x0 0x08000000>;
            no-map;
        };
    };
};
```

memory 表示从 0x40000000 开始的 1 GiB；buffer 表示其中 128 MiB。区间统一用左闭右开表达：结束地址 0x80000000 不属于该 RAM。不要将 size 当成结束地址。若固件把两个 cell 的高低位写反，内核看到的地址可能远超硬件支持范围。若 memory 节点有多个 reg 元组，应逐个分析，而不是假定 RAM 连续。

DTB 的保留表与 /reserved-memory 节点是不同的描述机制。arm64_memblock_init 后段调用 early_init_fdt_scan_reserved_mem 处理保留内存；unflatten_device_tree 则负责构造运行期 device_node 树，并保存静态放置的 reserved-memory 信息。不能把早期 flat tree 扫描与运行期设备树对象构造混为一谈。

## 5. Memblock 数据结构与不变量

struct memblock 包含 bottom_up、current_limit、memory、reserved。memory 和 reserved 都是 struct memblock_type，后者记录 cnt、max、total_size、regions 等。每个 memblock_region 包含 base、size、flags，NUMA 配置下还有节点信息。某些架构配置另有 physmem 记录，不应把它当作 ARM64 通用分配路径必需字段。

```mermaid
flowchart LR
 M[memblock] --> A[memory]
 M --> B[reserved]
 A --> C[ordered region array]
 B --> D[ordered region array]
 C --> E[base size flags nid]
 D --> F[base size flags nid]
```

memory 表示内核纳入管理的物理内存集合，不等于当前空闲内存；reserved 表示已被占用或保留的区间，也不要求每个保留区间都完整落在 memory 内。空闲候选是 memory 与 reserved 的差集，再按属性、节点、地址限制和对齐筛选。NOMAP 是 memory 区间属性，表示不能纳入通常的线性映射；它与 reserved 并非同一个字段或同一个操作。

数组按地址组织。memblock_add_range 允许新增区间与已有区间重叠，但不覆盖已有区间的属性，只补入尚未覆盖的部分。memblock_merge_regions 合并相邻且节点、flags 一致的区间。插入时 memmove 移动后续元素并更新 cnt、total_size；删除时相反。因此 total_size 是区间长度之和，不是最大地址减最小地址。存在空洞时二者差异尤其明显。

例如 memory 有 [0x40000000,0x50000000) 和 [0x60000000,0x80000000)，总量 768 MiB，而跨度为 1 GiB。中间的 256 MiB 空洞不能被当作 RAM 分配。相邻区间若 flags 不同，也不能为减少数组项而直接合并，否则 NOMAP 等属性会丢失。

## 6. ARM64 对内存布局的裁剪

arm64_memblock_init 首先根据实际 VA 位数计算线性映射区域大小；特定 KVM nVHE 与 52 位 VA 组合还有 51 位上限分支。随后删除超出支持物理地址范围的内存，按 ARM64_MEMSTART_ALIGN 向下对齐 memstart_addr。若 DRAM 跨度超出线性映射容量，裁剪高端范围，同时保护可能位于高地址的内核镜像；必要时重新调整基址并裁剪低端。

这里必须区分 PA 位数和 VA 位数：硬件能寻址的物理地址不意味着内核配置的线性映射能同时覆盖全部物理跨度。即使 RAM 总量很小，若不同内存 bank 相距过远，跨度也可能成为约束。52 位配置运行在不支持相应 VA 的硬件时，还需调整线性映射基址。随机化配置也可能调整 memstart_addr，所以不要把某台机器的固定偏移硬编码进通用驱动。

如果设置了 mem= 限制，代码调用 memblock_mem_limit_remove_map，再把内核镜像区间加回 memory，确保内核本身可访问。initrd 存在时按页对齐检查其是否能落入线性映射覆盖范围；不满足则告警并清零 phys_initrd_size，满足则加入 memory、清除 NOMAP 并保留。之后保留内核镜像，转换 initrd 地址，扫描 FDT 保留区间，设置 high_memory。

因此，mem= 不是简单从 /proc/meminfo 减去某个常数。它作用于启动期内存范围，并且存在保护内核和 initrd 的处理。定位容量问题应逐层比较固件 DTB、Memblock 裁剪日志、zone 信息和运行期统计。

## 7. 分配算法：从区间差集到对齐地址

以下为依据 memblock_find_in_range_node 的教学伪 C，省略真实类型及宏细节，不是可直接替换内核的代码：

```c
if (end == ACCESSIBLE || end == NOLEAKTRACE)
    end = current_limit;
start = max(start, PAGE_SIZE);
end = max(start, end);
return bottom_up ? search_low_to_high() : search_high_to_low();
```

首个物理页被排除，因为 0 用于表示搜索失败。注意 current_limit 只在相应特殊 end 值下替换，并非所有调用都无条件裁剪到这个值。真实 top-down 路径反向遍历空闲区间，把每个区间边界限制在请求范围内，检查减法安全，再计算 round_down(this_end - size, align)，仅在候选地址不低于 this_start 时返回。bottom-up 则从低地址方向寻找满足对齐的候选。

举例：候选区间 [0x70000000,0x78000000)，请求 32 MiB、64 MiB 对齐。top-down 先得到 0x76000000，向下对齐到 0x74000000，分配范围 [0x74000000,0x76000000)，仍在候选区间内。bottom-up 可从 0x70000000 开始。若请求 96 MiB 且对齐要求很大，即使多个区间合计足够，也可能没有单个连续候选满足要求。

搜索与保留是两个逻辑步骤：找到地址不代表已占用；分配接口需要完成相应保留，避免后续再次使用。物理地址接口和返回虚拟指针的接口也必须区分。失败处理取决于调用的具体 API，有的返回失败值，有的触发 panic；不能用一个统一错误码解释所有 memblock_alloc 变体。

数组扩容本身同样需要内存。memblock_double_array 检查是否允许扩容，容量翻倍；在 slab 可用之前需要依赖早期内存。若尚未识别所有保留区间便扩容，可能把数组放进未来才发现的固件保留区。源码明确在允许扩容之前拒绝该行为。这是典型的自举依赖，不是普通容器 resize 问题。

## 8. 并发、生命周期与交接

```mermaid
sequenceDiagram
 participant S as setup_arch
 participant D as Flat DT
 participant M as Memblock
 participant P as Page metadata
 participant B as Buddy
 S->>D: map and scan
 D->>M: add RAM
 S->>M: reserve and clip
 S->>P: paging and bootmem init
 P->>M: early allocations
 Note over S,B: later generic initialization
 M->>P: initialize reserved page metadata
 M->>B: release eligible free pages
```

这些接口主要服务于受控的早期启动阶段。不能因为启动时没有普通运行期锁竞争，就认为 Memblock 可以在任意 CPU、IRQ 或驱动 probe 上下文并发调用。许多函数具有 __init 或 __init_memblock 生命周期约束；部分架构配置保留元数据用于后续观察，但这并不把它变成运行期通用分配器。运行期应使用对应的页分配、slab、vmalloc 或 DMA API。

bootmem_init 计算 min/max PFN，进行 early_memtest、NUMA 初始化、条件性 hugepage CMA 保留、KVM hyp 保留，再执行 sparse_init 和 zone_sizes_init，随后保留 DMA contiguous 区域和 crashkernel。这里 PFN 上下界描述地址范围，不能据此直接推算无空洞的页数。

后续 mem_init 初始化 SWIOTLB，再调用 memblock_free_all。该函数先释放未使用的 memmap，重置 zone 的 managed_pages，调用 free_low_memory_core_early，并累计 totalram_pages。后者清除 hotplug 标记、初始化保留页元数据，再遍历符合条件的空闲范围交给 __free_memory_core。注意名称 free_all 并不表示释放全部 reserved 区间。保留内存继续遵循各自的生命周期。

## 9. 工程诊断：Android、Yocto 与异构 SoC

通用车载平台可能同时存在 AP、DSP、GPU、远端处理器以及安全固件。DDR 物理总量不代表 AP 独占容量。共享缓冲区需要明确物理范围、所有者、映射属性、缓存一致性和生命周期。设备树 reserved-memory 只能描述其中一部分约束，不能自动解决跨处理器缓存同步、IOMMU 地址转换或安全访问权限。尤其不要用 no-map 代替完整的访问控制策略。

故障一：系统显示内存比标称容量少。先确认单位 GB/GiB，再检查最终 DTB 的 memory 节点、bootargs 的 mem=、早期裁剪告警和保留区。运行期 MemAvailable 是动态估计，不能拿来判断固件是否漏报 DDR。

故障二：修改设备树后随机启动失败。优先检查内核镜像、initrd、DTB 和保留区是否重叠；检查 cell 编码、地址对齐和 bootloader 实际传入的 DTB，而不是只看源码目录中的 DTS。若日志停在 very early boot，普通 logcat 还不存在，应依赖串口或 earlycon。

故障三：DMA 分配失败但系统还有大量空闲内存。可能是连续性、DMA 地址限制、CMA 区域或设备映射约束，而非 Memblock 本身耗尽。CMA 与普通永久保留区的生命周期不同，后续专题会单独研究。不要为了增加 MemTotal 删除未知的固件保留区。

Android GKI 和 Yocto BSP 可能使用不同配置、设备树、启动参数与厂商补丁。本文仅证明固定 stable 标签的通用路径，不证明某个量产平台完全一致。对比时应记录实际 kernel commit、配置和最终 DTB。

## 10. 可复现实验：QEMU ARM64

在 Linux VM 内执行（macOS 本身不是 Linux）。安装 qemu-system-arm、交叉编译器、make、bc、bison、flex、libssl-dev、libelf-dev、device-tree-compiler、cpio 等依赖。使用 Day 001 的静态 ARM64 initramfs，先确认其 /init 能启动 shell 或输出 /proc 信息。下载官方 tarball 后自行验证发布签名，解包进入 linux-6.12.121。

```bash
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- defconfig
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- -j4 Image
qemu-system-aarch64 -machine virt -cpu cortex-a57 -m 1024 \
  -smp 2 -nographic -kernel arch/arm64/boot/Image \
  -initrd /absolute/path/initramfs.cpio \
  -append 'console=ttyAMA0 earlycon memblock=debug' 2>&1 | tee boot-full.log
```

第二次保持其他参数不变，在 -append 中增加 mem=512M，保存为 boot-limit.log。预期可看到内存发现、保留和分配日志发生变化；实际地址、容量与配置有关，不预填实验输出。若 initramfs 未提供交互 shell，仍可比较串口启动日志。若有 shell 且挂载 procfs，可执行 cat /proc/iomem、cat /proc/meminfo、cat /proc/zoneinfo。某些安全配置会隐藏 iomem 地址；debugfs 的 memblock 文件仅在相应保留及 debugfs 配置下存在。

第三步使用 QEMU 导出设备树：

```bash
qemu-system-aarch64 -machine virt,dumpdtb=virt.dtb \
  -cpu cortex-a57 -m 1024 -smp 2
dtc -I dtb -O dts -o virt.dts virt.dtb
grep -A8 'memory@' virt.dts
```

记录 memory 节点的 base/size，按 cell 解码并计算 MiB。对照启动日志，建立原始声明、裁剪、保留、运行期统计四列。实验不要求修改真实车机，也不要求删除任何保留区。若日志过多，离线过滤 memblock、reserved、Memory:、Zone ranges 等关键词，保留完整原始日志供复核。

调试扩展：QEMU 增加 -S -s，用 gdb-multiarch 加载 vmlinux，连接 localhost:1234；为减少符号地址偏移可在实验环境加 nokaslr。对 setup_arch、arm64_memblock_init、bootmem_init、memblock_free_all 设置断点，检查 memblock.memory 和 memblock.reserved。早期 MMU 切换可能影响断点，若未命中先确认实际符号地址和当前映射阶段。以上命令为待执行方案，不是已实测结果。

## 11. 复习与验收

1. 为什么 memory.total_size 不能用最高地址减最低地址计算？
2. DTB Fixmap 地址为何不能直接使用普通 __pa？
3. reserve、remove、NOMAP 分别改变什么？
4. 为什么空闲总量足够仍可能找不到连续且对齐的区间？
5. 为什么必须先识别保留区再允许 Memblock 数组扩容？
6. memblock_free_all 为什么不会把所有保留页释放给 Buddy？
7. 如何用两次 QEMU 启动区分固件声明容量与 mem= 裁剪？

验收：能画出阶段图，手算区间差集及对齐地址，定位上述六个源码文件，完成两次启动对比并保存实际日志。本文文档完成，实验验收待执行。

下一课：Day 003 ARM64 MMU 与内核页表，重点研究 paging_init、线性映射、页表层级及 NOMAP 对映射的影响。
