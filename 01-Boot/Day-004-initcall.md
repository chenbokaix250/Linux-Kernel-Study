# Day 004 | Initcall 与内核初始化机制

基线：Linux v6.12.121，ARM64；2026-12-17。承接 [Day 003](Day-003-arm64-mmu.md)。本次重新读取 stable 同标签五个文件；官方发布标签通过 kernel.googlesource.com 核对，未独立验证 tarball 哈希。实验尚未执行。

## 1. 学习目标与架构边界

Initcall 是内核将分散在各个编译单元中的初始化函数组织为有序执行集合的机制。它不是用户空间 init，也不是设备驱动的 probe，更不是电源恢复回调。学习本章后，应能从一个驱动的注册宏追踪到 ELF 输入段、链接边界、运行期函数调用，再判断初始化失败是否影响设备可用性。对于复杂 SoC，真正困难的不是让一个函数先执行，而是表达供应者和消费者之间的依赖，并确保资源在正确的生命周期内有效。

前几课研究了 CPU 进入 C 代码、物理内存发现以及内核映射建立。本章关注这些基础设施逐步可用之后，内核怎样启动更多子系统。不能将全部初始化都归结为 initcall：start_kernel 中有大量直接调用，console initcall 也有独立的入口集合。普通 initcall 是其中一个重要阶段。其执行环境与最早的汇编启动不同，通常已经具备调度和内存分配基础，但具体可用资源仍受执行阶段限制。

## 2. 固定版本源码地图

以下五个文件均在本次读取，链接固定标签：
- [init/main.c](https://github.com/gregkh/linux/blob/v6.12.121/init/main.c)：启动线程、级别遍历、异常检查及初始化内存释放。
- [include/linux/init.h](https://github.com/gregkh/linux/blob/v6.12.121/include/linux/init.h)：函数类型、注册宏和入口解码。
- [include/asm-generic/vmlinux.lds.h](https://github.com/gregkh/linux/blob/v6.12.121/include/asm-generic/vmlinux.lds.h)：INIT_CALLS 及链接顺序。
- [include/linux/module.h](https://github.com/gregkh/linux/blob/v6.12.121/include/linux/module.h)：内置与模块的注册差异。
- [kernel-parameters.txt](https://github.com/gregkh/linux/blob/v6.12.121/Documentation/admin-guide/kernel-parameters.txt)：调试参数及 initramfs_async。

[发布标签镜像](https://kernel.googlesource.com/pub/scm/linux/kernel/git/stable/linux.git/+/refs/tags/v6.12.121)。进一步阅读入口（本次未逐文件核验）：arch/arm64/kernel/vmlinux.lds.S、kernel/module/main.c、drivers/base/dd.c、include/trace/events/initcall.h。不要把这些扩展入口误认为已完成源码审查。

## 3. 编译期：注册与入口表示

一个初始化函数遵循 int fn(void) 的接口，返回值表达初始化结果。注册宏将函数入口关联到特定输入段，而不是在宏出现的位置执行函数。下面是独立教学示例，可在实验中编入内核：

```c
#include <linux/init.h>
#include <linux/printk.h>
static int __init study_core(void)
{
    pr_info("study: core\n");
    return 0;
}
core_initcall(study_core);
```

init.h 中 initcall_t 是函数指针类型。initcall_entry_t 则依赖 CONFIG_HAVE_ARCH_PREL32_RELOCATIONS：开启时为 int 类型，通过 offset_to_ptr(entry) 解析；否则直接保存 initcall_t。相对偏移的基准是入口自身地址，而不是表的起始地址。对于 ARM64 ELF 分析，这意味着不能默认每个入口占八字节，也不能把四字节相对偏移直接当作绝对地址。分析时应同时检查配置、重定位和最终符号地址。相对偏移需要满足表示范围，最终链接器负责解析相应重定位。

__init 标记函数的生命周期，注册宏标记调用入口，两者不是同一个动作。仅给函数添加 __init 不会自动执行它；注册了入口也不意味着所有被调用的辅助函数都应标记 __init。只有确认不会被运行期路径引用的代码才适合回收。LTO 等构建方式可能改变输入段命名和排序细节，因此最终应以构建产物和链接脚本为准，不依赖某个目标文件的偶然排列。

## 4. 链接期：级别与边界

INIT_CALLS_LEVEL(level) 在当前位置定义 __initcall<level>_start，然后保留该级普通入口和同步后缀入口。KEEP 的作用是防止链接器垃圾回收丢弃这些由边界遍历而非普通直接引用使用的输入段。INIT_CALLS 将各级输入段组织成连续区域。最终 vmlinux 中不一定保留每个输入段的原始名字，因此 readelf 看不到单独的 .initcall6.init 并不表示没有注册。

| 级别 | 注册宏 | 设计用途 |
|---|---|---|
| early | early_initcall | 普通级别前、SMP 启动前 |
| 0 | pure_initcall | 基础设施 |
| 1 | core_initcall | 核心设施 |
| 2 | postcore_initcall | 核心后续 |
| 3 | arch_initcall | 架构相关 |
| 4 | subsys_initcall | 子系统 |
| 5 | fs_initcall | 文件系统 |
| rootfs | rootfs_initcall | 根文件系统相关 |
| 6 | device_initcall | 设备驱动 |
| 7 | late_initcall | 后期初始化 |

这些用途是设计约定，不是对函数能力的自动检查。rootfs 在链接布局中位于 5 与 6 之间，运行期没有独立的普通级别数组元素，因此属于 level 5 的遍历区间。带 _sync 的输入段排列在对应普通段之后，但这个后缀本身不是等待所有异步工作的屏障。不要据此推断某个异步 probe 已经完成。

```mermaid
flowchart TD
 A[C 注册宏] --> B[ELF 输入段]
 B --> C[链接脚本 KEEP 与边界符号]
 C --> D[vmlinux 有序入口区间]
 D --> E[initcall_from_entry]
 E --> F[do_one_initcall]
```

同级入口的相对顺序可能受构建组织影响。假设驱动 A 与 B 同属 device_initcall，A 先执行不代表 A 的设备先就绪。即使把 A 改为 subsys_initcall，也可能因 A 依赖的 regulator 或 clock 尚未就绪而失败。应优先使用设备模型的依赖机制，而不是依靠宏级别作为跨驱动同步协议。

## 5. 运行期调用链与数据结构

```mermaid
flowchart TD
 A[start_kernel] --> B[rest_init]
 B --> C[kernel_init]
 C --> D[等待 kthreadd_done]
 D --> E[kernel_init_freeable]
 E --> F[smp_prepare_cpus 与 workqueue_init]
 F --> G[do_pre_smp_initcalls]
 G --> H[smp_init 与 sched_init_smp]
 H --> I[do_basic_setup]
 I --> J[driver_init 与 do_ctors]
 J --> K[do_initcalls]
 K --> L[do_initcall_level]
 L --> M[do_one_initcall]
 E --> N[返回 kernel_init]
 N --> O[async_synchronize_full]
 O --> P[free_initmem 与 mark_readonly]
```

图中省略部分调用和配置分支。kernel_init 首先等待 kthreadd_done，随后进入 kernel_init_freeable。后者开放完整的 GFP 分配掩码，准备 CPU、工作队列、内存管理内部设施及 RCU tasks，然后执行 pre-SMP initcall。接着启动其他 CPU、完成 SMP 调度初始化，并完善工作队列拓扑和异步设施。do_basic_setup 中初始化驱动模型、IRQ proc 接口和构造函数，再进入普通 initcall 遍历。这里的先后顺序说明 early initcall 与普通级别并非仅有编号差异，它们面对的系统环境不同。

initcall_levels 是保存各级起始边界及最终结束边界的数组，initcall_level_names 保存对应名称。do_initcalls 分配一份命令行缓冲区，每次遍历前复制 saved_command_line，因为参数解析会修改输入字符串。do_initcall_level 先调用 parse_args 处理当前级别的参数，再记录级别 tracepoint，随后逐个解析入口并调用 do_one_initcall。

以下是等价教学伪代码，省略参数和 trace：
```c
for (level = 0; level < 8; level++) {
    for (entry = levels[level]; entry < levels[level + 1]; entry++)
        invoke(decode(entry));
}
```
这里的 levels、invoke、decode 是教学名称，不是新增的内核符号。实际函数见 init/main.c。普通遍历忽略每个 do_one_initcall 的返回值，因此单个初始化函数失败不会自动终止整轮遍历。相反，do_initcalls 自身申请命令行缓冲失败会 panic。应区分框架自身不可继续的错误与子系统初始化失败。

## 6. 异常处理、并发与锁

do_one_initcall 进入时记录 preempt_count，检查黑名单，执行开始跟踪、函数调用和结束跟踪。返回后若抢占计数不一致，则恢复计数并发出警告；若本地中断仍关闭，则重新开启并警告。最后补充 latent entropy 并返回原函数结果。这些检查是诊断与有限恢复，不是事务回滚。恢复抢占计数不会替驱动释放已经持有的锁，也不能修复已损坏的共享对象。

普通 initcall 在调用线程中逐个执行，但此时系统可以存在其他 CPU、工作线程和异步任务。因此不能因为遍历是串行的，就省略驱动内部共享状态的锁。初始化函数发布对象前必须完成字段初始化，遵守相关对象的注册和引用计数规则。若先注册回调、后初始化私有状态，其他线程可能观察到未完成对象。反过来，退出或错误回滚时应先阻止新的访问，再等待既有工作结束，最后释放资源。

常见死锁模式是初始化函数持有 mutex 并等待 completion，而负责 complete 的工作线程也需要同一把锁。另一类问题是依赖尚未初始化的供应者，却在初始化线程中无限等待，阻止后续级别执行。对于驱动 probe，应在资源接口允许时传播 -EPROBE_DEFER，让驱动核心处理重试，而不是在 initcall 中轮询等待未来设备。注意 -EPROBE_DEFER 的重试语义属于设备 probe 框架，直接从普通 initcall 返回该值不会自动重试该 initcall。

初始化失败时建议采用逆序回滚：停止对外发布，注销已注册接口，取消工作，释放已取得资源。对资源获取失败、设备不存在、参数错误分别保留明确的返回码和日志。不要把所有错误转换为成功，也不要为了绕过启动告警直接修改抢占计数。对于必须存在的系统基础设施，应根据其真实契约决定是否允许继续启动。

## 7. Built-in、Module 与初始化内存

module.h 在非 MODULE 构建下将 module_init 映射到 __initcall，而 init.h 将后者映射到 device_initcall。可加载模块则通过模块入口在加载时初始化；多个 initcall 级别宏在 MODULE 分支映射到 module_init，因此不能期望模块仍参与内置内核的八级遍历。一个模块只能有一个 module_init 入口。模块之间的依赖还涉及符号、加载顺序、用户空间策略及驱动模型。

```mermaid
flowchart LR
 A[module_init] --> B{构建模式}
 B -->|内置| C[链接到 vmlinux]
 C --> D[启动期 initcall]
 B -->|模块| E[.ko]
 E --> F[模块加载时初始化]
 D --> G[设备注册与 probe]
 F --> G
```

__init、__initdata、__initconst 表达初始化代码或数据的生命周期。kernel_init_freeable 返回后，kernel_init 调用 async_synchronize_full，清理相关跟踪设施，再 free_initmem、mark_readonly，之后进入 SYSTEM_RUNNING 并尝试启动用户空间 init。这里等待的是相应异步框架的任务，并不自动保证任意自建工作队列或定时器都停止。若驱动自行安排了引用 __init 代码的延迟工作，就必须在初始化内存释放前完成或改用常驻代码。

__ro_after_init 与 __initdata 不同：前者用于初始化后只读的常驻数据，后者用于可回收的初始化数据。运行期回调、PM ops、IRQ handler 及热插拔路径需要继续存在，不能错误地引用已回收的代码或数据。构建阶段的 section mismatch 警告应追溯引用关系，不能仅靠移除告警来解决。Day 003 中的页表权限机制解释了为什么初始化内存释放和只读保护是两个不同动作。

## 8. Android、Yocto 与车载实践

以通用车载平台为例，HAL 启动失败可能来自内核驱动尚未注册、probe 尚未成功、设备节点权限不匹配，或 HAL 自身依赖服务未就绪。分析时先建立时间线：内核 initcall 开始结束、设备绑定、节点出现、用户空间服务启动、首次业务访问。仅观察 initcall 返回零不足以证明整条链路正常。对于需要等待设备的服务，应该使用明确的就绪条件、有限超时和错误上报，而非固定 sleep。

Android GKI 的通用内核与 vendor 模块分离，具体加载阶段由产品的 ramdisk、模块清单和 init 配置决定。不能假定所有 vendor 驱动都在 device_initcall 执行，也不能直接将上游 v6.12.121 的配置视为某一产品的 GKI 配置。应核对实际 kernel build ID、配置、模块版本及 KMI 约束。Yocto 中同样要区分内核配置为 y 或 m、模块打包、自动加载配置以及 systemd 服务依赖。修改 initcall 级别不能代替这些配置检查。

S2R 正常恢复不会重新运行全部启动 initcall。设备恢复依赖 PM 回调和平台恢复顺序。若冷启动正常而恢复后异常，优先检查电源域、时钟、IRQ、设备上下文和 PM 回调，而不是将驱动注册提前。若只有冷启动异常，才重点检查初始化阶段资源依赖和用户空间启动顺序。两条路径可能共享部分硬件配置函数，但共享函数必须拥有正确的常驻生命周期。

性能优化应区分函数墙钟耗时与系统关键路径。一个慢 initcall 可能阻塞后续串行入口，也可能只是在等待异步资源；一个很快的 initcall 可能启动耗时数秒的后台任务。优化前应记录多次启动的相同指标，并固定内核配置、日志级别、CPU 数和存储条件。不要把不同平台的 QEMU 耗时直接当作真实车载硬件性能。

## 9. 可复现实验（未执行）

实验环境：Linux 主机或 Linux VM，安装 aarch64-linux-gnu 工具链、QEMU、make、bc、bison、flex、libssl-dev、libelf-dev、cpio、gzip，并准备静态 ARM64 BusyBox。Mac 可使用 Linux VM；以下命令针对 Linux shell。使用固定标签源码，先记录 git rev-parse HEAD。建议在独立实验分支修改，不修改研读仓库中的历史文档。

```sh
git clone --depth 1 --branch v6.12.121 https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git linux-6.12.121
cd linux-6.12.121
git rev-parse HEAD
export ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu-
make defconfig
scripts/config --enable BLK_DEV_INITRD --enable KALLSYMS --enable PRINTK
make olddefconfig
make -j"$(nproc)" Image vmlinux
```

准备 initramfs：将静态 ARM64 BusyBox 复制到 rootfs/bin/busybox，确认 file 输出架构正确且静态链接。创建目录及启动脚本：
```sh
mkdir -p rootfs/{bin,proc,sys,dev}
cp /path/to/static-arm64-busybox rootfs/bin/busybox
ln -sf busybox rootfs/bin/sh
cat > rootfs/init <<'EOF'
#!/bin/sh
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sysfs /sys
/bin/busybox mount -t devtmpfs devtmpfs /dev
exec /bin/sh
EOF
chmod +x rootfs/init
(cd rootfs && find . -print0 | cpio --null -o -H newc | gzip) > initramfs.cpio.gz
qemu-system-aarch64 -machine virt -cpu cortex-a57 -smp 4 -m 2048 -nographic -kernel arch/arm64/boot/Image -initrd initramfs.cpio.gz -append 'console=ttyAMA0 rdinit=/init initcall_debug printk.time=1 log_buf_len=4M' | tee boot.log
```
若控制台或根文件系统启动失败，检查 PL011 console、DEVTMPFS、initramfs 解压支持及 BusyBox 架构；不要将这些错误归因于 initcall。退出 QEMU 可用 Ctrl-A X。

实验 A：ELF 与边界。运行 aarch64-linux-gnu-nm -n vmlinux | grep __initcall，观察各级 start 和 end 的地址顺序；运行 aarch64-linux-gnu-readelf -SW vmlinux 查看输出段，再检查 .config 中 PREL32 配置。预期级别边界按链接脚本排列，空级别可能共享地址。若要计算入口数，应按实际 initcall_entry_t 大小计算，并考虑构建布局；不能假定每级均非空。

实验 B：在 init/ 下创建 study_initcall.c，加入前述 study_core，并增加一个 device_initcall 函数，打印不同标记；在 init/Makefile 添加 obj-y += study_initcall.o。重新构建 Image 和 vmlinux 后启动。预期 core 标记先于 device 标记。将 device 函数改为返回 -EINVAL（包含 linux/errno.h），不获取任何资源，观察其返回码以及后续初始化仍继续的现象。仅在隔离 VM 中测试。还可使用 initcall_blacklist=study_core 比较日志，注意黑名单依赖符号解析能力，不能随意屏蔽真实关键驱动。

实验 C：启动日志分析。在主机上执行以下脚本，输出实际捕获的最长调用。若没有匹配行，检查 initcall_debug、日志截断及格式差异，不生成虚构数据。
```python
import re
rows = []
with open("boot.log", errors="replace") as f:
    for line in f:
        m = re.search(r"initcall (\S+) returned (-?\d+) after (\d+) usecs", line)
        if m:
            name, ret, us = m.groups()
            rows.append((int(us), name, int(ret)))
for us, name, ret in sorted(rows, reverse=True)[:20]:
    print(f"{us/1000:9.3f} ms {name} ret={ret}")
```
对照启动前后时间戳，记录 CPU 数、配置和日志参数。实验验收以真实输出、可复现命令和源码提交号为准。此处没有运行 QEMU，也没有声称获得实测数据。

## 10. 调试决策与复习

启动卡死时，先确认最后一条 calling 日志是否有对应 returned 日志，再检查串口是否仍输出、是否发生 panic 或 watchdog。最后出现的函数不一定是根因，可能只是日志停止前最后一个可见事件。若函数返回错误，追踪其资源获取路径及设备绑定状态。若所有 initcall 都返回但用户空间未启动，检查 initramfs、根文件系统、PID 1 执行路径。若用户空间启动但 HAL 不可用，转向设备节点、SELinux、模块加载及服务依赖。对比正常版本与异常版本的配置、设备树和模块清单比单纯调整级别更有效。

复习题：
1. 为什么 __init 不等于 initcall 注册？答：前者描述生命周期，后者建立调用入口。
2. PREL32 入口如何解析？答：相对入口地址解码，不能直接当绝对指针。
3. rootfs 为什么没有独立普通级别？答：它位于 level 5 到 6 的链接区间内。
4. _sync 是否保证异步 probe 完成？答：不保证。
5. initcall 返回负值是否必然 panic？答：普通遍历不自动终止。
6. 为什么恢复抢占计数不能修复驱动错误？答：资源和锁状态没有事务回滚。
7. 为什么 PM resume 回调不能标记 __init？答：启动后仍可能调用，初始化内存已经回收。
8. 如何证明 HAL 所需设备已就绪？答：联合检查绑定、节点、权限及实际访问结果，而不是只看注册函数返回值。

## 11. 下一课与验收

下一课 Day 005：ARM64 SMP 与 PSCI，重点连接 smp_prepare_cpus、smp_init、secondary CPU 入口、固件 CPU_ON、CPU online 状态及启动失败诊断。当前章已完成正文、源码核验、图和实验设计；实验运行及官方压缩包独立哈希核验仍待完成。