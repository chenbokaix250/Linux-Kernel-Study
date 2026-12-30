# Linux Kernel Study
固定基线：Linux v6.12.121，ARM64。官方源码：https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.12.121.tar.xz

| 编号 | 主题 | 状态 |
|---|---|---|
| 001 | [ARM64 启动与 PID 1](01-Boot/Day-001-arm64-boot.md) | 文档已交付，实验待执行 |
| 002 | [setup_arch、DTB 与 memblock](01-Boot/Day-002-setup-arch-memblock.md) | 文档已交付，实验待执行 |
| 003 | [ARM64 MMU 与页表](01-Boot/Day-003-arm64-mmu.md) | 文档已交付，实验待执行 |
| 004 | [Initcall](01-Boot/Day-004-initcall.md) | 文档已交付，实验待执行 |
| 005-A | [ARM64 SMP：处理器发现、逻辑编号、CPU 掩码与拓扑](01-Boot/Day-005-A-smp-architecture.md) | 正文已交付，实验待执行 |
| 005-B | [PSCI、多核启动源码与并发机制](01-Boot/Day-005-B-psci-cpu-bringup.md) | 正文已交付，实验待执行 |
| 005-C | [CPU Hotplug、低功耗与故障诊断](01-Boot/Day-005-C-hotplug-power-debug.md) | 正文已交付，实验待执行 |
| 006-A | [task_struct：进程描述符、任务身份与资源关系](02-Process/Day-006-A-task-struct.md) | 正文已交付，实验待执行 |
| 006-B | [task_struct 生命周期、引用计数与并发](02-Process/Day-006-B-task-lifecycle.md) | 正文已交付，实验待执行 |
| 006-C | [进程状态与车载 Linux/Android 诊断实验](02-Process/Day-006-C-task-diagnostics.md) | 正文已交付，实验待执行 |
| 007-A | [fork / clone：创建接口与参数模型](02-Process/Day-007-A-fork-clone.md) | 正文已交付，实验待执行 |
| 007-B | [创建事务、并发与异常回滚](02-Process/Day-007-B-fork-clone.md) | 正文已交付，实验待执行 |
| 007-C | [fork / clone 工程实验](02-Process/Day-007-C-fork-clone.md) | 正文已交付，实验待执行 |
| 008-A | [exec / ELF：架构与数据结构](02-Process/Day-008-A-exec-elf.md) | 正文已交付，实验待执行 |
| 008-B | [exec / ELF：源码、并发与异常](02-Process/Day-008-B-exec-elf.md) | 正文已交付，实验待执行 |
| 008-C | [exec / ELF：工程实验](02-Process/Day-008-C-exec-elf.md) | 正文已交付，实验待执行 |
| 009-A | [exit、wait 与任务回收：架构与数据结构](02-Process/Day-009-A-exit-wait.md) | 正文已交付，实验待执行 |
| 009-B | [exit、wait 与任务回收：源码、并发与异常](02-Process/Day-009-B-exit-wait.md) | 正文已交付，实验待执行 |
| 009-C | [exit、wait 与任务回收：工程实验](02-Process/Day-009-C-exit-wait.md) | 正文已交付，x86_64 临时环境六项实验通过，ARM64 待验证 |
| 010-A | kthread 内核线程：架构与数据结构 | 下一课 |

主线从 009-A 顺序延续至 180-C；001–004 已有历史概述保留，12 篇 A/B/C 深化正文独立补缺，不计作完成。

后续路线：启动 → 进程/调度 → 内存 → 同步 → 中断/定时器 → 系统调用/IPC → VFS/块设备 → 驱动 → 网络 → 音频 → 电源 → 隔离/安全 → 调试 → 工程实践。

完整计划：[ROADMAP.md](ROADMAP.md)

冲刺交付计划（2027-02-01 前）：[DELIVERY_PLAN.md](DELIVERY_PLAN.md)（180 个父专题 / 540 篇深化正文、周里程碑与验收要求）。
