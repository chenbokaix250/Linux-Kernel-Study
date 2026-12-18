# Day 005-A｜ARM64 SMP：处理器发现、逻辑编号、CPU 掩码与拓扑

> 基线：Linux v6.12.121（ARM64）；状态：正文完成、同标签源码已核验，实验仅设计、尚未执行。本文从 Day 004 的初始化入口继续，重点回答内核怎样知道机器有多少处理器、哪些处理器能够启动以及调度器怎样理解它们。PSCI 固件调用与次级 CPU 汇编入口留在 Day 005-B，完整热插拔及电源问题留在 Day 005-C。

## 1. 学习目标与系统边界

SMP 的本质不是简单地把单核代码复制到多个核心，而是让多个能够并行执行指令的处理器参与同一个内核实例，共享全局内核对象，并通过各自的执行上下文、局部中断状态和每 CPU 数据协调工作。多个 CPU 可以执行不同进程，也可以同时进入同一系统调用或不同中断处理程序，因此单核时期通过关闭本地中断获得的保护不能自然扩展成跨 CPU 互斥。必须区分硬件提供的缓存一致性、体系结构定义的访存顺序以及软件层面的同步协议。缓存一致性能够使多个观察者最终看到一致的内存内容，却不意味着两个独立变量的写入在每个核心上的观察顺序天然相同，更不意味着复合操作具有原子性。

一块典型 ARM64 车载 SoC 包含多个 CPU 核、一个或若干共享缓存/互连域、中断控制器及电源控制设施。固件可能首先启用一个处理器，之后由 Linux 通过体系结构所支持的启动协议请求激活其余处理器。Linux 既需要从固件描述获得处理器身份，又需要提前准备内核资源、每 CPU 数据和调度相关状态。内核中 CPU 编号不是 PCB 上印刷的编号，不等于硬件亲和性寄存器值，更不等于用户所看到的某个进程可运行的核心集合。把这些层混为一谈，是定位车载多核启动、掉核、绑核失效等问题时最常见的误区。

本文建立三层观察视角：第一层是硬件身份及固件提供的设备描述；第二层是 Linux 的逻辑编号、可用性掩码及启动状态；第三层是调度器与其他子系统消费的拓扑及每 CPU 资源。三者存在关联，但不能互相替代。比如芯片宣传有八核并不保证某一虚拟机可以看到八核；固件提供八个描述节点也不保证八核已经在线；八核全部在线也不保证某个应用可以被调度到所有核心。

```mermaid
flowchart TD
    A[ARM64 boot CPU MPIDR] --> B[逻辑 CPU 0]
    C[DT CPU nodes 或 ACPI MADT] --> D[硬件 ID 校验与映射]
    B --> D
    D --> E[CPU operations 初始化]
    E --> F[Possible mask]
    F --> G[每 CPU 区域与启动准备]
    G --> H[Present mask]
    H --> I[次级 CPU 启动]
    I --> J[Online mask]
    J --> K[CPU hotplug 与调度激活]
    K --> L[Active mask]
    G --> M[Topology 与 NUMA 信息]
    M --> K
```

## 2. 固定版本的源码导航

正式基线下载：[kernel.org v6.12.121 tarball](https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.12.121.tar.xz)。本次逐文件读取的是同标签 stable GitHub 镜像，未单独校验官方压缩包签名或哈希。链接均固定到标签而非分支：

| 文件 | 重点 |
|---|---|
| [init/main.c](https://github.com/gregkh/linux/blob/v6.12.121/init/main.c) | start_kernel、kernel_init_freeable |
| [arch/arm64/kernel/setup.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/setup.c) | smp_setup_processor_id、setup_arch、逻辑映射 |
| [arch/arm64/kernel/smp.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/smp.c) | 处理器发现、准备、次级启动 |
| [arch/arm64/kernel/cpu_ops.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/cpu_ops.c) | enable-method 与启动操作选择 |
| [include/linux/cpumask.h](https://github.com/gregkh/linux/blob/v6.12.121/include/linux/cpumask.h) | 掩码语义、迭代与集合操作 |
| [kernel/cpu.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/cpu.c) | CPU 热插拔状态、掩码更新 |
| [kernel/smp.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/smp.c) | 通用 SMP 启动入口 |
| [drivers/base/arch_topology.c](https://github.com/gregkh/linux/blob/v6.12.121/drivers/base/arch_topology.c) | 拓扑解析、更新及回退 |
| [Documentation/core-api/cpu_hotplug.rst](https://github.com/gregkh/linux/blob/v6.12.121/Documentation/core-api/cpu_hotplug.rst) | CPU map 与热插拔契约 |

下面的简化示例是对源码逻辑的归纳，非原样摘抄，不应直接作为可编译补丁。

## 3. 从 MPIDR 到 Linux 逻辑 CPU

ARM64 使用 MPIDR 提供处理器的亲和性身份。它包含多个亲和性级别，内核过滤得到用于匹配硬件身份的位。不能把寄存器的整个原始读数作为 DT 节点比较值，也不能假设亲和性字段之间没有空洞。具体 SoC 怎样组织核心、簇和更高层次，必须以处理器描述与平台实际实现为准。特别是在虚拟化场景中，guest 读到的亲和性身份可能是 Hypervisor 提供的虚拟身份，并非宿主物理核心编号。

在通用入口早期，start_kernel 调用 smp_setup_processor_id。ARM64 实现读取当前处理器的 MPIDR 并应用 MPIDR_HWID_BITMASK，再将该值写入逻辑 CPU 零的映射表。无论启动固件选择哪个合法物理核心作为启动核，Linux 都首先把正在执行初始化代码的核心解释为逻辑零。这一约定让后续早期代码可以在尚未枚举全部处理器的情况下引用明确的启动处理器。

映射表在 setup.c 中定义为一个以 NR_CPUS 为容量的六十四位数组，初始元素为 INVALID_HWID。查表函数 cpu_logical_map 接收逻辑编号并返回对应硬件身份。arch_match_cpu_phys_id 通过此映射比较传入的物理身份。这里的关键不是转换算法有多复杂，而是映射的建立时间和不变量：在发现完成前，不能假定所有表项有效；在初始化成功后，不应该因为一个 CPU 临时离线就把同一个逻辑编号重新分配给另一硬件身份。否则为该 CPU 分配的每 CPU 数据、中断目标及用户可见控制接口会发生错配。

NR_CPUS 是内核配置所允许的编号容量，不是实时在线 CPU 数。nr_cpu_ids 则根据实际可能存在的编号范围调整，通用 setup_nr_cpu_ids 查找 possible 掩码最高有效位再加一，不是对掩码进行计数。若可能集合为零、二、四，那么最高编号加一等于五，可能 CPU 数等于三。循环需要选择正确的边界与集合；把 nr_cpu_ids 当成 num_possible_cpus 会在存在稀疏编号时遗漏后面的处理器。对于资源规模较大的产品，准确配置编译上限和枚举范围，也影响部分按 CPU 编号分配的内存成本。

### 3.1 设备树路径

在 setup_arch 中进行体系结构初始化时，smp_init_cpus 根据 ACPI 是否启用选择设备树或 ACPI 枚举路径。设备树使用 for_each_of_cpu_node 遍历处理器节点，通过 of_get_cpu_hwid 获取对应身份。它检查硬件身份是否含有不允许的位、是否与之前发现的身份重复，并单独判断当前节点是否代表启动核心。

启动核心的节点不需要重新分配逻辑编号；匹配成功后标记 bootcpu_valid，并处理关联的 NUMA 信息。如果没有发现与当前启动核心一致的节点，会输出缺失启动 CPU MPIDR 的错误并停止启用次级处理器。这个保护具有现实意义：若启动核身份本身不可信，就无法可靠地保证其余映射没有发生错配。遇到此类错误应首先检查真正传给内核的 DTB、启动固件的配置及虚拟平台提供的寄存器身份，而不是直接修改调度器来强行增加在线核数。

次级 CPU 的逻辑编号由内核枚举过程维护，写入硬件身份映射，再按节点获得相应 NUMA 信息。必须注意，映射存在不代表启动协议可用。后续 smp_cpu_setup 使用 init_cpu_ops 初始化相应 CPU 的操作集，再调用操作集的 cpu_init，只有两步成功才将该核心加入 possible 集合。如果初始化失败，smp_init_cpus 会使该逻辑编号的硬件映射重新无效。由此可见，检查节点数量和检查 possible 集合不是同一件事。前者关注固件是否描述处理器，后者关注内核是否认定该处理器具备可使用的启动基础。

ACPI 路径使用对应的处理器表描述完成相同目标。不要把设备树的属性名硬套到 ACPI 环境；硬件身份映射及掩码语义可以复用，而描述来源和 enable-method 选择由对应平台路径处理。

### 3.2 启动操作的抽象

CPU 操作集将通用 ARM64 多核初始化与具体启用方式分离。cpu_ops.c 中 cpu_read_enable_method 获得平台描述的方式，init_cpu_ops 查找对应实现并按逻辑编号记录。缺少方法或者无法匹配受支持的方法，都会阻止该次级核心完成初始化。此处需要区分初始化、准备和真正启动三个层次：初始化建立软件侧操作对象，准备阶段检查或配置启动前提，实际启动才尝试让其余核心执行内核代码。操作集抽象可使通用流程不必硬编码每一种固件或启动协议，但并不意味着所有 SoC 在固件层都使用完全相同的底层动作。

PSCI 是其中重要的固件接口体系；本篇只把它视为次级 CPU 的一种启动及电源管理接口，不展开 SMC/HVC 参数与固件返回值。也不能因为采用 PSCI 就把所有休眠、唤醒、关机及系统状态切换理解成同一个 CPU 启动函数的变体。后续专题需要分别追踪 CPU_ON、CPU_SUSPEND 和系统级 suspend 的调用约束与电源状态边界。

## 4. CPU 掩码：内核的状态集合而非 CPU 数量

cpumask 是表示逻辑 CPU 集合的数据结构，以位图为基础。位的下标是逻辑编号，置位表示一个具体集合中的成员。这样的设计支持快速判断 CPU 是否属于某集合、求交集、枚举成员和统计成员数量。驱动配置 IRQ affinity、工作队列选择执行目标、调度器选择迁移目标时都可能使用这一抽象，但它们选择的集合及持锁条件不一定相同。

| 掩码 | 语义 | 生命周期 |
|---|---|---|
| possible | 本次启动期间可能参与系统的逻辑 CPU | 启动发现后固定 |
| present | 当前确认存在/已完成相应准备的 CPU | 平台热插拔支持决定是否变化 |
| online | 已在线、可供内核调度等服务使用的 CPU | 启动、上下线时变化 |
| active | 可以作为调度迁移目标的 CPU | 调度激活和下线阶段变化 |
| enabled | 允许被带上线的 CPU | 与平台启动约束有关，不能等同于 online |

正常稳定状态下，online 是 present 的子集，present 是 possible 的子集；active 与 online 在多数稳定状态一致，但热插拔过渡期间不能假设完全相同。CPU 已经开始执行内核代码，仍可能没有走完调度器迁移激活所需的状态。反过来，下线时也要在停止核心之前逐步撤销它承接新任务的能力。若所有模块只判断 online 而不考虑实际 API 契约，就可能将工作送往正在退出服务的 CPU。

启动 CPU 在通用 boot_cpu_init 中首先被标记为 online、active、present、possible，保证初始化代码拥有可工作的基础 CPU。次级处理器不是一次性设置所有状态，而是依次确认身份、准备和启动。ARM64 smp_prepare_cpus 初始化拓扑并处理启动核的 NUMA 信息，然后当 max_cpus 不为零时枚举 possible 集合。它跳过当前处理器，获取对应操作集，调用 cpu_prepare；只有成功才设置 present。这意味着核心可能已经进入 possible 集合，却因为准备步骤失败而未加入 present。

在通用 CPU 上线流程中，cpu_up 首先判断 possible，检查相关 NUMA 节点是否能上线，进入 CPU map 更新串行化后还会检查热插拔是否禁用和启动许可等条件。_cpu_up 进一步持有 CPU 热插拔写锁并确认 present，然后根据当前热插拔状态决定是否已有足够进展。核心准备、状态机以及体系结构启动由不同层共同完成，而不是用户态写一个数字就直接唤醒处理器。

例如，用户空间看到 possible 为零到七、present 为零到三、online 为零到一。优先解释为：八个逻辑编号已获得可能使用的资格，四个已进入存在集合，当前真正在线两个。此时绝不能直接宣布六个物理核心损坏。应查看固件描述、操作集初始化、准备失败、启动参数及热插拔策略；这些证据能进一步区分配置限制和真实故障。若 present 为八核而 online 只有四核，则优先追踪后续启动、运行时下线和策略，不应再从头怀疑 DT 中核心数量。

### 4.1 迭代和并发契约

典型读取方式使用 for_each_possible_cpu、for_each_present_cpu 或 for_each_online_cpu，而非写一个从零到核数减一的循环。前者理解位图的真实成员关系，可以适配稀疏编号及不同配置。对于在 CPU 热插拔期间必须保持在线集合稳定的操作，需使用 CPU hotplug 读侧保护，但不能机械地在所有上下文中加锁：该保护可能睡眠，应确认调用路径允许睡眠、没有持有冲突锁，也需要避免在相应热插拔回调中形成锁递归。

```c
/* 示意：在允许睡眠且符合锁顺序的普通进程上下文 */
cpus_read_lock();
for_each_online_cpu(cpu) {
    /* 仅访问当前契约允许访问的每CPU资源；
       需要跨核执行时使用具有明确上下文约束的内核API。 */
}
cpus_read_unlock();
```

kernel/cpu.c 的 set_cpu_online 对 online 位进行测试并置位或清除，根据原先状态调整原子计数。重复设置同一状态不会重复累计。然而计数原子并不保证调用者读取掩码与计数得到同一个瞬间的完整一致快照。两个动作之间可以被别的观察者看到中间状态，源码注释也明确提醒未与热插拔序列化的读者不能据此获得保护。设计调试采集工具时可以多次采样并标明时间；设计内核算法时若要求一致性就必须依据正式锁契约。

## 5. 全局初始化、每 CPU 数据与次级启动顺序

启动核执行 start_kernel 时，先建立自身身份及掩码，再进入 setup_arch。在后续通用初始化中，setup_nr_cpu_ids 计算编号范围，setup_per_cpu_areas 组织每 CPU 区域，smp_prepare_boot_cpu 和 boot_cpu_hotplug_init 完成启动核相关准备。调度器早期初始化允许单核环境先运行，但此时完整的 SMP 拓扑和所有核心尚未建立。内核不能在次级核心尚未取得可用栈和正确执行上下文时贸然让它访问运行队列等结构。

在 kernel_init_freeable 阶段，smp_prepare_cpus 先执行 CPU 启动准备；其后包括一些 SMP 前的 initcall，再进入通用 smp_init。kernel/smp.c 的 smp_init 初始化 idle threads 和 hotplug threads，调用 bringup_nonboot_cpus，并输出最终在线 CPU 数量等信息。接下来 sched_init_smp 建立调度器的 SMP 运行配置。这条时间线与 Day 004 的 initcall 学习直接衔接，也解释了为什么在不同初始化阶段使用相同的 CPU 遍历函数，会看到不同集合。

每 CPU 数据是为减少共享状态竞争而使用的基础技术。常见设计为每个逻辑 CPU 保留独立实例，核心通常就近访问自身实例，减少多个执行者争用同一缓存行。早期内核需要根据 possible 范围规划这些内存，而不是每次 CPU 热插拔临时创建完全不同的编号体系。应区分每 CPU 变量的内存已经存在和某个模块已经为当前上线周期完成初始化。地址有效不代表回调、定时器、工作队列及本地硬件已就绪，需要状态机制明确建立和撤销这些依赖。

对于在当前 CPU 上访问每 CPU 变量的代码，还需要考虑任务抢占和迁移。如果某段代码先读取当前处理器编号，再在未保证不会迁移的情况下使用这个编号访问所谓本地数据，后续可能已经运行到另一个核心。应根据访问方式选用相应 API 及抢占保护。与中断交互的每 CPU 数据还可能需要处理本地中断并发。每 CPU 不等于无需同步；跨核访问同一个 CPU 的实例仍然可能产生竞争，而且缓存行布局不佳时仍可能出现伪共享。

ARM64 的 __cpu_up 与 secondary_start_kernel 体现了主核和次级核的交接。前者写入次级启动所需的 idle 任务，设定早期状态后调用 boot_secondary，再等待 cpu_running completion，最长等待五秒；成功判断依赖 CPU 是否真正在线，而不是固件请求是否已经返回。次级核心进入 C 入口后建立 active_mm，撤销阶段性身份映射，按平台初始化中断相关设施，报告 RCU 启动状态并检查 CPU 能力。随后保存 CPU 信息、拓扑及其他必要状态并通知通用启动机制。若能力不兼容或早期启动失败，不能强行把 CPU 标为 online。

这也揭示出两类并发保障：一种用于发布启动信息，使另一处理器得到完整初始化的上下文；另一种用于告知主核次级处理器已达到可用状态。completion 属于后者的重要同步机制，不能被一个无序的普通整数轮询替代。具体启动数据、屏障及缓存维护必须结合汇编和 PSCI 路径核对，不能仅从某个 C 函数推导全部处理器可见性保证。本篇不替代后续对相关架构原语的逐行分析。

## 6. 拓扑不是硬件编号的简单分组

调度器除了知道有哪些 CPU，还需要知道哪些核心共享资源、是否属于同一簇或封装，以及容量可能存在的差异。Linux 通用 arch_topology 提供相关信息管理；ARM64 在 smp_prepare_cpus 阶段调用 init_cpu_topology，随后为启动核存储拓扑。drivers/base/arch_topology.c 里的初始化先重置拓扑，再尝试解析 ACPI 或设备树信息。如果解析遇到错误，会丢弃不完整结果，避免错误的半成品拓扑直接影响系统，并保留体系结构早期缓存探测的机会。store_cpu_topology 则负责根据已有或回退信息建立对应 CPU 的拓扑表示。

硬件亲和性身份可以帮助识别核心，但不一定充分表达共享缓存的边界或不同微架构性能特征。特别是大小核设计，不能仅凭逻辑编号小或大判断某个核心是高性能还是高能效；编号顺序由固件描述及内核映射决定。正确的工程方法是结合 sysfs 的 topology、cache、调频策略以及平台实际容量信息判断。用户任务的 affinity 只是限制可选 CPU 的集合，调度器仍会在集合内部根据负载及策略选择执行目标。

还要区分 NUMA 与 CPU cluster。NUMA 描述访问内存的局部性，cluster 更侧重处理器组织及可能共享的资源，不是术语替换关系。有的车载 SoC 即使拥有多个 CPU cluster，内核仍可能只呈现一个 NUMA 节点；虚拟机也可能采用与真实硬件不同的拓扑。判断跨核性能问题应同时观察调度迁移、缓存活动、IRQ 亲和性和访问局部性，不能仅从 cluster 数量得出结论。

## 7. 车载 Linux、Android 与虚拟化工程应用

对 Android GKI/BSP，首先确认实际运行的内核版本及厂商配置，不能直接把本文 stable 标签的代码行号当成 Android vendor tree 的行号。GKI 是通用内核与模块接口约束，平台的固件、设备树及电源实现仍可能影响可用核数。CPU 可用性问题要先确认是 guest 还是宿主系统的观察结果：Hypervisor 配置四个 vCPU 时，guest 只看到四核是可能的正常结果，Android 应用无权通过 sysfs 让宿主额外分配物理 CPU。

遇到冷启动偶发掉核，先保存完整启动日志以及 possible、present、online 三个集合。若 possible 就减少，关注设备描述、配置上限与操作集初始化；若 possible 完整但 present 减少，关注准备阶段；若 present 完整但 online 减少，核对 maxcpus、次级启动日志与是否有运行时下线；如果三者都正常而业务只在少数核心上运行，进一步检查任务 affinity、cpuset、调频策略以及负载均衡。此故障树可以把涉及 bootloader、固件、BSP、调度器和 Framework 的问题分别分配给相应负责人，避免团队在错误层次长期反复修改。

对于 Android 的高负载与休眠唤醒问题，CPU online 集合仅是操作系统可用处理器列表，不能作为 SoC 实际功耗状态的唯一指标。空闲核心可以保持 online 并进入低功耗空闲态；离线核心是否真正断电取决于具体平台实现。系统挂起更涉及设备、电源域、唤醒源和固件等其他机制。对 Yocto 车载 Linux 同样要评估服务的 CPUAffinity、cgroup CPU 控制配置以及 IRQ affinity，而不是在业务层多开线程就以为一定能够利用全部核心。任何跨域电源设计，都应分别观测 AP 的操作系统状态、固件接口结果和外部控制器记录。

## 8. 实验：用 ARM64 QEMU 建立可复现观察

实验未执行。要求一台可运行 qemu-system-aarch64 的 Linux 构建环境、ARM64 交叉编译器和已准备的 ARM64 rootfs。内核启用适用的 SMP、CPU hotplug、sysfs、串口控制台及 rootfs 所需驱动。可在 MacBook Pro 的 Linux 虚拟机采用同样步骤；不要在 macOS 宿主直接寻找 Linux 的 sysfs。

```bash
tar -xf linux-6.12.121.tar.xz
cd linux-6.12.121
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- defconfig
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- -j"$(nproc)" Image
# rootfs.cpio.gz 为事先准备的可启动 ARM64 initramfs
qemu-system-aarch64 -machine virt -cpu cortex-a57 -smp 4 -m 2048 \
  -kernel arch/arm64/boot/Image -initrd rootfs.cpio.gz \
  -append 'console=ttyAMA0 rdinit=/bin/sh' -nographic
```

在 guest shell 内确保 proc 与 sysfs 已挂载，然后记录如下项目：

```sh
mount -t proc proc /proc
mount -t sysfs sysfs /sys
cat /proc/cmdline
cat /sys/devices/system/cpu/possible
cat /sys/devices/system/cpu/present
cat /sys/devices/system/cpu/online
cat /sys/devices/system/cpu/offline
dmesg | grep -Ei 'Booting Linux on physical CPU|SMP|CPU[0-9]|psci|topology'
for d in /sys/devices/system/cpu/cpu[0-9]*; do
  echo "$d"
  for f in core_id physical_package_id core_siblings_list thread_siblings_list; do
    test ! -r "$d/topology/$f" || cat "$d/topology/$f"
  done
done
```

第一轮不添加新的 CPU 数限制；四个虚拟处理器正常启动时预计三个主要集合都覆盖四个逻辑编号。随后将 QEMU 的 append 参数增加 maxcpus=2 并重新启动，比较可能集合与在线集合；若平台支持，应观察启动时在线数量受限，但可能集合不必减少。对比 nr_cpus=2 的效果，预期可能编号范围也会受到限制。注意两个参数作用阶段不同；真实结果取决于当前配置和固件描述，不要把预期结果当作已经采集的实测记录。

仅在可丢弃的测试 guest 中，确认 CPU1 的 online 文件可写、其他核心在线且没有重要任务绑定后，尝试通过写入零和一观察下线与重新上线；不要在量产设备直接执行。每次操作后重新记录三个掩码及日志。验收条件是能解释每个掩码为何变化或不变化、能区分启动限制与运行时离线，并能将至少一条内核日志回溯至本文的固定标签文件。若操作返回错误，应记录错误文本和配置，而非将失败从实验报告删除。

## 9. 故障定位清单和复习

| 症状 | 首查对应阶段 |
|---|---|
| DT 有核心节点但 possible 数小 | 硬件身份校验、重复值、编号上限、操作集初始化 |
| possible 正常而 present 少 | smp_prepare_cpus、cpu_prepare、nosmp |
| present 正常但 online 少 | 启动上限、次级启动错误、能力匹配、CPU hotplug |
| online 正常但应用无法绑核 | 进程 affinity、cpuset、权限及在线状态 |
| 拓扑信息异常 | DT/ACPI 拓扑解析、回退、虚拟机 CPU 配置 |

复习：为什么逻辑 CPU 零不一定是物理编号零？为何 nr_cpu_ids 不能用来替代在线核数？次级核心在哪两个准备阶段分别加入 possible 和 present？为什么读取原子在线计数仍不能保证得到稳定的在线集合？如果某个核心已启动却无法通过能力检查，为何不能将其直接标为在线？为什么 Android guest 的全部 CPU 在线也不能说明宿主 SoC 没有进入低功耗？

学习建议是先自己画一遍从硬件身份到调度器可用核心集合的状态转换，再用实验验证至少两种启动限制的差别。下一篇 Day 005-B 将沿本篇入口继续检查 PSCI CPU_ON、次级汇编入口、启动数据发布、完成通知和失败分支；Day 005-C 再建立 CPU hotplug、低功耗状态和车载故障诊断的完整关系。
