# Day 005-B｜PSCI CPU_ON：次级处理器启动、执行上下文与并发握手

> 固定版本：Linux v6.12.121，ARM64。正文研究基于同标签 stable 镜像，官方压缩包签名及哈希未独立核验。实验为可执行方案，尚未实测。承接 [Day 005-A](Day-005-A-smp-architecture.md) 的 CPU 身份与掩码，本篇追踪从 Linux 请求启动次级处理器，到该处理器安全进入 idle 任务的完整过程。下一篇讨论下线、低功耗及系统故障。

## 1. 先建立一个正确的启动模型

多核启动有两个彼此相关但不能混为一谈的参与者。启动请求一侧通常是已经在线的处理器，它拥有正常运行的内核环境，能够查找目标 CPU 的逻辑编号、准备 idle 任务、调用固件接口并等待结果。目标处理器一侧可能刚从复位或平台定义的等待状态释放，初始寄存器、地址转换、中断等环境尚未符合普通内核代码的运行要求。目标侧需要首先通过体系结构入口恢复执行环境，再向通用 CPU 热插拔状态机报告其进展。

不少平台实现使用 PSCI，即处理器电源状态协调接口，作为操作系统与平台固件的接口。它抽象处理器开启、关闭、低功耗以及某些系统级电源操作。PSCI 的价值在于标准化调用约定，而不是保证所有芯片内部电源控制器的实现一致。一个固件返回成功的请求，不能直接证明目标核心已完成 Linux 初始化；一个核心能够执行固件提供的入口，也不能直接证明它支持启动核已建立的全部体系结构能力。

因此必须分别观察四道关口：目标 CPU 经过发现与准备，启动请求被固件接受，目标核心成功执行 Linux 的次级入口，最后通用热插拔流程完成调度相关的上线状态。把其中任一阶段的成功当作全部成功，都会让多核启动问题难以归因。尤其在车载虚拟化环境，同一组 PSCI 调用可能首先由虚拟化层处理，guest 的目标 CPU 只是虚拟处理器，宿主物理核心的功耗状态需要另一个观察通道。

```mermaid
sequenceDiagram
    participant BP as 在线控制CPU
    participant HP as CPU hotplug core
    participant F as PSCI固件或虚拟化层
    participant AP as 次级CPU
    BP->>HP: 目标CPU上线
    HP->>BP: __cpu_up(cpu,idle)
    BP->>BP: 发布启动任务和初始状态
    BP->>F: CPU_ON(hwid, physical entry)
    F-->>BP: 请求返回值
    F->>AP: 释放处理器到secondary_entry
    AP->>AP: 初始化EL/MMU/任务上下文
    AP->>AP: secondary_start_kernel
    AP->>AP: 校验能力、初始化局部服务
    AP-->>BP: online位与completion
    AP->>HP: AP_ONLINE_IDLE
    HP->>AP: 后续hotplug回调
```

## 2. 源码地图与阅读顺序

| 固定版本文件 | 阅读关注点 |
|---|---|
| [arch/arm64/kernel/smp.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/smp.c) | __cpu_up、boot_secondary、secondary_start_kernel、cpu_die_early |
| [arch/arm64/include/asm/smp.h](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/include/asm/smp.h) | secondary_data、启动状态、屏障 |
| [arch/arm64/kernel/psci.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/psci.c) | cpu_psci_ops、cpu_psci_cpu_boot |
| [drivers/firmware/psci/psci.c](https://github.com/gregkh/linux/blob/v6.12.121/drivers/firmware/psci/psci.c) | 调用约定、固件返回值转换 |
| [arch/arm64/kernel/head.S](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/head.S) | secondary_entry、secondary_startup、__secondary_switched |
| [kernel/cpu.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/cpu.c) | bringup_cpu、notify_cpu_starting、cpuhp_online_idle、_cpu_up |

官方源码入口：[kernel.org v6.12.121](https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.12.121.tar.xz)。实际核验以上六个镜像文件。阅读时建议同时打开控制侧 C 文件、固件适配 C 文件和目标侧汇编文件；不要只从某个函数入手便推断整个执行时序。

## 3. Linux 控制侧：从状态机到体系结构启动

通用 CPU 上线流程首先检查目标编号是否属于 possible 集合，目标关联节点是否具备上线条件以及热插拔许可。随后在 CPU map 更新与热插拔写侧的串行化约束下，检查目标 CPU 是否 present，并查看每 CPU 热插拔状态。这样的检查并非冗余：用户可能对同一个 CPU 重复提交上线请求，系统可能正在 suspend 或恢复，平台也可能限制某些 CPU 的运行状态。若状态已经达到要求的目标，重复请求应当不会再启动相同的核心。

在目标离线、需要重新进入启动流程时，通用代码取得该 CPU 的 idle 任务，针对上一轮上线留下的栈状态进行必要清理或重新设置。每个核心需要自己的 idle 任务，这是因为核心即使没有普通进程可运行，也必须有一个合法的当前任务和内核栈。简单地让次级 CPU 与启动 CPU 共用当前任务，会破坏任务上下文及每 CPU 关联。idle 任务的存在使后续的抢占、调度与中断逻辑可建立在一致的内核执行模型上。

在本标签通用代码的非并行启动分支中，bringup_cpu 先取得目标状态和 idle 任务，经过是否允许启动的检查，再获取稀疏 IRQ 锁。锁用于防止相关 IRQ 描述符在核心启动期间被分配或释放；某些体系结构必须在此阶段处理本地中断相关资源，因此不能简单删除锁以减少等待。随后调用体系结构的 __cpu_up。待其返回成功后，仍有通用的目标核同步与等待 online idle 阶段，并根据目标状态决定是否唤起 CPU hotplug 线程继续执行后续回调。编译配置可能选择并行带核机制，本篇只把核验到的普通分支作为主线，不能据此推断所有体系结构采用同一全局启动数据。

ARM64 的 __cpu_up 将目标 idle 任务指针写入 secondary_data.task，使用 update_cpu_boot_status 将状态标记为 CPU_MMU_OFF，之后 boot_secondary 根据目标 CPU 的操作表调用 cpu_boot。如果没有相应方法，返回不支持操作。固件请求返回错误时函数立即向上报告；返回成功才开始等待 cpu_running completion，等待上限为五秒。源码判断最终是否成功时使用 cpu_online，而不是单纯检查等待函数是否收到信号，这体现了真正的上线状态才是控制侧的验收条件。

### 3.1 secondary_data 生命周期与复用风险

在这个 ARM64 标签中，secondary_data 结构主要有两个字段：task 是交给次级启动入口的任务指针，status 是控制侧与目标侧沟通启动进展及失败原因的状态字段。这里没有一个独立的栈地址字段供我们直接传递，栈与其他任务环境由后续汇编宏依据任务对象建立。其他版本可能有不同布局，因此阅读历史博客的结构定义必须与当前标签核对。

secondary_data 是具体启动协议的一部分，不能随意当作公共跨核消息邮箱。假设两个启动请求没有正确的序列化约束，同时覆盖 task，一个目标核心就可能误用另一个核心的 idle 任务，从而污染栈与每 CPU 状态。即使指针字段的单次读写具有原子性，也不能自动实现对请求和目标核心的正确归属。代码需要同时满足生命周期、执行次序和跨核可见性三项约束。控制侧的状态机及启动机制管理请求次序，体系结构的发布与读取协议负责使目标侧获得所需的数据。调试发现 task 指针异常，应首先查是否走错启动入口、是否有延迟到达的核心或是否破坏了原有串行化，而不应直接将变量改为普通每 CPU 数组后期望它自然修复。

还应理解失败时清空指针的防护。若固件返回成功但目标 CPU 超过时限未上线，控制侧会将 secondary_data.task 清空；汇编启动侧读取任务指针后若发现为空，将转入 secondary_too_slow 分支。这避免了部分迟到的目标核心继续使用已不再由当前请求持有的任务上下文。整个失败协议与状态机有关，不能把这一防护理解为消除所有固件或者电源控制异常的万能措施。

## 4. PSCI 操作表：硬件标识和物理入口

在上一课的 CPU 枚举阶段，内核通过 CPU 操作集抽象平台启动方式。对于 PSCI 方式，arch/arm64/kernel/psci.c 定义 cpu_psci_ops，准备函数检查固件接口中是否存在 cpu_on 操作。真正的启动函数 cpu_psci_cpu_boot 计算 secondary_entry 的物理地址，并把逻辑编号通过 cpu_logical_map 转换为目标亲和性身份，再调用 psci_ops.cpu_on。这是一个关键的层次边界：Linux 内部所用的逻辑 CPU 编号不能直接作为固件目标，内核虚拟地址也不能直接当作尚未开启 MMU 的次级处理器入口。

以下是逻辑示意，不是独立可编译补丁：

```c
/* 启动参数的两个地址空间 */
target_hwid = cpu_logical_map(cpu);
entry_pa = __pa_symbol(secondary_entry);
ret = psci_ops.cpu_on(target_hwid, entry_pa);
```

固件驱动层根据 PSCI 版本选择相应的函数编号。较早的 PSCI 版本可使用平台描述提供的函数编号，零点二版本路径使用标准编号包装 CPU_ON，再由 __psci_cpu_on 调用 invoke_psci_fn：目标亲和性身份作为第一个调用参数，物理入口作为第二个参数，第三个参数在当前 Linux 调用中为零。根据平台选定的 conduit，封装最终执行 SMC 或 HVC 的 SMCCC 调用，并取返回结果。物理硬件与虚拟平台选择哪种 conduit，应依据平台描述与实际固件接口，而不是在 Linux 中任意互换。

PSCI 返回码还会转换成 Linux 错误码。在当前标签 psci_to_linux_errno 中，成功变成零，不支持变成 EOPNOTSUPP，非法参数和非法地址变成 EINVAL，拒绝请求变成 EPERM，其他未单独处理的错误亦回落到 EINVAL。因此 Linux 日志中的 EINVAL 只表示内核对某类固件错误的归纳，并不必然说明目标 CPU 的设备树 reg 属性错了。若需要进一步定位，应在具备支持的调试版本上关联固件侧原始错误以及发送参数，避免仅在最上层重复打印转换后的错误。

固件可以根据目标 CPU 当前状态、资源可用性或安全世界约束拒绝请求。在一些平台上，可信执行环境还承担特定处理器的常驻职责，不过对于 PSCI 上下线的具体限制应查看对应操作和平台实现。普通用户空间不应该直接绕过内核调用固件电源接口来试图强制上线某核心。绕过 Linux 的资源与状态机可能造成设备中断、调度器和物理运行状态互相矛盾。

## 5. 目标处理器汇编入口：为什么不能直接进入 C

目标核心被释放后先执行 head.S 中的 secondary_entry。该入口将初始参数设为约定值，经 init_kernel_el 规范异常级相关环境，然后进入 secondary_startup。它保存进入内核时的启动模式，在特定虚拟地址配置下执行能力检查，再调用 __cpu_setup 初始化体系结构状态，取得内核页表与恒等映射页表地址，调用 __enable_mmu 启用地址转换。之后读取 __secondary_switched 的虚拟入口并跳转到该处。

这一步体现了虚拟地址和物理地址的交接：固件提供的是物理执行起点；而常规 Linux 内核编译布局采用虚拟地址，需要借助恒等映射完成开启转换过程，随即切换到稳定的内核虚拟执行地址。异常级、寄存器配置、页表粒度、地址位数与 CPU 能力不匹配，都可能在普通日志设施尚不可用时造成失败。因此仅仅在 secondary_start_kernel 增加 printk，并不能捕捉所有失败核心的执行进度。若日志中始终没有该函数入口的证据，需要查看更早的 CPU 状态记录、固件跟踪及配置这几个来源。

__secondary_switched 保存启动模式并完成 EL2 相关收尾，清除早期启动状态，安装异常向量并使用指令同步屏障使相关寄存器变更生效。随后从 secondary_data 的任务偏移取得指针，若为空则转至迟到处理分支；若不为空，init_cpu_task 为当前处理器建立任务相关执行环境。支持并启用指针认证的编译配置还会进行该 CPU 的认证密钥初始化。最后调用 C 入口 secondary_start_kernel。由于这之后不应正常返回到汇编调用点，源码在调用后设置了异常保护。

应特别区分指令同步与数据同步。这里异常向量寄存器后的 ISB 用于同步处理器后续指令执行环境，而启动状态字段的 DSB 用于保障对应数据写入达到规定可见性。它们都属于体系结构同步原语，却不是可任意置换的同一种屏障。若要对屏障做精确的内存模型论证，还得分析 shareability、访问类型、前后指令以及硬件启动协议；不能因为代码包含一个 DSB，就断言任意共享数据在任意核心上都具备任意形式的顺序保证。

## 6. 目标侧 C 入口：哪些状态必须在上线前完成

secondary_start_kernel 取得本处理器硬件身份，结合 idle 任务已有上下文得到逻辑 CPU 编号。它为共享内核地址空间的活动内存上下文增加引用，并将 current 的 active_mm 指向 init_mm。随后撤销用于早期启动的恒等映射，按系统配置初始化中断优先级屏蔽，并向 RCU 报告 CPU 启动，使后续相关操作有正确的生命周期依据。

接着执行本地 CPU 能力检查。启动核及系统早期阶段可能已经建立某些全局能力假设。如果某个次级 CPU 不具有这些必需能力，内核不能让它继续执行依赖不支持指令或地址格式的代码。这里正确的故障处理往往是拒绝该 CPU 上线，而不是吞掉错误、随意修改 online 位。对采用异构核心的 SoC，应从处理器能力兼容性以及固件启动模式检查问题，而不能默认所有内核特性可直接在所有集群执行。

在通过检查后，代码按操作集存在情况执行 cpu_postboot，保存 CPU 信息以及拓扑，再通过 notify_cpu_starting 执行通用状态机到启动阶段所需的回调。源码注释将 GIC 与定时器等初始化与这个阶段联系起来；不能把所有中断控制器操作都理解成在这个单一函数内部直接完成，因为真实实现还依赖已注册的子系统回调。之后建立 IPI 与 NUMA 信息，输出次级处理器启动日志。处理器间中断是跨 CPU 调度与函数调用的重要机制，其资源未就绪前不能作为普通在线 CPU 的等价替代。

在成功路径末尾，目标侧先更新 CPU_BOOT_SUCCESS，再设置 online 位，然后 complete cpu_running。这一顺序非常重要：控制侧被唤醒时需要能够据 online 集合判断成功，而不是看到通知却仍缺少启动完成所需状态。接下来目标侧恢复适当的 DAIF 处理器异常屏蔽状态，进入 cpu_startup_entry，向通用热插拔框架报告 CPUHP_AP_ONLINE_IDLE。后续的 hotplug 线程回调仍可能是调度完全激活的必要步骤。online 位和最终 CPUHP_ONLINE 状态不是相同的验收边界。

## 7. 并发协议和错误状态

update_cpu_boot_status 使用 WRITE_ONCE 写入状态，再执行 dsb(ishst) 保障该更新的可见性。WRITE_ONCE 避免编译器把该次访问按普通优化规则合并、重复或拆解成不期望的访问方式，但不能单独充当完整的跨核心同步方案；数据同步屏障提供体系结构层面的排序和完成约束。控制侧在失败分析中读取状态使用 READ_ONCE。completion 则不是简单的状态变量历史记录，而是一种等待者与完成者之间的内核同步机制。不要使用紧密轮询普通整数替代现有 completion，特别是可能要等待较长时间的控制侧进程上下文。

这些机制解决不同问题。第一，启动任务和状态数据必须在目标侧需要的时候已经有效发布。第二，状态机需要知道目标是否正在启动、已上线或已失败。第三，其他参与者必须看到一套满足协议的资源生命周期。一个变量使用原子访问不能替代整个协议，单个内存屏障也不能保护结构体指针生命周期。若驱动热插拔回调还持有与启动请求冲突的锁，启动侧可能无法进入完成通知；这时观察到的超时只是表象，需要从相互等待的上下文分析。

| 状态 | 含义及定位重点 |
|---|---|
| CPU_MMU_OFF | 初始状态；超时后继续查看早期启动记录 |
| CPU_BOOT_SUCCESS | 体系结构成功路径更新，仍需检查完整状态机 |
| CPU_KILL_ME | 目标侧准备离开；控制侧尝试同步确认 |
| CPU_STUCK_IN_KERNEL | 目标不能正常离开，检查额外原因位 |
| CPU_PANIC_KERNEL | 目标发现致命不兼容，引发系统 panic |

__cpu_up 在超时且目标未 online 时先输出失败日志，清除等待使用的任务指针，再检查 secondary_data.status；处于初始状态时检查 __early_cpu_boot_status。根据状态位可区分未知状态、目标主动退出、滞留内核及致命配置。额外原因位可以指示五十二位虚拟地址不支持或页表粒度不支持。源码维护有核心滞留统计，不能把此类失败简单视为已经关闭处理器。cpu_die_early 会标记目标不存在，向 RCU 报告其不再参与，并在支持的情况下尝试平台关闭机制，否则进入停驻循环。停止 Linux 调度与物理核心安全释放是两个不同事件。

## 8. 工程实验及故障归属

以下实验承接 Day 005-A 的 QEMU ARM64 guest。实验未运行，不声称获得实测时序。建议分别保存正常启动及限制 CPU 数量的完整串口日志，选用同一内核、同一 rootfs，唯一变量是 QEMU 的 CPU 配置或命令行 CPU 启动限制。

```sh
# guest
cat /proc/cmdline
cat /sys/devices/system/cpu/possible
cat /sys/devices/system/cpu/present
cat /sys/devices/system/cpu/online
dmesg | grep -Ei 'PSCI|SMP|Bringing up|Booted secondary|failed to boot|failed to come online|CPU.*stuck'
zcat /proc/config.gz 2>/dev/null | grep -E 'CONFIG_(SMP|HOTPLUG_CPU|ARM_PSCI_FW|FUNCTION_TRACER|DYNAMIC_DEBUG)='
```

正常情况下，应能看到固件接口相关日志、多核启动阶段以及次级处理器的启动记录。限制启动核心数后，可能集合与在线集合的差异要根据参数及平台解释，而不能作为故障注入成功的证明。如果要观察运行时重新上线，可在测试 guest 中确定目标 CPU 支持热插拔、无关键任务绑定且仍有其他 CPU 在线，再执行下线与上线操作。记录请求开始和返回时刻、日志以及在线集合，不将用户态命令耗时直接当作固件 CPU_ON 的耗时。

若系统开放 ftrace 并且目标函数列在 available_filter_functions 中，可以从运行时热插拔复现中观察 bringup_cpu、__cpu_up 或 PSCI 包装函数。部分早期或 notrace 函数不支持普通函数跟踪，不能强行要求每个入口都出现在跟踪记录。需要观测早期启动阶段时，使用专门构建的内核调试记录及平台固件跟踪更合适。完成实验的验收是从日志区分固件拒绝与固件接受但目标未上线、能够解释目标进入 idle 状态的意义，以及能画出至少一个上层回调与架构入口之间的依赖。

对于车载 Android BSP，真实产品应把以下证据分层保存：启动时生效的 DTB 或 ACPI 描述、内核与模块版本、PSCI 接口版本及返回结果、部署环境的宿主与 guest 拓扑、CPU masks、启动状态码和后续调度状态。若 guest 收到固件错误，需判断虚拟固件是否转发给真实安全固件；若日志显示能力不匹配，需要核对 guest 暴露的体系结构特性和所有 vCPU 是否一致。不能用 Framework 层的 CPU 指标替代启动入口证据。对于 Yocto 平台，可以在早期日志归档中加入这些系统视角，形成跨开发、集成和量产团队一致的故障归属标准。

## 9. 复习与下一篇

- 为什么 PSCI 目标参数需要由逻辑 CPU 编号转换成硬件亲和性身份，而入口又必须是物理地址？
- 为什么 CPU_ON 返回零后还要等待 completion 并判断 cpu_online？
- secondary_data 的指针与状态分别承担什么责任？迟到的核心如何被识别？
- 次级处理器为什么必须先经过异常级及 MMU 初始化、再进入 C？
- 为什么 online 位不等同于完整 CPU hotplug 状态成功？
- 如何区分 WRITE_ONCE、DSB、ISB 和 completion 的作用？

下一课 [Day 005-C](Day-005-C-hotplug-power-debug.md) 从 CPU 下线进入相反方向的状态机，并把 CPU 空闲、热插拔、系统挂起、固件电源状态区分开，为后续 AAOS/Yocto 休眠唤醒专题建立基础。
