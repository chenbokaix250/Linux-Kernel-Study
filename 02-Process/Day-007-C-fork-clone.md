# 007-C｜fork / clone：工程实验、资源边界与车载诊断

> Linux stable v6.12.121，ARM64。007-A 说明资源与接口，007-B 解释创建事务和并发，本篇建立可实际执行的实验流程。六份固定标签源码已读取核对；下文实验未在目标 ARM64 系统实测，预期现象不是测量数据；未独立校验官方 tarball 哈希。

## 一、实验目标与环境隔离

学习进程创建时，最容易产生误解的是把一个命令运行成功当作整个机制被证明。例如看到父子输出各自的编号，只能验证基本返回约定，还不能解释资源是否共享、子任务何时真正执行，以及创建失败时系统是否撤销尚未发布的对象。本篇将实验划分为资源拓扑、身份与回收、受控资源限制、调度时延四个维度。每个实验必须有明确的操作、可以事先预测的结果和反例条件，避免先观察数据再编造解释。

建议使用独立 ARM64 Linux 虚拟机或可恢复的开发板，固定内核版本，保留精简用户空间并安装 C 编译器、strace 和可选的 trace-cmd。准备至少两个虚拟处理器，以便观察跨 CPU 的调度选择；单处理器系统仍可以执行资源共享、身份和回收实验。内核配置至少需要支持基本的进程及内存管理功能；进行控制组实验时确认 CONFIG_CGROUPS、CONFIG_CGROUP_PIDS 和相应的控制组挂载，跟踪实验则检查实际暴露的 tracepoint，而不是仅凭配置文件猜测。

所有实验使用有限的任务数、明确的退出条件及父任务回收。不要在宿主机、公司量产车辆、共享服务器或未经授权的 Android 设备上降低全局资源上限。控制组资源实验仅在新建的独立测试单元执行。对外部信号的测试只操作本程序明确创建并持有身份凭据的子任务，不向系统任意编号发送信号。若测试环境对系统调用实施过滤，保留这一安全约束并记录限制，不将关闭策略作为正常实验步骤。

```sh
uname -a
getconf PAGESIZE
getconf _NPROCESSORS_ONLN
cc --version
cat /proc/self/cgroup
cat /proc/sys/kernel/threads-max
cat /proc/sys/kernel/pid_max
findmnt -t cgroup2
# 配置文件若存在，记录相关配置
test ! -r /proc/config.gz || zcat /proc/config.gz | grep -E 'CONFIG_(CGROUPS|CGROUP_PIDS|FTRACE|TRACING|SMP|MMU)='
```

保存以上命令输出，标注平台名称、内核版本、CPU 数量和编译器版本。若实际内核不是固定版本，则记录差异，并将观察结论限定在实际运行环境。源码验证和实验验证是两套证据，不能用其中一套替代另一套。

## 二、实验一：分离地址空间与文件表共享

本实验验证共享地址空间与共享文件描述符表属于不同维度。使用 GNU C 库的 clone 包装函数，它接受子任务执行函数和专用栈；这不是直接调用原始系统调用，因此可以避免在改变栈后从普通函数调用现场错误返回。测试中的子任务不创建复杂运行时对象，仅执行最小操作后返回。父进程通过 waitpid 完成同步，不依赖固定的父子执行顺序。

先构造一个临时文件，再使用两组标志运行同一段逻辑。第一组只指定 SIGCHLD，子任务拥有独立地址空间及文件描述符表，因此子任务修改普通全局变量后父任务仍观察原值；关闭子任务自己的文件描述符，也不影响父任务的对应槽位。第二组同时设置 CLONE_VM 与 CLONE_FILES，子任务的普通全局变量写入在等待结束后可被父任务观察，同时共享文件表中相同描述符已被关闭。实验没有使用 CLONE_THREAD，所以父子仍然是可以通过等待接口管理的独立任务组。

```c
#define _GNU_SOURCE
#include <sched.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <signal.h>

static volatile int shared_value;
struct work { int fd; };
static int child_fn(void *arg) {
    struct work *w = arg;
    shared_value = 29;
    return close(w->fd) == 0 ? 0 : 3;
}
static int run_case(int flags) {
    size_t size = 1024 * 1024;
    void *base = mmap(NULL, size, PROT_READ | PROT_WRITE,
                      MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (base == MAP_FAILED) return 1;
    struct work w = { .fd = open("/dev/null", O_RDONLY | O_CLOEXEC) };
    if (w.fd < 0) { munmap(base, size); return 2; }
    shared_value = 11;
    pid_t p = clone(child_fn, (char *)base + size, flags | SIGCHLD, &w);
    if (p < 0) {
        perror("clone");
        close(w.fd); munmap(base, size); return 3;
    }
    int st;
    pid_t r;
    do { r = waitpid(p, &st, 0); } while (r < 0 && errno == EINTR);
    if (r != p) { perror("waitpid"); return 4; }
    errno = 0;
    int f = fcntl(w.fd, F_GETFD);
    int closed = f == -1 && errno == EBADF;
    int expected_value = (flags & CLONE_VM) ? 29 : 11;
    int expected_closed = !!(flags & CLONE_FILES);
    printf("flags=0x%x value=%d closed=%d\n", flags, shared_value, closed);
    if (f >= 0) close(w.fd);
    munmap(base, size);
    return !(WIFEXITED(st) && WEXITSTATUS(st) == 0 &&
             shared_value == expected_value && closed == expected_closed);
}
int main(void) {
    int a = run_case(0);
    int b = run_case(CLONE_VM | CLONE_FILES);
    return a || b;
}
```

```sh
cc -O2 -Wall -Wextra share-lab.c -o share-lab
./share-lab
strace -f -e trace=clone,clone3,close,fcntl,wait4 ./share-lab
```

验收标准是两个运行分支均正常退出，并与下表对应。为了隔离变量，还可以在相同实验框架中分别增加仅共享内存、仅共享文件表的组合。这样就能够清楚地区分两个标志各自的影响，而不是认为只有传统进程和传统线程两种资源关系。

| 共享标志 | 父任务变量预期 | 父任务描述符预期 |
| --- | --- | --- |
| 无 | 11 | 有效 |
| CLONE_VM | 29 | 有效 |
| CLONE_FILES | 11 | 已关闭 |
| CLONE_VM 与 CLONE_FILES | 29 | 已关闭 |

程序中的 volatile 只是为了演示实际内存读取，并不构成普遍可用的跨线程同步方案；这里依靠父任务等待子任务退出，再读取共享状态，而且没有其他并发写入者。真实线程程序应使用线程库规定的原子操作、互斥锁或完成通知。栈的映射也只是受控实验设计，生产环境应使用运行库提供的线程栈及保护页管理。

源码映射：kernel/fork.c 的 copy_mm 根据 CLONE_VM 选择引用或复制地址空间，copy_files 根据 CLONE_FILES 选择共享或复制文件表，copy_process 建立独立任务身份。若第一组父任务文件描述符仍然有效，不代表所引用的底层打开文件对象完全独立；文件偏移共享可另用普通 fork 及临时文件验证。

## 三、实验二：pidfd、退出状态与等待回收

长期运行的监督程序不能仅保存整数 PID。编号会复用，任务退出与资源回收也不是同一时刻。本实验使用 clone3 和 CLONE_PIDFD 创建独立子任务，父任务先使用 poll 等待句柄出现退出相关事件，再使用 waitid 的 WNOWAIT 观察退出信息，最后正常 waitpid 回收。通过这一组操作建立退出通知、可观察退出状态和消耗退出状态之间的因果关系。

为此子任务使用低级退出接口返回固定状态，父任务只等待已创建的任务。在支持该接口的固定版本用户空间中，可以通过 Linux 用户接口头文件取得 clone_args。部分容器的过滤规则会对 clone3 返回 ENOSYS 或 EPERM，实验需要明确区分这种环境限制与内核缺少对应机制。不要为获得期望结果降低运行环境的安全限制。

```c
#define _GNU_SOURCE
#include <linux/sched.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>
#include <signal.h>
#include <poll.h>
#include <errno.h>
#include <stdio.h>
#include <stdint.h>

int main(void) {
#ifndef SYS_clone3
    puts("clone3 unavailable in headers");
    return 77;
#else
    int fd = -1;
    struct clone_args a = { .flags = CLONE_PIDFD,
        .pidfd = (uintptr_t)&fd, .exit_signal = SIGCHLD };
    long p = syscall(SYS_clone3, &a, sizeof(a));
    if (p < 0) { perror("clone3"); return 77; }
    if (p == 0) _exit(42);
    int ok = 1, st = 0;
    struct pollfd pf = { .fd = fd, .events = POLLIN };
    int ret;
    do { ret = poll(&pf, 1, 3000); } while (ret < 0 && errno == EINTR);
    printf("poll=%d revents=0x%x\n", ret, pf.revents);
    if (ret != 1 || !(pf.revents & POLLIN)) ok = 0;
    siginfo_t si = {0};
    do { ret = waitid(P_PID, (id_t)p, &si, WEXITED | WNOWAIT); }
    while (ret < 0 && errno == EINTR);
    if (ret < 0 || si.si_pid != p || si.si_status != 42 ||
        si.si_code != CLD_EXITED) ok = 0;
    printf("observed pid=%d status=%d\n", si.si_pid, si.si_status);
    pid_t w;
    do { w = waitpid((pid_t)p, &st, 0); } while (w < 0 && errno == EINTR);
    if (w != p || !WIFEXITED(st) || WEXITSTATUS(st) != 42) ok = 0;
    errno = 0;
    w = waitpid((pid_t)p, &st, WNOHANG);
    if (w != -1 || errno != ECHILD) ok = 0;
    close(fd);
    return ok ? 0 : 1;
#endif
}
```

使用 strace 跟踪 clone3、poll、waitid、wait4、close。观察系统调用真实返回，不把用户态库包装名称当作内核入口。源码 kernel/exit.c 的 wait_task_zombie 对 WNOWAIT 路径只取得并报告状态，没有执行普通消耗等待的原子状态变更；真正的回收路径通过比较交换将 EXIT_ZOMBIE 变更为相应退出状态，防止两个等待者同时回收相同任务。调用结束后的重复等待预期返回 ECHILD，但仅限本实验单一父任务和其唯一子任务的条件。

本实验能验证普通子任务生命周期，不意味着所有 pidfd 都是可等待的子进程句柄。等待资格仍取决于任务关系和接口。这里选择 P_PID 观察，再使用 pidfd 监控退出事件，目的是避免把两个机制混为一谈。如运行库支持 P_PIDFD，可以作为额外对照实验使用，但要确认头文件和内核都支持，不凭编译宏猜测。

## 四、实验三：可控复现 EAGAIN 与计数归还

进程创建失败时返回 EAGAIN 并不等价于系统内存不足。007-B 已说明用户进程限制、系统线程限制、PID 分配与调度策略可能导致该错误。这里选择可独立复现的 pids 控制器限制建立失败证据。源码 kernel/cgroup/pids.c 的 pids_try_charge 对从当前组到父级进行层级计费，超限时回退已经增加的计数并返回 EAGAIN。pids_can_fork 将超限反映到事件计数；如果后续的创建阶段失败，pids_cancel_fork 撤销已经成功的计费；已创建任务正常释放时，由 pids_release 归还计数。相比观察全局空闲内存，控制器事件和创建调用错误的关联能够提供更直接的证据。

本测试限制尝试次数，子任务在管道读取处等待，父任务记录成功创建数，随后关闭唯一写入端，让所有子任务收到文件结束并正常退出，再等待回收。使用管道而非固定长延时，确保测量窗口中子任务仍然存活，也能快速结束。即使没有施加控制组限制，程序最多只会创建四个子任务，不构造无限循环任务增长。每个失败调用都立即记录其 errno，避免后续库函数覆盖错误值。

```c
#define _GNU_SOURCE
#include <unistd.h>
#include <sys/wait.h>
#include <errno.h>
#include <stdio.h>
int main(void) {
    int gate[2], n = 0, failed = 0, reaped = 0;
    pid_t children[4];
    if (pipe(gate) < 0) return 1;
    for (int i = 0; i < 4; ++i) {
        pid_t p = fork();
        if (p < 0) {
            int e = errno;
            fprintf(stderr, "attempt=%d errno=%d\n", i, e);
            ++failed;
            break;
        }
        if (p == 0) {
            close(gate[1]);
            char c;
            ssize_t r;
            do { r = read(gate[0], &c, 1); } while (r < 0 && errno == EINTR);
            _exit(r == 0 ? 0 : 2);
        }
        children[n++] = p;
    }
    close(gate[0]);
    close(gate[1]);
    for (int i = 0; i < n; ++i) {
        int s;
        pid_t r;
        do { r = waitpid(children[i], &s, 0); } while (r < 0 && errno == EINTR);
        if (r == children[i] && WIFEXITED(s) && !WEXITSTATUS(s)) ++reaped;
    }
    printf("created=%d failed=%d reaped=%d\n", n, failed, reaped);
    return n == reaped ? 0 : 2;
}
```

首先在普通测试单元编译运行，确认四个子任务正常结束且无回收欠账。随后在具备 systemd 用户管理器、支持 pids 控制器并允许相应委派的独立虚拟机中，使用临时服务单元限制任务数量。例如将程序路径替换为自己的绝对路径，启动独立单元而不修改全局配置。若不能建立受控单元，应停止这一部分实验并记录原因，而不是借用系统根控制组降低上限。

```sh
cc -O2 -Wall -Wextra pids-lab.c -o pids-lab
./pids-lab
systemd-run --user --wait --pipe --property=TasksMax=2 "$(pwd)/pids-lab"
```

如果父任务是该控制组中唯一初始任务，限制两个任务时通常允许再创建一个子任务，之后的尝试被拒绝。如果服务管理器或其他机制使组内初始任务数量不同，成功创建数也会不同，因此不能把固定数字本身作为跨环境结论。严谨验收要求记录控制组真实 pids.max、pids.current、pids.events 和可选 pids.events.local；在单元尚存在时读取事件，或由同一测试单元内的程序在创建前后直接读取。临时服务结束后控制组可能消失，不应把读取失败误认为事件不存在。

注意 pids.current 统计的是控制器所管理的任务数，不是简单地统计进程首领数量。事件输出还取决于挂载模式及 local events 选项；本版本的源码在不同模式下选择不同计数项。上下层控制组的事件传播方式也可能不同，因此记录实际目标组与父级限制。完成测试后确认没有未回收子任务，并删除或停止测试单元。整个实验不需要修改持久化系统限制。

## 五、实验四：量化创建与首次调度的不同开销

车载上电分析通常会观察启动期间大量服务产生的任务事件，但仅统计每秒创建数量不能说明哪里产生延迟。需要区分调用者开始创建、新任务创建完成、进入运行队列、首次被选为运行任务、用户初始化完成等时刻。内核 tracepoint 已提供前三个内核事件中的主要观察点。固定版本 include/trace/events/sched.h 给出 sched_process_fork 的父任务与子任务 PID 字段，sched_wakeup_new 给出被唤醒任务编号、优先级和目标 CPU，sched_switch 则提供前后任务编号及状态。结合这些字段可以进行任务生命周期关联。

建议用 007-B 的有限循环 fork-lab 作为负载，再使用输出结果验证。首先在低负载条件下采集，然后使用受控、有限持续时间的 CPU 工作负载重新采集；不要将不同虚拟机 CPU 数量、CPU 频率策略或控制组配置下的数据直接混在一起。每种条件至少进行多次重复测量，并保留原始记录。记录跟踪工具自身开销，以及事件丢失、时钟选择和系统采样条件。

```sh
# 仅在专用测试环境、具有权限且事件可用时
trace-cmd list -e | grep -E 'sched_process_fork|sched_wakeup_new|sched_switch'
trace-cmd record -e sched:sched_process_fork -e sched:sched_wakeup_new   -e sched:sched_switch -e sched:sched_process_exit -- ./fork-lab
trace-cmd report > fork-trace.txt
```

```mermaid
flowchart LR
  A[创建入口] --> B[process_fork]
  B --> C[wakeup_new]
  C --> D[首次 switch 到子任务]
  D --> E[用户初始化完成]
  E --> F[退出与回收]
```

从日志取同一个任务身份在一次创建中的首次 fork、首次 wakeup_new、第一次作为 next_pid 的 switch 事件。两段主要内核间隔分别是创建事件到正式唤醒、正式唤醒到首次调度；若要得到完整系统调用耗时，另结合系统调用入口出口观察或用户侧单调时钟记录。不要将 fork 事件当作系统调用入口，因为它发生在 copy_process 成功之后，早期资源复制耗时尚未被两个调度事件覆盖。对于短生命周期任务，应使用创建事件限定 PID 的有效时间窗口，避免在长时间记录中错误匹配复用编号。

在多核环境中，事件日志可能交叉，任务可以在其他 CPU 首次执行。需要选择适合跨 CPU 比较的跟踪时钟并确认数据记录完整；如果无法得到一致时钟，应该避免将不同 CPU 的事件差值作为精确延迟。分析结果建议记录样本量、中位数、较高分位数及最大值，并将无法配对的样本单独统计。不能用少量异常值代替整体现象，也不能把示例的时间差当作特定芯片的性能指标。

## 六、面向车载上下电的故障证据模板

在智能座舱或智驾底层软件中，同一时刻可能有多个服务被拉起。若出现上电后应用卡顿，首先记录服务管理层的启动请求及实际就绪事件，再关联内核创建和调度记录。对启动请求到创建完成间隔异常的任务，应结合内存压力、文件表规模、控制组策略等判断；对已经唤醒但长时间未调度的任务，重点检查运行队列竞争、CPU 亲和性及调度约束；对已经运行却不能及时就绪的任务，则进一步查看用户态初始化和依赖服务。这三个问题不能使用同一个优化手段直接解决。

对于连续下电上电造成旧服务尚未退出、新服务已经请求启动的现象，建议在服务管理层建立按生命周期编号区分的日志，结合可验证进程身份、退出通知、等待结果以及新实例就绪确认。避免仅凭相同进程名或复用数字 PID 判断旧实例是否结束。如果用户态日志显示创建失败，先记录 errno，再区分控制组事件、系统任务上限、命名空间状态或其他错误。应限制重试次数和退避时间，并将真正的资源约束反馈给上层状态机，而不是不断重复创建使系统更加拥塞。

| 现象 | 第一组证据 | 后续排查 |
| --- | --- | --- |
| fork 返回 EAGAIN | 创建返回值、pids.events 差值 | 控制组及祖先限制、任务上限、调度策略 |
| 已创建却迟迟不运行 | fork、wakeup_new、switch 对应关系 | 调度竞争、CPU 约束 |
| 已运行但服务不可用 | 业务就绪时间 | 执行新程序、动态链接、IPC、设备初始化 |
| 旧实例疑似未退出 | 稳定句柄、等待状态 | 生命周期管理、回收与实例切换 |
| 失败后数量异常 | 创建前后控制组计数及回收结果 | 区分暂时计费、正常任务、资源泄漏 |

## 七、验收记录和复习

按实验一至四建立单独测试记录，每条包含内核版本、源码版本、命令、退出状态、原始日志、预期与实测是否一致。未执行的实验写明未执行；受过滤策略、权限、缺少依赖或硬件能力限制的实验写明具体限制及可行的后续测试条件。所有执行数据须脱敏，避免把公司内部日志、车辆标识或私有程序路径直接提交公开仓库。

本专题的最终验收不是要求在所有平台观察到完全相同的耗时，而是能依据资源模型、创建事务及观察证据解释实际差异。复习时应能回答：如何证明两个任务共享文件表而非只共享文件对象；如何在不修改全系统限制的前提下复现创建失败；为什么 WNOWAIT 与正常回收不同；为什么 fork 跟踪事件与系统调用耗时不能等同；如果两次上电产生同名服务，如何区分旧实例与新实例。只有建立上述证据链，才算把源码知识转换为工程诊断能力。

## 八、源码核验记录

本篇已实际读取以下固定标签文件，部分复用同轮 007-B 的源码。代码为独立实验设计，未运行。

| 文件 | 核对内容 | Git blob SHA |
| --- | --- | --- |
| [kernel/fork.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/fork.c) | copy_mm、copy_files、copy_process、kernel_clone | 1f1bb6e341f073df56fa92693b89b83cb43c46b7 |
| [kernel/sched/core.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/sched/core.c) | sched_fork、wake_up_new_task | 04d09274f0b153399084cf8e432663d27470861a |
| [kernel/cgroup/pids.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/cgroup/pids.c) | pids_try_charge、pids_can_fork、pids_cancel_fork、pids_release、事件计数 | 5b64c8dde5eb288ae037602d6e1a8f398f39962b |
| [kernel/exit.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/exit.c) | wait_task_zombie、kernel_wait4 | 5b1b1c52e72c557d2499d1e6d841827899c276b4 |
| [include/trace/events/sched.h](https://github.com/gregkh/linux/blob/v6.12.121/include/trace/events/sched.h) | sched_process_fork、sched_wakeup_new、sched_switch | 9ea4c404bd4ef3efab26e0d1f135a329d21e69de |
| [include/uapi/linux/sched.h](https://github.com/gregkh/linux/blob/v6.12.121/include/uapi/linux/sched.h) | clone_args、创建标志 | 359a14cc76a4038aeacef14b2915d5ce60d0cf44 |

官方版本入口：[kernel.org stable v6.12.121](https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/tag/?h=v6.12.121)。007-A/B/C 的正文至此形成架构、并发与工程实践三部分闭环，实际实验仍须根据目标平台执行并追加记录。
