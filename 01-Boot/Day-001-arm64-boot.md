# Day 001 | ARM64 内核启动：从 Image 到 PID 1

基线：Linux v6.12.121；2026-12-10。范围：主 CPU 冷启动，不展开页表算法、次级 CPU 启动或 initcall 注册机制。官方 kernel.org Git 页面访问失败，本次通过同标签的 stable 维护者 GitHub 镜像核对 head.S、init/main.c 和启动协议；未独立验证镜像与官方 tarball 的哈希一致性。实验为待执行方案，不是实测报告。

## 1. 学习目标与前置知识

掌握三个交接点：固件向内核移交硬件状态，汇编入口向通用 C 初始化移交执行环境，启动线程向 PID 1 移交系统初始化职责。读者应了解 ARM64 EL0/EL1/EL2、虚拟地址、链接段、C ABI、进程与线程的区别。不要把启动理解成一条从头到尾不切换上下文的函数栈；调度器启动后，控制流发生分叉。也不要把内核启动成功等同于 Android 开机完成：前者仅提供后者所需的执行环境。

## 2. 源码地图与阅读顺序

固定版本镜像链接（前三项本次已读取，其他项为后续本地定位入口）：

- [arch/arm64/kernel/head.S](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/head.S)：最早执行的 ARM64 入口及地址空间切换。
- [init/main.c](https://github.com/gregkh/linux/blob/v6.12.121/init/main.c)：通用初始化、启动任务、用户态 init。
- [Documentation/arch/arm64/booting.rst](https://github.com/gregkh/linux/blob/v6.12.121/Documentation/arch/arm64/booting.rst)：固件与内核的接口契约。
- [arch/arm64/kernel/setup.c](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/kernel/setup.c)：架构初始化，下一步阅读。
- [arch/arm64/mm/proc.S](https://github.com/gregkh/linux/blob/v6.12.121/arch/arm64/mm/proc.S)：CPU 控制寄存器配置。
- [init/do_mounts.c](https://github.com/gregkh/linux/blob/v6.12.121/init/do_mounts.c)：根文件系统准备。

目录分工：arch/ 保存架构相关实现；init/ 编排启动；kernel/ 包含调度、同步等通用机制；mm/ 管理内存；drivers/ 管理设备；fs/ 管理文件系统；include/ 提供公共接口；Documentation/ 记录契约；scripts/ 与 tools/ 支持构建和分析。Kconfig 决定功能是否参与编译，Makefile/Kbuild 决定对象文件组合，链接脚本决定最终段布局。阅读某个函数时必须同时看配置和调用者，不能只搜索函数定义。

## 3. 架构与边界

```mermaid
flowchart TD
 A[Bootloader / firmware] --> B[ARM64 Image header]
 B --> C[primary_entry: early execution]
 C --> D[Identity mapping and CPU setup]
 D --> E[MMU switch and kernel mapping]
 E --> F[start_kernel: common initialization]
 F --> G[rest_init: task creation]
 G --> H[PID 0 idle]
 G --> I[PID 1 kernel_init]
 G --> J[kthreadd]
 I --> K[initcalls and rootfs]
 K --> L[exec userspace init]
```

固件负责 RAM 可用、DTB 放置、镜像加载等；内核负责建立自己的地址空间、异常处理、调度、内存与设备模型。用户态 init 负责服务编排。车载 MCU 的启动、供电和外部唤醒策略不属于这一通用内核启动协议。

## 4. ARM64 入口契约与地址空间

启动协议规定 x0 携带 DTB 物理地址，x1–x3 保留且置零；CPU 处于非安全 EL1 或 EL2，DAIF 屏蔽异常，MMU 关闭。DTB 必须满足 8 字节对齐及 2 MiB 大小限制。Image 开头有 64 字节头部，包含入口指令、镜像偏移、大小、标志和魔数。镜像头不是 ELF 文件头；调试用 vmlinux 是 ELF，QEMU 直接启动通常使用 Image。压缩 Image 的解压职责不能想当然地交给内核入口。

重要区别：协议要求与实现容错是两件事。此版本入口记录 MMU/cache 状态并处理特定已有映射的进入情况，但这不意味着任意 bootloader 可以违反标准契约。DMA 设备若仍向 RAM 写入，可能破坏 DTB、栈或页表，故早期故障不一定来自 CPU 指令本身。

### 4.1 汇编入口逐段理解

在 head.S 的 primary_entry 中，先记录进入状态和保存启动参数，建立临时栈，再构建初始 identity map。随后根据进入时的缓存状态执行相应维护操作，初始化异常级别和 CPU，进入地址空间切换阶段。关键符号检索顺序：record_mmu_state、preserve_boot_args、__pi_create_init_idmap、init_kernel_el、__cpu_setup、__primary_switch。

为什么要 identity map？假设 CPU 当前执行物理地址 P 附近的指令，开启地址转换后下一条取指地址仍然需要可达。如果没有临时 VA=P 的映射，打开 MMU 的瞬间就可能产生 instruction abort。临时映射解决过渡问题，最终内核映射解决长期虚拟地址布局问题；两者用途不同。

在 __primary_switch 中，先经 __enable_mmu 启用转换，再通过 __pi_early_map_kernel 建立/调整内核映射并处理重定位，最后跳转到 __primary_switched。后者初始化启动任务栈及 CPU 上下文、设置异常向量地址、保存 DTB 指针和镜像虚实地址差，随后进入 start_kernel。不能套用旧版本教程里固定的 __create_page_tables 路径来代替本标签实现。

### 4.2 关键状态与寄存器

| 状态 | 含义 | 调试价值 |
|---|---|---|
| x21 | 早期保存的 FDT 指针 | 检查固件传参 |
| x20 | CPU boot mode | 判断异常级别初始化路径 |
| x19 | 入口 MMU/cache 相关状态 | 检查早期缓存维护分支 |
| TTBR0_EL1 / TTBR1_EL1 | 地址转换表基址 | 判断临时与内核映射 |
| SCTLR_EL1 | 系统控制，包括 MMU 使能 | 确认转换状态 |
| VBAR_EL1 | 异常向量基址 | 早期异常定位 |
| kimage_voffset | 内核镜像虚实地址差 | 符号地址换算，不能当作任意线性映射偏移 |
| init_task | 启动任务对象 | 建立 current 与启动栈的关联 |

这些寄存器和变量只在相应阶段有明确含义，不能假设 x21 在任意 C 函数中仍然保存 DTB。ARM64 ABI 的 callee-saved 规则也不代表所有异常路径都维持同一组寄存器。

## 5. start_kernel：从可执行 C 到可调度系统

阅读 init/main.c 时建议把调用划分为依赖阶段，而不是死记数十个函数。下面是原创教学伪 C，省略实际函数和条件分支，不是原始源码，不能用于替换内核实现：

```c
/* conceptual dependency model, not kernel source */
void boot_model(void) {
    establish_boot_cpu_and_arch_state();
    prepare_parameters_and_percpu_storage();
    establish_memory_and_exception_services();
    initialize_scheduler_and_interrupt_services();
    enable_interrupts_after_dependencies_ready();
    transition_to_task_based_initialization();
}
```

第一段是 CPU 和架构资源。实际入口先设置启动任务栈保护相关状态，建立早期调试及 cgroup 状态，然后明确关闭本地 IRQ。setup_arch 是通用代码向架构代码委托的边界。此时物理内存布局、设备树等信息对后续分配器非常关键。启动参数需要保留原始副本，也需要可修改的解析缓冲区；否则参数解析过程中插入的终止符可能破坏后续展示和解析。

第二段是内存和异常基础设施。日志缓冲、VFS 早期缓存及异常表等准备工作与分配器建立存在顺序约束。mm_core_init 之后不能直接推断所有内存服务都已进入正常运行状态：早期和后期初始化是不同阶段。对驱动开发者而言，能成功分配内存并不等于可以使用任意 GFP 标志、等待 I/O 或启动异步线程。

第三段是调度与 IRQ。此标签在 IRQ 开启前执行 sched_init，并初始化 workqueue 的早期部分、RCU、IRQ、tick、timer、softirq 与 timekeeping 等机制。这里最重要的不是完整列表，而是依赖关系：若定时器中断先于调度器和时间基础设施到达，处理路径可能访问尚未准备好的状态。早期 workqueue 可建立队列和提交工作，但 worker 的实际运行还依赖后续线程设施。中断使能也不意味着 SMP 拓扑已经完全建立。

第四段是进入可调度初始化。启动代码最终把职责交给 rest_init。启动 CPU 的初始任务不是 Android init，也不是普通用户进程。它将成为 idle 执行上下文；真正执行后续初始化的任务另行创建。

### 5.1 并发与异常边界

- local IRQ disable 只约束当前 CPU 的普通 IRQ，并非通用跨核互斥。早期主 CPU 单独执行是另一项前提。
- preempt disable 与 IRQ disable 不是同一机制；前者限制调度抢占，后者限制本地中断响应。
- cache maintenance 与内存屏障也不是同一机制：前者处理缓存可见性/一致性相关状态，后者约束访问顺序或完成条件。具体 DMB/DSB/ISB 语义留待同步专题。
- 早期异常向量和正常异常处理环境有阶段差异；没有 printk 输出不能证明没有异常。
- __init 代码在启动结束后可回收。任何长期保存的函数指针都不应指向已经释放的 init 段。异步初始化必须在回收前完成。

## 6. rest_init 与 PID 1 的依赖关系

本标签使用 user_mode_thread 创建执行 kernel_init 的任务，使其取得 PID 1，再创建 kthreadd。PID 1 最初仍在内核上下文执行，不是已经运行的 /init 程序。kthreadd 建立前，PID 1 不得进入依赖内核线程创建的阶段，因此通过 completion 同步。以下为原创简化伪 C：

```c
/* dependency sketch, not actual kernel code */
void boot_idle_context(void) {
    spawn_initial_user_task();
    spawn_kernel_thread_manager();
    signal_manager_ready();
    enter_idle_loop_after_scheduling();
}
void initial_task_context(void) {
    wait_for_manager_ready();
    finish_kernel_initialization();
    execute_userspace_init();
}
```

completion 是一次明确的事件依赖，而不是轮询或固定延时。若通知先发生，等待者仍可消费完成状态；若等待先发生，任务可在允许阻塞的上下文等待。实际代码还将 init 暂时限制在 boot CPU，原因是完整 SMP 调度拓扑尚未准备好。kthreadd 并不是所有内核线程的直接调用者，但它是常规 kthread 创建的重要基础设施。

```mermaid
sequenceDiagram
 participant B as Boot CPU / PID 0
 participant I as PID 1
 participant K as kthreadd
 B->>I: Create initial task
 B->>K: Create thread manager
 Note over I: Wait for manager readiness if scheduled early
 B-->>I: Signal completion
 B->>B: Schedule then idle
 I->>I: SMP and driver initialization
 I->>I: Wait for initramfs and prepare rootfs
 I->>I: Finish async init and reclaim init memory
 I->>I: Exec userspace init
```

kernel_init_freeable 阶段完成阻塞分配条件、workqueue、SMP、驱动基础设施和 initcall 等后期工作，等待 initramfs 准备完成。若早期用户态 init 不可访问，才转入相应根文件系统准备路径。随后 kernel_init 等待异步初始化、释放 init 内存并尝试执行用户态 init。执行成功是同一任务的程序映像切换，不是额外 fork 一个 PID 1。若显式指定的 init 无法执行，或者所有回退候选均失败，可能 panic。文件存在也不保证可执行：权限、ELF 架构、动态解释器和共享库都可能成为原因。

## 7. 车载工程定位方法

以 ARM64 AP 冷启动为例，将启动时间划分为 MCU/固件、内核早期、内核设备初始化、用户态 init、Android Framework 五段。分别采集可比较的时间基准，不应直接相减不同处理器的未同步时钟。内核启动参数中的日志时间通常也不是整车上电时间。

| 现象 | 优先验证 | 不宜直接下结论 |
|---|---|---|
| UART 完全无输出 | 镜像加载、DTB、串口地址、earlycon、异常级别 | 内核一定未执行 |
| 有 banner 后卡住 | setup_arch、内存保留、早期 IRQ、日志路径 | 一定是驱动 probe |
| initcall 耗时异常 | 对应函数、依赖资源、同步等待、异步 probe | 所有驱动都串行 |
| No working init | initramfs、根文件系统、ELF 与解释器 | 内核调度故障 |
| Android 开机动画慢 | init 服务、HAL、SystemServer、存储 I/O | 一定是内核启动慢 |

Android GKI 的 ACK 分支、KMI、vendor modules、boot/vendor_boot/init_boot 打包方式以及厂商 BSP 补丁必须以目标产品实际版本为准。Yocto 可能采用 U-Boot、EFI、不同 initramfs 与 systemd 配置。它们共享许多上游机制，但不能将本课程的 stable 标签等同于高通实际交付树。S2R 正常恢复通常不会重新执行 start_kernel；若恢复后发现新的内核启动日志，应区分真正重启、休眠恢复失败及日志采集混淆。外部 RTC/MCU 唤醒机制将在电源管理专题单独讨论。

## 8. 可复现实验：ARM64 QEMU 最小用户态

在 Ubuntu/Debian Linux VM 执行（Apple Silicon 可选 ARM64 VM；Intel Mac 可选 x86_64 VM 后交叉编译）。macOS 不直接运行 Linux 内核构建所需的全部 GNU 工具链。以下命令需要联网、磁盘空间及 sudo 安装依赖；本次未实际执行。

```bash
sudo apt-get update
sudo apt-get install -y build-essential gcc-aarch64-linux-gnu \
  binutils-aarch64-linux-gnu bc bison flex libssl-dev libelf-dev \
  libncurses-dev cpio gzip xz-utils curl qemu-system-arm gdb-multiarch
curl -fLO https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.12.121.tar.xz
tar -xf linux-6.12.121.tar.xz
cd linux-6.12.121
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- defconfig
scripts/config --enable BLK_DEV_INITRD --enable SERIAL_AMBA_PL011 \
  --enable SERIAL_AMBA_PL011_CONSOLE --enable DEVTMPFS
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- olddefconfig
make -j"$(nproc)" ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- Image
```

创建独立静态 PID 1（原创实验代码）：

```bash
mkdir -p lab-root/dev
cat > /tmp/kernel-study-init.c <<'C'
#include <stdio.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/mount.h>
int main(void) {
    mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
    int fd = open("/dev/console", O_RDWR);
    if (fd >= 0) {
        dup2(fd, 0); dup2(fd, 1); dup2(fd, 2);
        if (fd > 2) close(fd);
    }
    printf("Day001: userspace PID=%ld\n", (long)getpid());
    fflush(stdout);
    for (;;) pause();
}
C
aarch64-linux-gnu-gcc -static -O2 /tmp/kernel-study-init.c -o lab-root/init
(cd lab-root && find . -print0 | cpio --null -o -H newc | gzip) > lab-initramfs.cpio.gz
qemu-system-aarch64 -machine virt -cpu cortex-a57 -smp 2 -m 2048 \
  -nographic -kernel arch/arm64/boot/Image -initrd lab-initramfs.cpio.gz \
  -append 'console=ttyAMA0 earlycon=pl011,0x09000000 loglevel=8 nokaslr initcall_debug rdinit=/init' \
  2>&1 | tee day001-boot.log
```

预期观察而非实测：内核 banner、CPU 初始化、initcall 日志、用户态打印 PID=1。QEMU 可用 Ctrl-A 再按 X 退出。若没有输出，先确认 PL011 console 配置及 initramfs 格式；静态编译失败则检查交叉 libc 开发包。不要在生产车机上使用 nokaslr 或任意替换 init。

### 8.1 GDB 与源码验证

在 QEMU 命令增加 `-S -gdb tcp:127.0.0.1:1234`，另开终端：

```bash
gdb-multiarch vmlinux
# GDB commands:
# target remote 127.0.0.1:1234
# hbreak start_kernel
# continue
# info registers
# hbreak rest_init
# continue
# hbreak kernel_init
# continue
```

早期物理执行阶段不能直接假设 vmlinux 的虚拟符号地址可用于断点；本实验关闭 KASLR 并在映射建立后的 C 入口设置硬件断点。若 QEMU/GDB 不支持相应硬件断点或符号优化导致无法定位，需按实际环境调整。要获得源码级局部变量，启用适当的 CONFIG_DEBUG_INFO 配置后重编译。调试暂停会改变启动耗时，不用于性能基准。

本地核验源码：

```bash
grep -nE 'primary_entry|__primary_switch|__pi_early_map_kernel|start_kernel' arch/arm64/kernel/head.S
grep -nE 'start_kernel\(|rest_init\(|kernel_init\(|kernel_init_freeable\(|kthreadd_done' init/main.c
aarch64-linux-gnu-readelf -h -S vmlinux
aarch64-linux-gnu-nm -n vmlinux | grep -E 'start_kernel|rest_init|kernel_init'
```

进一步实验：将 `rdinit=/init` 保持不变但构建一个不存在的动态解释器依赖的 init，观察失败路径；只在 QEMU 中进行。对比 `-smp 1` 与 `-smp 2` 日志，观察 CPU bring-up 差异，不要把差异全部归因于调度器。关闭 initcall_debug 再运行一次，避免将日志开销计入真实启动优化收益。

## 9. 复习与下一课

1. 为什么开启 MMU 时需要 identity map？它与最终内核映射有何区别？
2. 为什么 IRQ 开启前要准备调度器和时间基础设施？
3. PID 1 为什么先于 kthreadd 创建，又为何必须等待后者？
4. 为什么 __init 内存释放前需要等待异步初始化？
5. 如何区分固件阶段无日志、内核早期异常和用户态 init 失败？

验收：能够独立画出从固件交接到 PID 1 exec 的流程，标出地址空间切换、IRQ 开启、调度上下文分叉及 init 内存回收四个边界，并用本地固定版本源码核对每个关键符号。

下一课 Day 002：setup_arch 与 ARM64 早期物理内存发现（DTB、reserved-memory、memblock），不重复今天的整体启动链。
