# Day 009-C｜exit、wait 与任务回收：工程实验与车载诊断

> 固定源码基线：Linux v6.12.121，ARM64。本文是同一父专题的工程实践篇，不以再次展开完整退出源码替代实验。已利用临时 x86_64 Linux 6.18.64 环境实际编译运行下文六项用户态断言；目标 ARM64 v6.12.121 实机、内核跟踪和 BSP 专有分支仍待验证。固定标签 stable 镜像文件已读取，未独立校验 kernel.org tarball 哈希。

## 一、实验不是看进程消失，而是验证可观察性边界

实际做系统软件时，进程退出往往被当作一个简单的布尔量：还在或已经消失。但只靠这个量，无法区分任务还在调用驱动、退出结果等待消费、同组其他线程未结束、父进程忽略退出事件、以及内核资源实际仍有引用等截然不同的情况。退出与回收是跨执行上下文完成的协议。实验的价值，是将每个协议阶段绑定到具体可观察事件，使故障分析不再依赖猜测。

本课程建立五组观察关系：第一，子进程仍存活时非阻塞等待与彻底无子进程时的错误码；第二，退出信息已可读但尚未消费时的僵尸特征；第三，父进程显式改变信号策略后自动回收的行为；第四，停止和继续属于独立事件类型；第五，线程组长及实际线程组生命周期之间的延迟，以及 pidfd 提供的稳定对象引用。最后结合跟踪点构造可用于 Android 和 Yocto 的诊断路径。

原则是每次实验固定一个变量，通过管道、阻塞等待、线程间同步或者明确事件建立观察边界。不能只让子进程休眠一秒就假定测试一定能复现；实验系统的 CPU 调度延迟可能远远超过一秒，导致原本预期的僵尸已经被回收或父进程尚未进入等待。实验成功应由断言确定，而不是靠肉眼判断输出顺序。本篇使用独立测试进程，不会对设备上的其他进程主动发送信号。

## 二、源码证据与可复现基线

| 固定标签源文件 | Git blob SHA | 实验映射 |
|---|---|---|
| [kernel/exit.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/exit.c) | 5b1b1c52e72c557d2499d1e6d841827899c276b4 | exit_notify、do_wait、wait_task_zombie、release_task |
| [kernel/exit.h](https://github.com/gregkh/linux/blob/v6.12.121/kernel/exit.h) | 278faa26a6532821c133f69ebc975b9503e66538 | wait_opts、waitid_info |
| [kernel/signal.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/signal.c) | b89ff1e615adcfabe67fbb1b35a715827a80d343 | do_notify_parent、do_notify_parent_cldstop |
| [kernel/pid.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/pid.c) | 8552cc7edca488fbc82c16ee6aa231dae10f09e4 | pidfd_get_pid、detach_pid、free_pid |
| [include/linux/sched.h](https://github.com/gregkh/linux/blob/v6.12.121/include/linux/sched.h) | 139735e265c5d055c89392d549d30070f2ebb825 | EXIT_ZOMBIE、EXIT_DEAD、EXIT_TRACE 与调度状态 |
| [include/trace/events/sched.h](https://github.com/gregkh/linux/blob/v6.12.121/include/trace/events/sched.h) | 9ea4c404bd4ef3efab26e0d1f135a329d21e69de | 退出、释放及等待跟踪点字段 |

上表记录各文件的内容标识，不是 Git 提交标识。若使用 git 获取固定源码，可通过下面的命令重新计算每个文件的 blob，确认阅读对象与本文一致。在公司环境应选择已经授权的公开镜像、内部允许的缓存或离线源码包，不绕过证书校验和网络策略。

```sh
git clone --branch v6.12.121 --depth 1 https://github.com/gregkh/linux.git linux-6.12.121
cd linux-6.12.121
git rev-parse HEAD
git rev-parse HEAD:kernel/exit.c
git rev-parse HEAD:kernel/signal.c
git rev-parse HEAD:include/trace/events/sched.h
```

目标实验建议使用独立 Linux ARM64 虚拟机或开发板，启用 procfs，准备支持线程的 C 工具链；为了追踪内核事件，可根据实际配置启用 tracing、tracepoints 及事件跟踪相关功能。Android 用户版通常受 ptrace、SELinux、tracefs 权限和调试接口限制，不应为了跑实验改变正式设备的安全策略，应使用经授权的实验镜像和工程诊断设施。Yocto 的应用编译器也必须和目标的 libc、架构及动态链接器兼容；直接将主机 x86_64 编译结果复制到 ARM64 板上不可执行。

每次记录 uname、体系结构、libc 类型、构建命令、运行日期、PID 命名空间、有效权限和程序返回值。即使源码是同一个标签，也要识别实验镜像是否带补丁以及实际内核是否确实使用该版本。源码验证和实机验证属于两条互相促进、不能彼此替代的证据链。

## 三、实验总体模型及观察点

```mermaid
flowchart LR
    A[创建独立测试进程] --> B[门控子进程仍活跃]
    B --> C[观察 WNOHANG]
    C --> D[允许退出]
    D --> E[waitid WNOWAIT 观察退出结果]
    E --> F[proc 确认僵尸]
    F --> G[waitpid 正常消费]
    G --> H[ECHILD]
    I[独立实验] --> J[显式 SIGCHLD 策略]
    I --> K[STOP 与 CONT]
    I --> L[组长先退出]
    I --> M[pidfd 事件及等待]
```

这里的等待协议所依赖的核心数据结构是内核 wait_opts。它保存所选择 PID 类型和对象、需要关注的事件类型、结果对象以及等待队列项。用户态的 waitpid 和 waitid 则将相同底层协议投射为不同结果形式。我们对每一步观察都预先确定允许的结果及不允许的结果，最终以程序退出状态和输出记录验证。对于存在并发竞争的动作，只验证必须成立的不变量，不约束实现没有承诺的具体调度顺序。

例如只观察退出信息的 WNOWAIT 不占有回收权，因此实际项目若存在多个等待线程，就不能因为监控线程已经看到结果而假定随后的 wait 一定成功。本文主实验刻意保持唯一消费端，使期望确定；并发消费应该作为独立的扩展实验，不要在验证基本状态时无意创建另一个收割线程。

## 四、实验一：区分三个等待结果与僵尸阶段

程序先用 pipe 建立父子之间的门控。子进程完成 fork 后关闭管道写端，在读端阻塞，父进程尚未发送字节，因此子进程不可能因为实验逻辑正常走到退出调用。此时使用 waitpid 指定子进程并设置 WNOHANG，期望返回零。这是有匹配孩子但尚无请求事件的状态，与真正没有孩子不同。

随后父进程释放门控，子进程调用 _exit 返回三十七。父进程使用 waitid 的 WEXITED 和 WNOWAIT 组合阻塞等待退出事件；只有退出信息满足条件时才会返回。成功后需要同时检查 si_pid、si_code、si_status：PID 是正确的孩子，原因是正常退出，状态值为三十七。不能仅因系统调用返回零就断言孩子已经退出，因为 waitid 的非阻塞形式在没有事件时也可能返回零。

保持 WNOWAIT 不回收，再读取 proc 中该 PID 的 status 行，预计会观察到僵尸标识 Z。随后调用普通 waitpid 消费退出结果，通过 WIFEXITED 验证正常退出、WEXITSTATUS 验证退出码；再等待相同孩子则期待 ECHILD。这个顺序直接证明知道退出结果与消费结果是不同操作。退出后的对象仍可被读取，并不表示还在执行用户指令；它保留的退出状态需要适当的父进程或内核自动回收策略消费。

这一实验还能说明为什么在故障排查中不宜仅靠进程列表统计死亡任务。有些监控工具只显示活跃任务，有些能看到僵尸，有些又受命名空间和 procfs 挂载参数限制。应先确定观察者与目标处于哪个命名空间，然后问目标是否仍有可运行线程，再判断退出事件是否已消费。

固定版本内核的关键路径如下：__do_wait 将没有匹配对象的初始结果设为 ECHILD；看到可等待孩子时清除该标识；无当前事件且指定 WNOHANG 时返回零。wait_task_zombie 的 WNOWAIT 分支读取状态并保护临时引用；真正回收时用 cmpxchg 从 EXIT_ZOMBIE 转为所需后续状态。这是两个并发等待者无法同时获得同一个普通僵尸回收权的源码原因。在多线程服务中，若一个线程收到 ECHILD，不应立即作为功能错误上报，先确认另一个同组线程是否已经成功消费。

如果测试不通过，先确认调用成功和 errno 记录的先后次序，然后排查进程是否继承了不同的 SIGCHLD 设置，是否有其他线程等待所有孩子，或 proc 读者是否进入了不同命名空间。不要在失败后用任意 PID 发送信号尝试修复。

## 五、实验二：显式忽略信号与禁止僵尸

自动回收实验证明退出状态不一定留给父进程。分别将 SIGCHLD 的处理器设置为显式 SIG_IGN 或者保持默认处理函数但设置 SA_NOCLDWAIT，再创建立即正常退出的孩子。父进程使用阻塞 waitpid 等待，最终应得到 ECHILD，表示已经没有可由本接口消费的退出结果，而不是可以从 errno 还原退出码。

这两个实验必须独立执行，并在每次结束后恢复原本的 signal action。原因是信号处置属于进程范围的行为，若将其留给后面的实验，就会让后续僵尸检查失败。自动回收发生的源码依据在 do_notify_parent：普通非 ptrace 的 SIGCHLD 通知中，如果发现显式忽略或禁止等待的条件，就返回 autoreap，促使 exit_notify 进入直接回收分支。即使不再发送信号，仍然唤醒父进程的等待队列，以便其发现无匹配孩子并退出阻塞。

在服务管理程序中，这代表一次架构选择：若要收割退出码、按退出原因重启服务、记录异常退出或统计运行时间，就应保持能够消费退出状态的设计；若选择自动回收，则需要其他可靠的状态记录和通知机制。禁止僵尸不能替代完整监督能力。还应避免把 SIGCHLD 默认处置与显式 SIG_IGN 等价，两者在退出回收语义上具有重要区别。

实际检查僵尸堆积时，一定要辨别父进程是完全不调用 wait，还是调用了不适合当前孩子的选项，或者已有一个负责回收的线程因自身锁或资源问题阻塞。如果能够看到长期增长的僵尸计数，应关注父进程而不是对这些僵尸反复执行 kill，因为这些对象已经退出了用户执行路径。

## 六、实验三：停止、继续与终止不是同一件事

测试子进程首先对自己触发停止，父进程用 WUNTRACED 等待并通过 WIFSTOPPED 和 WSTOPSIG 确认停止原因。此时没有进行退出消费。父进程再向自己创建的孩子发送 SIGCONT，以 WCONTINUED 等待并确认继续事件。最后发送正常的终止信号，再使用无特殊过滤的 waitpid 得到被信号终止的最终事件，验证 WIFSIGNALED 与 WTERMSIG。

之所以要每次等待独立事件，是为了确保观察到的状态属于预期阶段。若直接连续发送停止、继续、终止三种信号，系统可能尚未完成停止就收到继续，测试就不能再证明对应状态处理。固定版本的 wait_task_stopped、wait_task_continued 都会在信号锁内重复检查相应状态；普通等待消费后会清除相关事件，而 WNOWAIT 保留观察语义。继续标志及停止事件并不直接控制任务对象释放。

对于车辆上电阶段，某应用进程在停止或冻结状态并不代表下电前的资源注销完成。相反，在真实冻结或者系统休眠路径中，业务进程有可能保有未释放的设备句柄和共享内存。诊断时应把业务生命周期、任务调度状态、冻结状态、电源管理状态和资源所有权分别列出。仅凭屏幕无响应、应用没有日志或者后台不再运行，不能证明进程已退出。

实验也不能用于在线车端改变安全关键进程的工作状态。这里只对由当前用户创建、功能独立的子进程施加信号。生产系统上的停止与恢复必须由系统授权控制接口执行。

## 七、实验四：组长先退出，但线程组仍存在

多线程应用最容易误判的是进程标识所对应的组长提前结束。程序 fork 后，孩子创建一个工作线程，让线程读另一个管道并阻塞；组长先通过 ready 管道告知父进程线程已经创建，再调用 pthread_exit 自己退出。工作线程不解除阻塞，线程组就仍有活动成员。父进程轮询指定 PID 的 proc status，设定有限超时，尝试观测组长进入僵尸状态。

一旦观察到组长为 Z，父进程立即调用带 WEXITED 和 WNOHANG 的 waitid，对目标 PID 检查是否出现完整退出事件。预计系统调用成功但 si_pid 保持零，即尚无匹配的可消费退出事件。只有父进程释放工作线程门控，剩余线程结束，才期望普通 waitpid 真正回收该线程组。

源码中的 delay_group_leader 过滤了仍有其他线程的组长，wait_consider_task 不将这种情况交给正常僵尸消费。release_task 又处理最后一个非组长任务离开且组长已经是僵尸的情况，补发必要的父进程通知，从而协调组级生命周期。live 的下降不能简单替代 tasklist 中线程组是否为空的判断：活跃计数和结构可回收的时刻存在差异。

在工程上，如果应用声称主线程已退出，但服务管理器不能重启该进程，可检查其线程组是否仍有阻塞线程，以及线程关联的等待资源。注意 Android 上 proc 只读可见性受安全策略约束，而且部分 proc 路径在组长结束后的表现可能影响线程枚举，不能用某一条命令未返回子线程作为全部线程结束的充分依据。推荐配合服务管理器状态、公开调试接口以及经授权的内核跟踪，确认是否存在持续执行的任务。

这里使用 pthread_exit 表达只结束组长的用户态意图，而不是用 C 库的普通 exit。用 exit_group 终止整个线程组将改变实验条件。编译工具链及 libc 的实际实现也应作为目标验证记录的一部分。

## 八、实验五：pidfd 的可观察性与身份边界

数字 PID 可以在旧任务解除关联后重新分配，因此先保存整数、稍后用整数定位任务，在高频异常退出和快速重启的服务环境中存在身份混淆风险。pidfd 则引用特定 PID 对象，提供更稳定的观察基础，但不能因此获得本来不具备的等待权限。

本实验仍使用管道控制孩子的退出。父进程取得 pidfd 后，立即 poll 并期望尚未有可读事件；随后释放管道令孩子正常退出，等待 pidfd 就绪。此时先用 waitid 的 P_PIDFD、WEXITED、WNOWAIT 组合读取退出码，再用一次无 WNOWAIT 的等待消费退出结果。将 poll 就绪与实际消费分成两个步骤，可以明确就绪不是回收完成的保证。若系统不支持 pidfd_open 或 P_PIDFD 等接口，程序明确输出跳过原因、消费原始孩子并关闭句柄，不将跳过当作验证通过。

在固定版本 kernel_waitid_prepare 的 P_PIDFD 分支，内核先解析文件描述符并增加所引用 PID 对象的引用；kernel/pid.c 的 pidfd_get_pid 检查描述符有效性并取得相关标志。等待结束后释放引用。内核对非阻塞 pidfd 还有对应的 WNOHANG 与 EAGAIN 处理；本文核心实验使用阻塞句柄，额外变体可移除退出门控并根据实际接口支持验证非阻塞分支。应理解 pidfd 的文件引用、进程组退出事件和父进程合法观察关系是三种不同约束，不是单凭持有句柄便获得任意进程的退出码。

对 Android 与 Yocto 服务监督，可以研究在受支持的 libc 和内核上使用 pidfd 代替基于数字 PID 的长期持有标识，结合服务自身业务代际建立防重放机制。是否可以采用需对对应 BSP、Android API 层、安全策略和厂商适配做专门评估，不能通过本次临时 Linux 实验直接认定车端完全适配。

## 九、完整实验程序

以下是本轮实际编译运行的统一程序。各函数分别校验不同机制，使用断言中止失败的测试。stdout 使用无缓冲模式，避免 fork 后的缓冲区复制引入重复打印。组长退出实验的轮询具有上限，外部运行也建议附加合理超时。仅在独立测试机上运行。

```c
#define _GNU_SOURCE
#include <sys/wait.h>
#include <sys/syscall.h>
#include <sys/poll.h>
#include <pthread.h>
#include <signal.h>
#include <unistd.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "FAIL line %d: %s (errno=%d)\n", __LINE__, #c, errno); exit(1); } } while (0)
static void send_byte(int fd) { CHECK(write(fd, "x", 1) == 1); }
static void recv_byte(int fd) { char b; CHECK(read(fd, &b, 1) == 1); }
static char proc_state(pid_t p) {
    char path[64], buf[256], state = '?';
    snprintf(path, sizeof(path), "/proc/%d/status", p);
    FILE *f = fopen(path, "r");
    if (!f) return '-';
    while (fgets(buf, sizeof(buf), f))
        if (sscanf(buf, "State: %c", &state) == 1) break;
    fclose(f);
    return state;
}
static void wait_semantics(void) {
    int gate[2], st; siginfo_t si = {0};
    CHECK(pipe(gate) == 0);
    pid_t p = fork(); CHECK(p >= 0);
    if (!p) { close(gate[1]); recv_byte(gate[0]); _exit(37); }
    close(gate[0]);
    CHECK(waitpid(p, &st, WNOHANG) == 0);
    send_byte(gate[1]); close(gate[1]);
    CHECK(waitid(P_PID, p, &si, WEXITED | WNOWAIT) == 0);
    CHECK(si.si_pid == p && si.si_code == CLD_EXITED && si.si_status == 37);
    char state = proc_state(p);
    CHECK(state == 'Z');
    CHECK(waitpid(p, &st, 0) == p && WIFEXITED(st) && WEXITSTATUS(st) == 37);
    errno = 0;
    CHECK(waitpid(p, &st, WNOHANG) == -1 && errno == ECHILD);
    printf("wait: WNOHANG=0, WNOWAIT status=37 state=%c, reap=37, ECHILD\n", state);
}
static void autoreap(int ignore) {
    struct sigaction sa = {0}, old;
    sigemptyset(&sa.sa_mask);
    sa.sa_handler = ignore ? SIG_IGN : SIG_DFL;
    sa.sa_flags = ignore ? 0 : SA_NOCLDWAIT;
    CHECK(sigaction(SIGCHLD, &sa, &old) == 0);
    pid_t p = fork(); CHECK(p >= 0);
    if (!p) _exit(9);
    int st; errno = 0;
    CHECK(waitpid(p, &st, 0) == -1 && errno == ECHILD);
    CHECK(sigaction(SIGCHLD, &old, NULL) == 0);
    printf("autoreap: %s -> ECHILD\n", ignore ? "SIG_IGN" : "SA_NOCLDWAIT");
}
static void job_states(void) {
    int st;
    pid_t p = fork(); CHECK(p >= 0);
    if (!p) { raise(SIGSTOP); for (;;) pause(); }
    CHECK(waitpid(p, &st, WUNTRACED) == p && WIFSTOPPED(st) && WSTOPSIG(st) == SIGSTOP);
    CHECK(kill(p, SIGCONT) == 0);
    CHECK(waitpid(p, &st, WCONTINUED) == p && WIFCONTINUED(st));
    CHECK(kill(p, SIGTERM) == 0);
    CHECK(waitpid(p, &st, 0) == p && WIFSIGNALED(st) && WTERMSIG(st) == SIGTERM);
    puts("job: STOPPED -> CONTINUED -> SIGTERM");
}
static int gates[2];
static void *worker(void *arg) {
    (void)arg;
    recv_byte(gates[0]); return NULL;
}
static void leader_exit(void) {
    int ready[2], st; siginfo_t si = {0};
    CHECK(pipe(ready) == 0 && pipe(gates) == 0);
    pid_t p = fork(); CHECK(p >= 0);
    if (!p) {
        close(ready[0]); close(gates[1]);
        pthread_t t; CHECK(pthread_create(&t, NULL, worker, NULL) == 0);
        send_byte(ready[1]); close(ready[1]);
        pthread_exit(NULL);
    }
    close(ready[1]); close(gates[0]);
    recv_byte(ready[0]); close(ready[0]);
    // Poll the group leader's proc state, with timeout.
    char s = '?';
    for (int i = 0; i < 200; i++) {
        s = proc_state(p); if (s == 'Z') break;
        usleep(10000);
    }
    CHECK(s == 'Z');
    CHECK(waitid(P_PID, p, &si, WEXITED | WNOHANG) == 0 && si.si_pid == 0);
    send_byte(gates[1]); close(gates[1]);
    CHECK(waitpid(p, &st, 0) == p && WIFEXITED(st));
    printf("group: leader state=%c while worker alive, waitid no event, then reaped\n", s);
}
static void pidfd_wait(void) {
#ifdef SYS_pidfd_open
    int gate[2]; siginfo_t si = {0};
    CHECK(pipe(gate) == 0);
    pid_t p = fork(); CHECK(p >= 0);
    if (!p) { close(gate[1]); recv_byte(gate[0]); _exit(21); }
    close(gate[0]);
    int fd = syscall(SYS_pidfd_open, p, 0);
    if (fd < 0) {
        int e = errno;
        send_byte(gate[1]); close(gate[1]); CHECK(waitpid(p,NULL,0) == p);
        printf("pidfd: skipped errno=%d\n", e); return;
    }
    struct pollfd f = { .fd = fd, .events = POLLIN };
    CHECK(poll(&f, 1, 0) == 0);
    send_byte(gate[1]); close(gate[1]);
    CHECK(poll(&f, 1, 3000) == 1 && (f.revents & POLLIN));
    // Linux P_PIDFD idtype is 3; numeric compatibility for older libc headers.
    int r = waitid((idtype_t)3, fd, &si, WEXITED | WNOWAIT);
    if (r != 0) {
        int e = errno; CHECK(waitpid(p,NULL,0) == p); close(fd);
        printf("pidfd: poll ready, waitid skipped errno=%d\n", e); return;
    }
    CHECK(si.si_pid == p && si.si_status == 21);
    CHECK(waitid((idtype_t)3, fd, &si, WEXITED) == 0 && si.si_status == 21);
    close(fd);
    puts("pidfd: poll ready, peek status=21, reap status=21");
#else
    puts("pidfd: skipped: SYS_pidfd_open unavailable");
#endif
}
int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    wait_semantics(); autoreap(1); autoreap(0); job_states(); leader_exit(); pidfd_wait();
    return 0;
}
```

```sh
cc -std=gnu11 -O2 -Wall -Wextra -pthread exit-lab.c -o exit-lab
timeout 15s ./exit-lab
```

本轮实际执行环境为 Linux 6.18.64 x86_64 GNU/Linux，编译命令成功，程序返回值为零。输出如下：

```text
wait: WNOHANG=0, WNOWAIT status=37 state=Z, reap=37, ECHILD
autoreap: SIG_IGN -> ECHILD
autoreap: SA_NOCLDWAIT -> ECHILD
job: STOPPED -> CONTINUED -> SIGTERM
group: leader state=Z while worker alive, waitid no event, then reaped
pidfd: poll ready, peek status=21, reap status=21
rc=0
```

这六行分别对应六项断言性实验，其中自动回收的两个变体各占一项；pidfd 未被跳过。初次运行发现 fork 后重复输出，定位为用户态 stdout 缓冲继承，增加 setvbuf 后重新执行通过。无重复输出的最终程序才记录为验证基线。这个插曲本身也说明，调试日志重复不一定表示内核事件发生两次，应先排查日志缓冲和输出路径。

| 验收项 | 预期 | 临时环境结果 | ARM64 固定版本 |
|---|---|---|---|
| WNOHANG / WNOWAIT / 僵尸 | 状态与错误码符合预期 | 通过 | 待实测 |
| SIG_IGN 自动回收 | ECHILD | 通过 | 待实测 |
| SA_NOCLDWAIT 自动回收 | ECHILD | 通过 | 待实测 |
| 停止、继续、终止 | 三类事件分别确认 | 通过 | 待实测 |
| 组长提前退出 | 活工作线程存在时无退出事件 | 通过 | 待实测 |
| pidfd | poll 就绪，观察与消费退出信息 | 通过 | 待实测 |

临时环境实测不能替代 ARM64 v6.12.121 验收；尤其具体的内核锁竞争、RCU 延迟和跟踪点时序还没有在目标环境采集。

## 十、跟踪点辅助诊断及已知限制

固定标签的 sched 跟踪事件把退出、释放和等待分别表达。sched_process_exit 在退出者完成 exit_mm 后、后续文件等清理之前触发；sched_process_free 在 delayed_put_task_struct 回调中调用，不能将其直接解释为所有相关内存必然立即释放；sched_process_wait 在 do_wait 入口触发，记录等待者的 comm 与目标 PID，对 PIDTYPE_MAX 等场景还应结合选择器理解，不能把该字段一概当成当前任务 ID。

目标设备具备跟踪权限时，优先使用 tracefs 实例隔离实验记录，避免破坏其他正在运行的诊断任务。确认 events 及其 format 后再设置过滤器。如使用 trace-cmd，可以先查询事件是否存在，然后对实验进程短时采集。禁止为了追踪退出而长期打开高频全系统事件。

```sh
# 仅在经过授权的独立开发板执行
trace-cmd list -e | grep -E 'sched_process_(exit|free|wait|fork)'
trace-cmd record -e sched:sched_process_exit -e sched:sched_process_free \
  -e sched:sched_process_wait -e sched:sched_process_fork -- ./exit-lab
trace-cmd report
# 用户态系统调用验证
strace -ff -e trace=wait4,waitid,pidfd_open,poll,exit_group,exit -o wait.trace ./exit-lab
```

本轮临时环境尝试 strace 时实际出现 PTRACE_TRACEME 和 PTRACE_SETOPTIONS 的 Operation not permitted，未获得有效系统调用跟踪；tracefs 调度事件目录未显示为可用，未执行内核跟踪。以上为目标测试环境的复现命令，而不是已经取得的 trace 数据。不得将缺少权限解释成内核功能故障。

阅读跟踪时首先核对 CPU、任务标识、进程组身份、时钟源以及日志是否丢失。多个 CPU 的事件存在实际并发，建议用同一单调时钟关联用户态及内核态记录；不同设备上的时间戳不能直接排序，除非已有明确的同步精度和误差范围。测量退出到回收的时间差可帮助定位管理进程是否及时消费，但不应预设固定毫秒阈值。不同负载、任务资源和调试配置可能导致差值不同。

## 十一、车辆上下电与远程诊断检查表

车载系统在下电后快速恢复供电的场景中，应把下面的时间边界分别纳入问题记录：收到业务下电请求、开始退出旧服务、接收应用退出结果、完成线程组回收、完成设备和通信资源清理、启动新实例及达到业务可用状态。服务进程代际可以采用单调递增标识，并与业务状态号和时间戳一同记录，避免旧服务的迟到事件误修改新实例状态。是否等待以及如何超时降级由业务安全要求和平台架构决定。

```mermaid
flowchart TD
    A[服务退出超时或重启冲突] --> B{核对目标身份及命名空间}
    B --> C{是否已出现退出事件}
    C -->|否| D[检查线程、调度状态、阻塞资源及服务协议]
    C -->|是| E{等待结果已消费}
    E -->|否| F[检查父进程等待策略和并发消费]
    E -->|是| G[检查设备与共享资源是否仍有引用]
    D --> H[保存授权的最小诊断证据]
    F --> H
    G --> H
    H --> I[核对电源状态机与新旧实例代际]
```

如果发现大量僵尸，先按父进程聚类和记录增长趋势，再检查父进程是否及时清理所有孩子，不通过对僵尸发送信号重复尝试。若是长时间不可中断睡眠，则应排查阻塞的文件系统、设备请求、驱动与进程退出事务。若服务在日志中已经退出但硬件仍忙，应把设备关断、引用计数和跨域通信完成作为独立条件观察，而非将退出码当作物理设备空闲的证明。

对于 Android，系统框架电源事件、init 服务重启、电源 HAL 设备管理与 MCU 状态各有自己的职责；Yocto 中系统管理进程、网络管理、设备驱动也具有对应层次。本文提出的是通用分析方法，没有读取或引用公司内部代码、日志和协议。若通过远程诊断 Agent 采集状态，应限制目标身份、记录最必要的公开或经授权信息，避免将日志全文、用户数据、设备凭据等写入公共仓库。

## 十二、复习及下一步

- 为什么必须区分 waitpid 的返回零与 ECHILD？怎样通过门控稳定复现两种返回？
- 为什么 WNOWAIT 的成功不能保证第二次等待由同一个线程获得相同事件？怎样构造两个竞争等待者并验证最多一次消费？
- 显式忽略 SIGCHLD 与默认处置有哪些回收差异？改变信号策略时为何需要恢复原动作？
- 为什么停止与继续事件不能用于认定进程已经释放资源？哪些接口能够读取关联事件？
- 对于组长为 Z、线程组仍有活动成员的场景，内核在哪两个路径延迟与最终完成父进程通知？
- 在 pidfd 就绪后为什么仍需明确调用等待接口？如何避免对重复 PID 的错误关联？
- 设计一次车辆快速下上电的故障跟踪，把用户态请求、退出事件、回收事件、设备状态及新服务实例可用时点分开，并说明每个时间点的观测限制。

通过这些实验，应该能从应用可观察的行为倒推出内核退出与等待协议的边界，并理解退出事务的并发异常不一定表现为崩溃。目标 ARM64 环境完成同套实验后，需要补充实际 trace、编译器版本和配置证据；若预测与实测不符，应回到对应源码分支，核对镜像补丁与接口限制。下一专题进入 kthread，继续深入内核线程的启动、运行、停止及生命周期差异。

关联：[009-A 架构与数据结构](Day-009-A-exit-wait.md)；[009-B 源码、并发与异常](Day-009-B-exit-wait.md)。
