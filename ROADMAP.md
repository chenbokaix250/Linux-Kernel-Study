# Linux v6.12.121 ARM64 研读路线

固定版本，不追踪 master。编号为文档序号，主线从 009-A 延续至 180-C，再收尾 001–004 的独立补缺队列。完成标记表示深化正文已提交，不代表实验已运行。

## 启动与进程调度
- [ ] 001 ARM64 boot（历史概述已归档，A/B/C 独立补缺）
- [ ] 002 setup_arch / DTB / memblock（历史概述已归档，A/B/C 独立补缺）
- [ ] 003 MMU 与页表（历史概述已归档，A/B/C 独立补缺）
- [ ] 004 initcall（历史概述已归档，A/B/C 独立补缺）
- [x] 005 SMP / PSCI（三篇正文已提交，实验待执行）
  - [x] 005-A ARM64 SMP：处理器发现、逻辑编号、CPU 掩码与拓扑（正文已提交）
  - [x] 005-B PSCI、多核启动源码与并发机制（正文已提交）
  - [x] 005-C CPU Hotplug、低功耗与故障诊断（正文已提交）
- [x] 006 task_struct（三篇正文已提交，实验待执行）
  - [x] 006-A [进程描述符、任务身份与资源关系](02-Process/Day-006-A-task-struct.md)（正文已提交，实验待执行）
  - [x] 006-B [task_struct 生命周期、引用计数与并发](02-Process/Day-006-B-task-lifecycle.md)（正文已提交，实验待执行）
  - [x] 006-C [进程状态与车载 Linux/Android 诊断实验](02-Process/Day-006-C-task-diagnostics.md)（正文已提交，实验待执行）
- [x] 007 fork / clone（A/B/C 正文已提交，实验待执行）
  - [x] 007-A [创建接口与参数模型](02-Process/Day-007-A-fork-clone.md)（正文已提交，实验待执行）
  - [x] 007-B [创建事务、并发与异常回滚](02-Process/Day-007-B-fork-clone.md)（正文已提交，实验待执行）
  - [x] 007-C [fork / clone 工程实验](02-Process/Day-007-C-fork-clone.md)（正文已提交，实验待执行）
- [x] 008 exec / ELF
  - [x] 008-A [架构与数据结构](02-Process/Day-008-A-exec-elf.md)（正文已提交，实验待执行）
  - [x] 008-B [源码、并发与异常](02-Process/Day-008-B-exec-elf.md)（正文已提交，实验待执行）
  - [x] 008-C [工程实验](02-Process/Day-008-C-exec-elf.md)（正文已提交，实验待执行）
- [x] 009 exit、wait 与任务回收（三篇正文已提交，ARM64 实验待验证）
  - [x] 009-A [架构与数据结构](02-Process/Day-009-A-exit-wait.md)（正文已提交，实验待执行）
  - [x] 009-B [源码、并发与异常](02-Process/Day-009-B-exit-wait.md)（正文已提交，实验待执行）
  - [x] 009-C [工程实验](02-Process/Day-009-C-exit-wait.md)（x86_64 临时环境六项实验通过，ARM64 待验证）
- [ ] 010 kthread
  - [ ] 010-A 架构与数据结构（下一课）
  - [ ] 010-B 源码、并发与异常
  - [ ] 010-C 工程实验
- [ ] 011 scheduler core
- [ ] 012 EEVDF
- [ ] 013 RT / deadline
- [ ] 014 ARM64 context switch
- [ ] 015 wait / wakeup
- [ ] 016 SMP balancing

## 后续专题池（按依赖逐步编号）
| 子系统 | 独立专题 |
|---|---|
| 内存 | PFN与zone；Buddy；SLUB；vmalloc；VMA；缺页；匿名页；文件页；回收；OOM；compaction；THP；NUMA；CMA |
| 并发 | 原子操作；ARM64内存屏障；spinlock；mutex；rwsem；seqlock；completion；RCU读侧；RCU宽限期；lockdep |
| 中断与时间 | 异常入口；GIC；IRQ domain；threaded IRQ；softirq；workqueue；timer wheel；hrtimer；clocksource；clockevent；tick/nohz |
| 系统调用与IPC | syscall入口；信号；pipe；futex；共享内存；Unix socket；Binder及GKI差异 |
| 文件与块设备 | VFS对象；路径查找；fd；page cache；writeback；ext4；块层bio；blk-mq；I/O调度 |
| 驱动 | device/bus/driver；platform；DT匹配；probe defer；devres；regmap；DMA API；IOMMU；GPIO；I2C；SPI |
| 网络 | socket；sk_buff；NAPI；RX/TX；路由；TCP；UDP；netfilter；CAN |
| 音频 | ALSA core；PCM；ASoC card；DAI；DAPM；DMA PCM；音频时钟；XRUN |
| 电源 | runtime PM；genpd；wakeup source；suspend流程；device PM callbacks；suspend_noirq；PSCI suspend；RTC；alarmtimer；cpuidle；cpufreq；PM QoS；恢复诊断 |
| 隔离与安全 | cgroup v2；CPU controller；memory controller；namespace；capability；LSM；SELinux；seccomp |
| 调试 | printk；ftrace；tracepoint；perf；eBPF；KASAN；KCSAN；hung task；watchdog；crash dump |
| 综合 | 启动耗时；调度延迟；内存压力；驱动故障；音频卡顿；休眠唤醒；跨子系统分析 |

## 验收标准
每篇包含固定标签源码链接、结构与调用链、并发和异常边界、图、实验步骤及复习题。源码无法核实则明确标记；实验未运行不得标记实测。每个子系统结束检查知识依赖、链接与遗漏。全库完成后审查索引、重复章节、版本一致性、实验说明及公开内容安全。仅在全部专题完成后宣告项目完成。专题池为初版，后续按复杂度拆分。
