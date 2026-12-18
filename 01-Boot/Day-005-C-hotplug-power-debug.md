# Day 005-C｜CPU Hotplug、CPU Idle、PSCI Suspend 与车载故障诊断

> 基线 Linux v6.12.121（ARM64）。本篇在 [005-A](Day-005-A-smp-architecture.md) 和 [005-B](Day-005-B-psci-cpu-bringup.md) 基础上学习 CPU 退出服务、再次上线及低功耗路径。按固定标签 stable 镜像核验源码，未独立验证 kernel.org tarball 签名与哈希。实验方案尚未实际运行，禁止直接在有关键业务的生产设备进行下线和挂起实验。

## 1. 电源事件与可调度状态必须分开

从操作系统看，一个处理器可能在运行普通任务，也可能正在空闲、准备离线或已经离线。硬件则可能处于时钟运行、时钟门控、保留上下文的浅睡眠、需要恢复上下文的深睡眠等不同状态。整机还可能处于挂起至空闲或挂起至内存的状态。不同层使用的状态名称有重叠，但不代表可以彼此替代。

CPU hotplug 是内核管理逻辑 CPU 参与系统服务的机制，它会改变调度、中断、定时器、RCU 及其他子系统的 CPU 生命周期。CPU idle 是在线 CPU 在没有可执行工作时，根据策略进入适当的空闲状态并响应唤醒。系统 suspend 则是整个系统及设备协同的电源状态转换，通常包含用户空间处理、设备回调和平台操作，不能只靠判断某个 CPU 是否离线作结论。PSCI 为处理器及平台电源动作提供标准接口，却不代替 Linux 的任务调度与设备协调过程。

| 机制 | 内核逻辑关系 | 典型固件路径 |
|---|---|---|
| CPU 上线 | 加入系统在线集合并完成子系统初始化 | CPU_ON |
| CPU 下线 | 迁移工作、撤销服务，最终请求退出 | CPU_OFF |
| CPU Idle | CPU 仍在线，任务可在唤醒后调度 | CPU_SUSPEND 或其他空闲方法 |
| 系统挂起至空闲 | 设备协同与空闲循环，非普通 CPU 下线流程 | 可依赖 CPU 空闲机制 |
| 系统深度挂起 | 通用 PM 流程与平台 suspend 操作 | 平台支持时可用 SYSTEM_SUSPEND |

在车载场景中，AP 不一定是整车电源控制的唯一主体，外部控制器、虚拟化层、安全固件、PMIC 和各个域的供电关系都可能参与。显示黑屏、Android 进入 Garage Mode、Linux 开始挂起、处理器进入深度空闲、整机按测量值达到目标功耗，这些都是不同证据。不要用一次 dumpsys 中的状态或者 CPU online 值直接判断最终物理功耗达标。

## 2. 固定源码地图

| 文件 | 核心观察点 |
|---|---|
| [kernel/cpu.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/cpu.c) | _cpu_down、takedown_cpu、take_cpu_down、状态机回滚 |
| [include/linux/cpuhotplug.h](https://github.com/gregkh/linux/blob/v6.12.121/include/linux/cpuhotplug.h) | 状态枚举与回调接口 |
| [drivers/base/cpu.c](https://github.com/gregkh/linux/blob/v6.12.121/drivers/base/cpu.c) | CPU 设备上下线接口 |
| [arch/arm64/kernel/smp.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/smp.c) | __cpu_disable、cpu_die、清理确认 |
| [arch/arm64/kernel/psci.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/psci.c) | CPU_OFF、AFFINITY_INFO、关闭限制 |
| [drivers/firmware/psci/psci.c](https://github.com/gregkh/linux/blob/v6.12.121/drivers/firmware/psci/psci.c) | CPU_SUSPEND、SYSTEM_SUSPEND |
| [drivers/cpuidle/cpuidle-psci.c](https://github.com/gregkh/linux/blob/v6.12.121/drivers/cpuidle/cpuidle-psci.c) | CPU idle 与 genpd、hotplug 交互 |
| [arch/arm64/kernel/suspend.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/suspend.c) | cpu_suspend 上下文保存逻辑 |
| [arch/arm64/kernel/sleep.S](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/sleep.S) | __cpu_suspend_enter、cpu_resume |
| [kernel/power/suspend.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/power/suspend.c) | suspend_enter、唤醒回滚 |
| [Documentation/core-api/cpu_hotplug.rst](https://github.com/gregkh/linux/blob/v6.12.121/Documentation/core-api/cpu_hotplug.rst) | 回调上下文与失败契约 |

以上十一处文件已通过 stable 镜像的固定版本读取核验。官方源码入口：[Linux 6.12.121](https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.12.121.tar.xz)。

## 3. CPU 热插拔状态机的生命周期

CPU hotplug 的状态从 CPUHP_OFFLINE 延伸到 CPUHP_ONLINE。概念上每个位置可以设置启动和撤销回调，状态前进时按顺序初始化，状态后退时逆序处理。顺序有实际意义，因为资源建立存在依赖，撤销时必须避免尚在使用某资源的上层子系统继续运行。比如先允许任务被迁移到某 CPU，之后才初始化其必要执行资源，会产生明显风险；反过来，如果撤销资源之后仍允许向该 CPU 发起工作，也可能形成无法完成的等待。

状态不是一个简单的布尔量。通用代码维护每 CPU 的 cpuhp_cpu_state，其中当前状态和目标状态决定还需执行哪些回调，hotplug 线程也通过该对象获知需要执行的工作。状态可能停留在中间边界，尤其回调失败或工具对测试状态发起请求时更应注意这一点。用户态 online 文件提供简化的对外观察，但定位失败时，需要结合热插拔状态及日志判断具体在哪一步停下。

内核定义三个主要状态区段。准备区段运行在控制 CPU 上，因为目标尚未启动或已经退出正常服务；该区段上线回调允许失败，撤销回调不允许失败。启动区段运行在目标 CPU，处于关闭中断的低层初始化或退出环境，此处的前后回调均不能失败。在线区段通常在绑定目标 CPU 的 hotplug 线程中执行，开启中断并允许抢占，相应回调可以失败，框架会尽可能向先前状态恢复。写驱动回调必须知道自己所在区段，而不是只按名字中含有 online 或 offline 推测上下文。

```mermaid
flowchart TD
    A[CPUHP_OFFLINE] <-->|控制CPU: PREPARE| B[CPUHP_BRINGUP_CPU]
    B <-->|目标CPU: STARTING| C[CPUHP_AP_ONLINE]
    C <-->|目标CPU hotplug线程: ONLINE| D[CPUHP_AP_ACTIVE]
    D <--> E[CPUHP_ONLINE]
    E --> F[反向撤销服务]
    F --> G[目标CPU退出调度与中断]
    G --> H[CPU_OFF及平台确认]
```

这是一张逻辑阶段图，不是将源码所有枚举常量完整列出。特别是实际 teardown 和 online idle 边界的枚举位置，应查看 cpuhotplug.h 及具体调用路径。

### 3.1 回调设计与回滚

一个优秀的热插拔回调不仅能正常运行，还能正确处理系统已经走过部分初始化步骤的情况。假设某驱动为该 CPU 分配一组缓冲区、注册中断相关对象、最后使其可接收请求。如果第二步失败，应在返回失败前撤销第一步，不能将部分建立的对象留给下一次重试。反向回调也要处理其生命周期契约内的重复恢复或中间失败，不能假设每次撤销之前都经历所有成功步骤。框架能够管理不同状态之间的回退，却不是任意 C 函数内部资源泄漏的自动修复工具。

在源码 cpuhp_up_callbacks 中，调用范围内回调时保存先前状态，遇到错误后会重置状态，并在 can_rollback_cpu 许可的情况下反向调用回调范围。对应的下线流程亦尝试恢复相应状态。由于回滚自身也可能失败，官方文档说明某些情况需停在中间状态避免无休止重复往返。工程上应保留第一处失败、发生失败的状态名称以及回滚结果，而不是让后续清理的日志覆盖原始错误。

新增驱动的回调应尽可能幂等，区分对象存在与业务可用，在持锁条件下检查状态，明确错误路径需要释放的资源。注册 hotplug 回调时还需要辨别 API 是否会对已经在线的 CPU 立即调用 startup，避免重复启动或遗漏已在线核心。注册与注销的顺序应与驱动对象生命周期配合；如果模块卸载后回调仍保留其代码地址或设备私有数据，后续 CPU 上线可能访问已经释放的内存。

## 4. 从下线请求到关闭处理器

用户空间通过受支持的 CPU 设备接口请求下线时，CPU 子系统的 cpu_subsys_offline 调用 cpu_device_down，最终进入通用 CPU 热插拔流程。这里的 CPU 下线不是普通用户态线程暂停，而是整个逻辑处理器的可用性改变。_cpu_down 首先拒绝移除系统最后一个在线处理器，并确认目标 present。随后取得 CPU 热插拔写侧保护，设置目标状态与 tasks_frozen 等信息。后者有助于区分普通运行时上下线与挂起期间的协调环境。

如果当前状态位于目标 CPU 的 hotplug 线程管理范围，控制侧会先唤起相应工作，要求目标执行反向回调直到 teardown 边界。这个阶段可能包括解除调度参与及其他子系统资源撤销。之后 control CPU 执行更低层的清理。代码中的 takedown_cpu 首先停放目标 hotplug 线程，锁住稀疏中断资源避免迁移过程中同时分配或释放，然后通过 stop_machine_cpuslocked 让目标执行 take_cpu_down。

take_cpu_down 会调用架构 __cpu_disable；如果平台拒绝则返回错误，takedown_cpu 会解锁并恢复 hotplug 线程，使后续状态机能够尝试回滚。成功时，目标侧继续执行不能失败的 DYING 回调，并停放 stopper 线程。控制侧确认目标 CPU 不再 online，并等待 idle dead 相关同步。再执行中断、广播 tick、死亡确认以及 RCU 回调迁移等工作。注意等待对象不仅是硬件状态，还包括各种软件资源是否已经完成跨 CPU 的交接。

ARM64 的 __cpu_disable 首先经 op_cpu_disable 执行平台限制检查，随后移除 CPU 拓扑与 NUMA 关联，清除 online 位，撤销 IPI 设置并迁移该 CPU 的 IRQ。源码特别强调清除 online 之后已不能按原先正常路径调度返回。由此可见，online 位不是可以由任意模块直接设置的开关，它是软件生命周期协议的一步。若用户空间看到 online 已减少，但 IRQ 工作仍落到该核心，在正常框架下应考虑瞬态观察、平台或驱动是否绕过机制、以及采集时间是否一致。

### 4.1 PSCI 关闭策略和确认

PSCI 操作表提供 cpu_can_disable、cpu_disable、cpu_die 及 cpu_kill 等操作。cpu_psci_cpu_disable 检查 cpu_off 方法存在，并对 Trusted OS 常驻处理器返回拒绝。这是关闭之前的可预期错误，应该在目标被彻底退出服务前处理，而不是等物理关闭调用无法完成以后才处理。若生产平台某个核心被可信环境固定使用，强行改动此检查可能破坏平台的安全和运行前提。

ARM64 的 cpu_die 运行在已下线目标的 idle 任务上下文中。先退出 idle 任务的必要内存上下文，屏蔽本地异常，通过 cpuhp_ap_report_dead 告知控制侧软件边界，随后执行操作集的 cpu_die。该实现对 PSCI 调用 CPU_OFF，按约定成功关闭后不应返回；如果返回到架构 cpu_die 的后续位置，源码将其视为不可接受状态。平台关闭机制还必须满足必要的缓存维护，以免核心关闭过程中丢失脏数据。Linux 软件报告 dead 不等价于硬件电路一定已经安全关闭，需要检查平台同步能力。

控制侧 arch_cpuhp_cleanup_dead_cpu 调用操作集的 cpu_kill 核实目标是否真正离开内核可执行状态。PSCI 实现如果支持 AFFINITY_INFO，就使用目标硬件身份查询最低亲和性层级状态，在最多一百毫秒的轮询窗口内等待 OFF；查询间使用短暂睡眠，避免看到目标正在退出就错误地宣布失败。超时产生告警及 ETIMEDOUT。如果固件没有 AFFINITY_INFO，代码会接受缺少这种验证能力的情况，不能将其理解为已经通过物理状态实测。

这条路径最重要的结论是：目标 CPU 退出调度、软件死亡同步完成、固件报告 OFF、实际电源轨状态满足预期是四种不同证据。量产睡眠功耗偏高时，可能是设备域、互连或其他控制器仍活动，即使全部预定 CPU 已离线也不证明系统达到目标功耗。反之，在线 CPU 进入深 idle 也可以减少功耗，因此不能简单通过下线全部可下线核心来优化续航。

## 5. CPU Idle：保持在线的低功耗状态

CPU 空闲路径和 hotplug 最本质的区别在于 CPU 仍是操作系统的在线成员。调度器可以在工作到达后让它恢复处理任务，idle 驱动与策略选定符合平台约束的状态。进入状态之前需要评估可能的空闲时长以及退出延迟等条件；但本文不展开具体 governor 算法，后续 cpuidle 专题将专门分析其选择逻辑。不能把所有 idle 状态的使用次数简单累加后换算成整机功耗，因为各状态的共享域及真实驻留条件可能不同。

在 cpuidle-psci.c 中，普通 PSCI idle 回调使用每 CPU 的 psci_states，根据 cpuidle 索引取得平台电源状态参数，并经具有 CPU PM 和 RCU 相关约束的宏调用 psci_cpu_suspend_enter。该索引属于驱动状态数组，不代表物理电压或频率。域层次化实现还可能通过 runtime PM 管理 CPU 相关 genpd 设备，从而决定更高层域状态；s2idle 涉及对应的 genpd suspend/resume 路径而非同一套普通 runtime PM 调用。在返回时恢复相应域状态并清理每 CPU 的 domain_state，避免上一次空闲决策遗留到下一次进入。

固件驱动的 psci_cpu_suspend_enter 根据电源状态是否会丢失上下文选择两条路径。保留上下文的路径建立 cpuidle context tracking 及中断上下文保护，调用固件 CPU_SUSPEND，入口参数为零，然后恢复相关状态。可能丢失上下文的路径调用体系结构 cpu_suspend，并由 finisher 计算 cpu_resume 物理入口，交给 PSCI。此时恢复不是普通函数调用返回，而是处理器从固件指定入口重新建立执行上下文，再恢复到内核保存的状态。因此固件主动返回成功并非深度丢失上下文状态的正常恢复方式。

值得注意的是 hotplug 与 cpuidle 并非完全独立。PSCI idle 驱动注册 hotplug 相关回调，在 CPU 上线与下线过程中管理关联域设备引用或 genpd 状态；源码还根据 PREEMPT_RT 配置使用不同分支。这意味着驱动的电源域引用必须与 CPU 生命周期正确配对。若下线后仍残留引用，可能阻止共享电源域达到预期低功耗；若在 CPU 仍使用域资源时错误释放引用，则可能产生其他异常。实际诊断需要结合相关驱动日志与 runtime PM 状态，不能仅从通用框架推断每个厂商的域策略。

## 6. 系统挂起与 ARM64 上下文恢复

系统 suspend 的核心路径在 kernel/power/suspend.c。suspend_enter 经过平台准备、设备 late suspend、平台 late 准备、设备 noirq suspend、平台 noirq 准备等阶段，并按测试或唤醒条件决定是否继续。在挂起至空闲分支中进入 s2idle_loop 并经相应唤醒路径恢复；深度挂起则先禁用次级 CPU，再关闭架构相关中断，标记系统正在挂起并进入 syscore_suspend。

只有在 syscore 阶段成功且没有待处理唤醒阻止实际挂起时，才调用 suspend_ops 的 enter 方法进入平台操作。若检测到待处理唤醒，返回例如 EBUSY 并有序恢复。完成平台操作后执行 syscore_resume，恢复系统状态和中断，重新启用次级 CPU，再按逆序推进设备和平台恢复。代码使用多个标签组织错误回滚，因此并非每个失败都需要从最后阶段开始完整清理：只能撤销已经建立的状态，否则可能调用尚未执行对应 suspend 的设备 resume。

在 PSCI 固件支持的情况下，psci_init_system_suspend 检查系统挂起配置及固件特性，并注册 platform_suspend_ops，对应 enter 调用 cpu_suspend，finisher 传递 cpu_resume 的物理入口给 SYSTEM_SUSPEND。它与 cpuidle 的 CPU_SUSPEND 调用共享部分体系结构上下文保存工具，但固件函数和上层调用环境不同。不能把 enable-method 等于 psci 视为必然支持系统挂起，必须验证固件特性及实际注册的平台操作。

```mermaid
flowchart TD
    A[设备已进入初步挂起] --> B[late/noirq 与平台准备]
    B --> C{目标是否s2idle}
    C -->|是| D[s2idle_loop]
    C -->|否| E[禁用次级CPU]
    E --> F[关中断与syscore_suspend]
    F --> G{有待处理唤醒或测试条件}
    G -->|有| I[按阶段恢复]
    G -->|无| H[平台enter: 如PSCI SYSTEM_SUSPEND]
    H --> I
    D --> I
    I --> J[重新启用CPU及设备恢复]
```

### 6.1 v6.12.121 的上下文跟踪细节

当前标签中 ARM64 cpu_suspend 在入口计算 is_idle_task(current)。它保存本地 DAIF 状态，暂停函数图跟踪，以避免调用成功时不从原路径返回的 finisher 造成跟踪栈不一致。仅当当前任务是 idle task 时，才在相应位置调用 ct_cpuidle_enter 和 ct_cpuidle_exit。随后通过 __cpu_suspend_enter 保存睡眠上下文。如果该函数进入 finisher 分支，调用传入的低层操作；若 finisher 随原调用路径返回，视为失败，返回值为零时强制转换成不支持错误。正常恢复应从 cpu_resume 恢复保存的上下文，进入另一个返回分支并执行 __cpu_suspend_exit。

idle task 条件非常有价值：同一个架构 cpu_suspend 工具可以服务于普通 CPU idle 和系统挂起，而这两条入口未必具有相同的 RCU context tracking 语义。把任何 cpu_suspend 调用都作为 cpuidle 上下文处理，会将不属于 idle task 的系统挂起路径误认为普通空闲。遇到挂起相关 RCU 警告时，应同时核对当前任务身份、进入的固件操作、上下文跟踪状态及实际内核补丁，不要只因日志包含 cpu_suspend 就断定问题来自 cpuidle governor。这一结论来自当前标签源码，不主张所有历史或厂商内核都具有同一实现。

## 7. 工程诊断矩阵与车载实践

| 现象 | 优先证据 | 不应直接下结论 |
|---|---|---|
| CPU 下线返回 EBUSY、EPERM | 在线核数、hotplug 禁用、平台拒绝、回调日志 | 硬件损坏 |
| online 已减少但功耗未下降 | 固件 OFF、域引用、外部电源测量 | 内核没有下线 |
| idle 次数多但整机功耗高 | 驻留时间、退出频率、共享域状态、外设 | idle driver 必然故障 |
| suspend 进入后立即返回 | wakeup pending、唤醒源、设备回调、平台返回值 | 所有唤醒都来自 RTC |
| 深睡恢复后掉核或卡死 | 重新上线日志、PSCI CPU_ON、启动能力、IRQ 状态 | Android Framework 直接导致 |
| RCU context tracking 告警 | 当前任务、上下文状态、固定版本实现 | 无条件关闭 RCU 检查 |

对 AAOS 与 Yocto 协同的设备，建议建立同一事件的四层时间轴：业务触发与系统电源状态、Linux PM 阶段和唤醒源、PSCI/Hyp/安全固件返回值、外部 MCU/供电状态。要使用可以关联的单调时钟或经过校验的跨域时间映射，而不是将不同设备的墙钟日志直接相减。业务上一次预约唤醒在上层已经登记，并不证明 Linux 实际成功进入深度休眠，也不证明外部控制器在正确阶段触发唤醒。对于跨域系统，更应明确哪个层负责业务唤醒仲裁、哪个层实际控制供电、哪里记录最终唤醒原因。

特别是在 AP 侧 RTC 可能休眠、外部控制器提供唤醒的设计中，应把系统 wakeup source、业务唤醒需求、硬件唤醒线路和固件恢复入口分成独立观察对象。本文不假设特定芯片的外部 RTC 或 MCU 实现；对于真实平台，需要基于公开接口及经授权的板级设计确认机制。应避免在公开仓库保存私有客户日志、厂商未公开驱动或内部产品方案。

## 8. 可复现实验与验收

实验一：使用 Day 005-A 的四核 ARM64 QEMU Linux guest，确认内核提供 CPU hotplug 及可写的 CPU1 online 文件，并确保无仅绑定到目标核心的必要业务，保留其余在线 CPU。仅在可恢复、可丢弃的测试环境内执行。

```sh
cpu=/sys/devices/system/cpu/cpu1/online
cat /sys/devices/system/cpu/{possible,present,online}
test -w "$cpu" || exit 1
cat /proc/interrupts
echo 0 > "$cpu"
cat /sys/devices/system/cpu/{possible,present,online}
dmesg | tail -100
echo 1 > "$cpu"
cat /sys/devices/system/cpu/{possible,present,online}
dmesg | tail -100
```

若 guest 的 shell 不支持大括号展开，请依次读取各文件。预期标准是 CPU1 下线后 online 集合不再包含它，而 possible 集合通常保持不变，重新上线后恢复成员关系；若平台支持相关固件确认，可能出现相应死亡或重新启动日志。虚拟机的成功结果不能证明真实 SoC 电源轨已关闭。遇到命令失败应保存错误码、原始日志和内核配置，检查是否为不支持的测试配置。

实验二：只读检查在线核心的 cpuidle 状态及统计，在空闲与受控加载前后对比。以下命令只读取可用系统接口，若文件不存在说明当前环境不提供对应观测。

```sh
cat /sys/devices/system/cpu/online
for d in /sys/devices/system/cpu/cpu*/cpuidle/state*; do
  test -d "$d" || continue
  echo "$d"
  for f in name desc usage time latency; do
    if test -r "$d/$f"; then printf '%s=' "$f"; cat "$d/$f"; fi
  done
done
cat /sys/power/state
test ! -r /sys/power/mem_sleep || cat /sys/power/mem_sleep
```

重点观察是 online 集合可能不变，但 idle 状态的使用及驻留统计发生变化。记录采样间隔、负载、CPU 配置与状态描述，不直接比较不同型号平台的绝对值。QEMU 或虚拟平台可能没有真实低功耗状态统计，这属于环境限制而不是实验失败。

实验三：在具有独立恢复手段、确认支持对应模式且不会影响业务的实验板或 guest，先查看 power/state 与 mem_sleep、平台日志以及系统是否支持唤醒。若具备内核 PM debug 测试能力，优先分阶段使用受支持的 pm_test 测试，而不是首次就进入真实深睡。采集 power:suspend_resume、device_pm_callback_start/end、cpu_idle 等实际存在的 tracepoint，按进入与返回配对分析耗时；检查内核日志与唤醒源信息。具体挂起命令需依据环境支持和恢复保障决定，不在量产设备直接强制执行。验收要求能说明测试停在哪个阶段、是否实际调用平台 enter，以及是否观察到次级 CPU 的重新上线。所有上述结果仍待实测。

## 9. 最终形成的知识闭环

005-A 解决处理器身份、掩码及可用性问题；005-B 解释从控制侧请求到次级 processor C 入口的实际启动握手；005-C 则把 CPU 生命周期反方向、低功耗和系统挂起接起来。复习时要求能够从一次 CPU 下线失败还原控制 CPU 与目标 CPU 的回调顺序，解释为什么软件 dead 不是电源已关闭，为什么 CPU_SUSPEND 和 SYSTEM_SUSPEND 不能混用，以及为什么 ARM64 cpu_suspend 要判断当前是否为 idle task。下一专题 Day 006 将转向 task_struct 的结构、生命周期、调度与进程资源边界，在本文的 CPU/idle task 背景上继续建立进程管理体系。
