# Day 006-C｜进程状态、线程等待与车载 Linux/Android 诊断实验

> 基线 Linux v6.12.121，ARM64。承接 006-A 身份与资源模型及 006-B 对象生命周期。本文从源码导出接口出发组织可复现诊断实验，不要求在量产设备运行。所有实验尚未实际执行，输出描述均为预期或教学示例。

## 1. 为什么系统服务卡顿首先需要建立线程证据

汽车软件中的“服务异常”经常表现为界面不更新、硬件响应延迟、系统休眠准备超时或周期任务没有按期执行。日志通常会提供服务进程名、线程名、错误时间或业务请求编号，但这些信息未必直接反映任务的内核执行状态。即使进程没有退出，其中处理关键请求的线程也可能长时间等待锁、等待驱动返回、等待其他服务的响应，或者虽已能够运行却没有及时获得 CPU。

诊断的目标不只是生成一份线程列表，而是找出从业务事件发生到对应线程完成工作的因果链。首先明确哪个系统实例、哪个线程以及哪次业务请求；然后判断线程此刻属于执行或者等待的哪个阶段；再利用连续样本和内核事件确定它为什么停留在该阶段。最后沿着依赖寻找真正能够推动状态改变的其他执行实体。这个过程既包含调度器视角，也需要结合业务协议和设备状态，不能预先假设故障一定发生在内核中。

若直接把任务描述符的某个标志解释为业务锁，容易混淆不同层级。例如 Android Framework 的电源锁是一种电源状态约束，而 Linux 任务睡眠和唤醒用于控制执行实体的调度。应用锁尚未释放可以阻碍系统进入某种电源状态，但不意味着持锁线程始终运行；持锁对象可能已经关联了一个处于正常等待状态的服务。相反，CPU 活跃也可能是其他线程或中断引起的。必须把这些层面的证据分开采集，再基于时间线关联。

## 2. 固定版源码地图

本篇核验以下五个 stable 同标签镜像文件。官方入口：[kernel.org v6.12.121](https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/tree/?h=v6.12.121)。此前官方直接访问受限，沿用已验证的镜像路线；未独立验证发布源码包签名和哈希。源码用于解释导出接口，并不承诺所有 Android 设备均开放这些接口。

| 固定标签文件 | 焦点 | 文件 blob SHA |
|---|---|---|
| [include/linux/sched.h](https://github.com/gregkh/linux/blob/v6.12.121/include/linux/sched.h) | 状态、调度和身份字段 | `139735e265c5d055c89392d549d30070f2ebb825` |
| [fs/proc/array.c](https://github.com/gregkh/linux/blob/v6.12.121/fs/proc/array.c) | 状态转换为文本、进程统计 | `e5001b5fc3f0196db7c2656f098ee56b4632a906` |
| [fs/proc/base.c](https://github.com/gregkh/linux/blob/v6.12.121/fs/proc/base.c) | 等待位置、栈、调度统计的权限与配置 | `0f58fe8697c4edfea3529723fe7a4202d8369582` |
| [include/trace/events/sched.h](https://github.com/gregkh/linux/blob/v6.12.121/include/trace/events/sched.h) | 唤醒、切换、创建退出追踪事件 | `9ea4c404bd4ef3efab26e0d1f135a329d21e69de` |
| [kernel/sched/core.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/sched/core.c) | 首次唤醒及调度切换边界 | `04d09274f0b153399084cf8e432663d27470861a` |

## 3. 从 task_struct 到 procfs 状态接口

用户空间一般不直接访问任务描述符。内核通过 procfs 等接口把部分任务属性转换为可读取的文本。在 `fs/proc/array.c` 中，`get_task_state()` 利用任务状态索引选择对应的文字；该数组包含运行、睡眠、不可中断类等待、停止、跟踪停止、死亡、僵尸、停放以及特殊空闲报告状态。它不是把内部所有状态位逐字打印，而是面向外部诊断的归类接口。不同内部状态可能落入同一报告类别，且不同版本的映射应当按源码确认。

| 报告状态 | 可用的初步解释 | 需要额外验证 |
|---|---|---|
| R | 可运行或正在执行 | 调度切换、所在 CPU、运行队列延迟 |
| S | 睡眠等待 | 等待位置、唤醒源、是否为正常事件循环 |
| D | 通常表示不可中断类等待 | 内核栈、设备操作、锁与完成量 |
| T/t | 停止或跟踪停止 | 是否有停止信号、调试或跟踪行为 |
| Z | 僵尸，保留退出报告 | 父进程回收行为、线程组状态 |
| X | 死亡类报告状态 | 生命周期与采样竞争 |
| P/I | 停放、特殊空闲报告 | 内核线程职责、热插拔或其他等待条件 |

状态是采样瞬间的报告，不是对过去一段时间的总结。频繁变化的任务可能在多次采样中恰好均显示睡眠，然而两次采样之间已经执行了大量短任务。如果只根据十秒前的一行状态解释随后发生的业务故障，就没有足够证据。也不能因为看到多个线程处于 S 就判定系统故障：后台事件循环通常在无工作时睡眠，这正是正常节能的行为。D 状态同样不只对应磁盘操作，可能来自其他内核等待路径。

`proc_pid_status()` 的组织方式说明不同字段使用不同获取协议。首先取得目标任务的内存描述符引用，再构建任务名、身份状态等信息；如取得了内存描述符，则输出内存相关信息，在结束后归还该引用。随后生成信号、权限、CPU 掩码及上下文切换统计等。内部的 `task_state()` 在 RCU 读侧保护下查询亲缘和身份，取得凭据引用，并在任务锁下观察部分文件系统与描述符表字段。完成这些步骤后才逐项输出文本，并适时归还凭据。

```mermaid
flowchart TD
    U["用户读取 /proc/PID/task/TID/status"] --> P["proc_pid_status"]
    P --> A["get_task_mm：独立资源引用"]
    P --> B["task_state"]
    B --> R["RCU：亲缘与身份"]
    B --> C["凭据引用"]
    B --> L["task_lock：特定资源字段"]
    P --> S["信号、权限、CPU 掩码"]
    P --> V["自愿及非自愿切换计数"]
    A --> O["释放内存引用"]
    R --> O2["输出文本：非全局原子快照"]
    S --> O2
    V --> O2
```

这进一步验证了前两篇介绍的生命周期与字段同步原则：即使同一个内核函数输出一份状态文件，也不是持有一把全局锁把整个任务状态原子冻结后再打印。采集端应该给每次读取标记时间，并允许部分字段因任务正在变化而属于略有不同的观察时刻。读文件期间线程退出导致文件消失也是正常并发，采集程序应把它作为独立状态记录，而不是误判为某个字段的数值为零。

## 4. 三种诊断接口的区别

### 4.1 等待位置 wchan

`proc_pid_wchan()` 位于 `fs/proc/base.c`，由符号相关配置保护。它获取目标信号对象的 exec 更新读锁，检查调用者是否有适当的访问权限，然后通过架构相关等待位置获取接口尝试解析符号。若不能得到允许且可解析的符号，则可输出零。输出零并不一定代表线程毫无等待，它还可能是权限不足、采样时运行状态已改变或无法解析符号。缺失节点也可能与内核配置有关。

等待位置有助于第一步给线程分类：例如判断是否停在某类同步等待或某类 I/O 路径。然而一个符号只能表达观测到的调用位置，无法保证准确标识锁的拥有者或触发硬件完成的实体。需要进一步取得栈或更具体的业务跟踪信息。不能用一个符号名直接替代根因复盘。

### 4.2 内核栈 stack

同一文件中的 `proc_pid_stack()` 以栈跟踪配置作为编译条件，并检查初始用户命名空间相关的系统管理能力，还执行跟踪访问检查。随后取得目标的内核栈跟踪，输出符号化记录。引入这些权限限制有明确的安全原因：在任务可能并发运行的情况下查看栈具有竞争和信息暴露风险。

因此对于没有权限的 Android 量产环境，不应通过修改强制安全策略、任意放开调试接口或暴露整个内核内存来弥补数据缺口。可优先利用目标系统已经授权的诊断功能，或者把问题带入可控的调试镜像。内核栈不是 Java 线程栈或 native 用户栈；系统调用可能把用户空间等待转换为内核等待，两类栈需要借助线程身份与时间对照才能解释完整路径。

### 4.3 调度累计统计 schedstat

源码在调度信息配置启用条件下提供 `proc_pid_schedstat()`。当相关统计未启用时，可以报告三个零；启用时导出三个数值，分别来自任务调度实体累计执行时间、调度信息累计运行队列等待时间及调度次数相关计数。前两个时间值按纳秒理解，最后一个是计数。诊断之前需要确认接口存在和统计启用情况，并观察计数在实验中是否按预期增长。

对同一任务实例在两个时刻采集，可以计算以下指标：

```text
执行占比估算 = Δsum_exec_runtime / 采样窗口纳秒数
就绪等待 = Δrun_delay
运行次数变化 = Δpcount
平均每次调度等待估算 = Δrun_delay / Δpcount（计数非零）
```

这些指标是窗口累计量的变化，不是单条业务请求的端到端时延；同时，运行队列等待变化与运行次数的统计窗口可能存在跨边界片段，因此平均值只能作为近似。对于线程组，不要把各线程执行占比之和直接当作单核占比的上限。多线程可以在多核并行，进程总执行时间相对于墙钟时间可能超过一个 CPU 的容量。

## 5. 跨 CPU 事件证据：把等待拆成可观测区间

调度跟踪定义在 `include/trace/events/sched.h`。同标签对唤醒模板定义了任务名、线程编号、优先级、目标 CPU 等字段，并区分 `sched_waking`、`sched_wakeup` 与 `sched_wakeup_new`。前者保证在唤醒上下文触发；第二类反映任务实际被唤醒，不一定在发起唤醒的上下文；第三类用于新任务首次唤醒。三个事件不能简单合并成“任务已经执行”。

`sched_switch` 则记录前后两个执行实体的名称、身份和优先级，以及前一个任务被切换出去的报告状态。其状态编码对抢占具有特别处理，显示的附加标记用于表达抢占语义。更重要的是，跟踪事件内部直接使用任务字段中的编号，而 procfs 会进行命名空间转换。因此在容器或其他隔离环境采集时，要先建立编号映射，不能直接拿容器中用户看到的 PID 过滤宿主内核事件。

```mermaid
sequenceDiagram
    participant W as 唤醒者
    participant T as 目标线程
    participant Q as 调度器
    participant B as 业务逻辑
    T->>Q: 切出，等待条件
    W->>Q: sched_waking
    Q->>Q: sched_wakeup，任务变为可运行
    Note over Q,T: 就绪但等待 CPU
    Q->>T: sched_switch，目标获得 CPU
    T->>B: 处理业务请求
    B-->>T: 请求完成或再次阻塞
```

使用同一跟踪时钟、同一任务实例且事件序列完整时，可以按以下关系区分瓶颈。线程切出到有效唤醒之间主要是等待条件满足的区间；实际唤醒后到首次切入之间反映等待处理器执行的区间；从切入到后续切出的多个时间片之和可辅助分析执行耗时。业务完成可能发生在多个时间片之后，也可能跨线程、跨服务，故业务时间应由额外打点定义，不能把下一次切出自动等价为业务完成。

对于跨 CPU 关联，先检查所选跟踪时钟的可比较性，同时检查缓冲区丢失记录及采集开始结束边界。若一次唤醒接下来没有匹配到切换，原因可能是被采集区间截断、丢事件、线程身份混淆或线程确实等待较久。只有结合这些条件，才能把它作为调度延迟的候选证据。运行队列相关内部字段若无正确锁或快照机制，也不能任意读取后当成跨多个 CPU 的精确一致结果。

## 6. 实验环境：配置、权限和复现前提

以下实验使用 ARM64 Linux VM 或 QEMU virt。可以复用 006-A 的 Linux v6.12.121 交叉编译环境，使用四核、至少两个虚拟 CPU，根文件系统包括编译器、Python、procps、util-linux 与基本系统命令。建议 VM 内进行跟踪并保持宿主资源充足，记录宿主负载作为限制。模拟虚拟 CPU 的时延不能直接预测某个真实车载 SoC 的调度性能。本篇实验验证机制及计算方法，不规定硬件性能目标。

建议根据构建配置核查如下能力：procfs、SMP、调度信息及统计、内核符号、栈跟踪、事件跟踪和调试信息。配置项具体依赖以该版本 Kconfig 及最终生成的配置为准。实验不要求打开所有调试选项，因为增加调试功能本身会改变时间开销；不同的实验阶段可以使用不同构建，但每组对照需记录版本、配置与命令。

```bash
uname -a
cat /proc/cmdline
nproc
mount | grep -E 'proc|tracefs'
# 若内核提供压缩配置
zcat /proc/config.gz 2>/dev/null | grep -E  'CONFIG_(PROC_FS|SMP|SCHED_INFO|SCHEDSTATS|KALLSYMS|STACKTRACE|TRACING)='
# 若没有 proc 配置，检查与运行内核匹配的构建 .config
```

验收时在报告开头写清版本及系统实例，记录是宿主还是来宾、是否有 PID 命名空间隔离、是否使用调试内核、是否具有跟踪权限。命令失败应保存 stderr 与退出码。不同配置下缺失接口不意味着源码判断错误，需要区别配置裁剪与权限拒绝。

## 7. 实验一：构造忙线程、条件等待与周期任务

构造三个工作线程，分别模拟持续计算、等待条件和周期性处理。测试程序只在 VM 中占用有限资源，并在十几秒后自动结束。同步使用条件变量与原子停止标志，避免把用户代码的数据竞争错误误当作正常任务状态。周期线程在唤醒后处理短计算窗口，再进入下一次相对时间等待，因此它不是精确的实时周期控制器；真实周期性能实验应另行使用绝对时间与请求编号。

保存为 thread_states.c：

```c
#define _GNU_SOURCE
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/syscall.h>
#include <sys/prctl.h>
#include <time.h>

static atomic_int stop;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static void label(const char *s)
{
    prctl(PR_SET_NAME, s, 0L, 0L, 0L);
    printf("%s pid=%ld tid=%ld\n", s, (long)getpid(),
           (long)syscall(SYS_gettid));
    fflush(stdout);
}
static void *busy(void *arg)
{
    (void)arg; label("cpu_busy");
    unsigned long x = 1;
    while (!atomic_load(&stop)) {
        x = x * 1664525UL + 1013904223UL;
        asm volatile("" : "+r"(x));
    }
    return NULL;
}
static void *blocked(void *arg)
{
    (void)arg; label("cond_wait");
    pthread_mutex_lock(&mu);
    while (!atomic_load(&stop))
        pthread_cond_wait(&cv, &mu);
    pthread_mutex_unlock(&mu);
    return NULL;
}
static void *periodic(void *arg)
{
    (void)arg; label("periodic");
    struct timespec pause = {0, 100000000};
    while (!atomic_load(&stop)) {
        nanosleep(&pause, NULL);
        for (unsigned long i=0; i<100000; ++i)
            asm volatile("" : : "r"(i));
    }
    return NULL;
}
int main(void)
{
    pthread_t workers[3];
    void *(*fn[3])(void *) = {busy, blocked, periodic};
    int n = 0;
    label("leader");
    for (; n<3; n++) {
        int e = pthread_create(&workers[n], NULL, fn[n], NULL);
        if (e) { fprintf(stderr, "pthread_create: %d\n", e); break; }
    }
    if (n == 3) sleep(18);
    pthread_mutex_lock(&mu);
    atomic_store(&stop, 1);
    pthread_cond_broadcast(&cv);
    pthread_mutex_unlock(&mu);
    for (int i=0;i<n;i++) pthread_join(workers[i], NULL);
    return n == 3 ? 0 : 1;
}
```

```bash
cc -std=gnu11 -O2 -Wall -pthread thread_states.c -o thread_states
./thread_states > /tmp/thread_states.log &
P=$!
sleep 1
cat /tmp/thread_states.log
ps -T -p "$P" -o pid,tid,psr,stat,comm
for t in /proc/"$P"/task/*; do
  echo "=== $t ==="
  grep -E '^(Name|Tgid|Pid|State|Cpus_allowed_list|voluntary_ctxt_switches|nonvoluntary_ctxt_switches):' "$t/status"
  cat "$t/wchan" 2>&1
  cat "$t/schedstat" 2>&1
done
wait "$P"
```

预期忙线程持续积累执行时间，条件等待线程通常长时间处于睡眠，其等待位置可能显示同步相关内核路径；周期线程的状态会随采样时刻变化，自愿切换计数通常有所增长。请勿预先指定等待符号，因为具体 libc 实现、内核配置、架构与采样时刻会改变观测。若 wchan 输出零，也不要据此宣称不存在等待。验收标准是解释三种执行模式为何可能产生不同的状态与计数模式，并记录相应证据。

## 8. 实验二：定时采样并防止 PID 复用误关联

真实诊断需要多次采集，不能仅看一个 ps 输出。下面给出轻量 Python 脚本，它从目标进程的 task 列表枚举每个线程，并以 stat 中的启动时间字段辅助确认同一线程实例。这个字段在源码中根据启动时间与时间命名空间偏移转换为节拍数；不能把它直接作为纳秒时间，也不保证仅凭这一字段就跨设备唯一。脚本对读取前后身份不一致或文件消失进行标记，而不把失败当成合法零值。

保存为 sample_threads.py：

```python
import json, pathlib, sys, time
pid = int(sys.argv[1])
root = pathlib.Path("/proc") / str(pid)
duration = float(sys.argv[2]) if len(sys.argv) > 2 else 5
end = time.monotonic() + duration

def stat_start(p):
    s = p.read_text()
    # comm 可能包含空格甚至括号，取最后一个右括号
    r = s.rfind(")")
    if r < 0:
        raise ValueError("invalid stat")
    fields = s[r+1:].split()   # 从字段 3 起
    return int(fields[19])    # 字段 22：starttime

def load_status(p):
    out = {}
    for line in p.read_text().splitlines():
        k, sep, v = line.partition(":")
        if sep:
            out[k] = v.strip()
    return out

while time.monotonic() < end:
    stamp = time.monotonic_ns()
    try:
        tids = sorted((root / "task").iterdir(), key=lambda p: p.name)
    except OSError as e:
        print(json.dumps({"mono_ns": stamp, "pid": pid, "error": str(e)}))
        break
    for t in tids:
        row = {"mono_ns": stamp, "pid": pid, "tid": int(t.name)}
        try:
            a = stat_start(t / "stat")
            status = load_status(t / "status")
            row.update(start_ticks=a, name=status.get("Name"),
                       state=status.get("State"), tgid=status.get("Tgid"),
                       cpus=status.get("Cpus_allowed_list"),
                       voluntary=status.get("voluntary_ctxt_switches"),
                       involuntary=status.get("nonvoluntary_ctxt_switches"))
            try:
                row["schedstat"] = [int(v) for v in
                                    (t / "schedstat").read_text().split()]
            except (OSError, ValueError) as e:
                row["schedstat_error"] = str(e)
            try:
                row["wchan"] = (t / "wchan").read_text().strip()
            except OSError as e:
                row["wchan_error"] = str(e)
            if stat_start(t / "stat") != a:
                row["inconsistent"] = True
        except (OSError, ValueError, IndexError) as e:
            row["error"] = str(e)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    time.sleep(0.2)
```

```bash
./thread_states > /tmp/thread_states.log &
P=$!
sleep 1
python3 sample_threads.py "$P" 8 > /tmp/task-samples.jsonl
wait "$P"
head -n 6 /tmp/task-samples.jsonl
```

建议实验后按线程编号、启动时间和采样有效性分组，对相邻样本求统计差值。采样脚本每次枚举和多个文件读取不属于一个原子操作；即便前后启动时间相同，也不能保证中间所有字段完全一致。长期运行的正式采集器还需要记录系统启动标识、进程自身身份并处理计数回绕或重启。脚本适合作为简单验证，不适合作为未经审查的生产遥测服务。

预期验收包括：能够识别线程名与编号对应关系，识别接口不可用的错误行，比较忙线程与条件等待线程的执行累计差值；人工停止实验后，观察采集程序是如何结束或记录消失对象的。不得删除错误行后宣称所有采样都成功。

## 9. 实验三：制造可控的运行队列竞争

在拥有至少两个在线 CPU 的 VM 中，把测试进程限制到一个可用 CPU，让忙线程与周期线程竞争处理器，再与允许两个 CPU 的情况对比。具体选择的 CPU 号必须在 VM 的在线且允许集合内。下列示例假设 CPU 0 和 1 均可用。

```bash
taskset -c 0 ./thread_states > /tmp/one-cpu.log &
P=$!
sleep 1
python3 sample_threads.py "$P" 8 > /tmp/one-cpu.jsonl
wait "$P"
taskset -c 0,1 ./thread_states > /tmp/two-cpu.log &
P=$!
sleep 1
python3 sample_threads.py "$P" 8 > /tmp/two-cpu.jsonl
wait "$P"
```

在单核约束情况下，周期任务唤醒后可能需要等待忙线程释放处理器；在多核情况下则可能有另一处理器可供运行。不过实际平均和尾部等待还取决于虚拟 CPU 调度、后台任务、任务放置策略、优先级和采样干扰，因此不承诺等待时间必定按某个比例下降。对照应重复多次，并保存每轮运行的 CPU 约束、样本和跟踪是否完整的记录。不要仅凭某一次异常值论证平台调度器存在性能缺陷。

## 10. 实验四：用专用 tracefs 实例分析唤醒到真正执行

在授权测试机 root shell 中使用独立跟踪实例，不修改现有全局跟踪配置。首先确认事件和相应时钟存在，读取 format 以确认字段名称。下例不限制线程编号，因为线程启动后才能得到编号；短时间测试 VM 中可在结束后过滤。繁忙生产设备不宜直接采用这种全系统采集方法。

```bash
mountpoint -q /sys/kernel/tracing || mount -t tracefs nodev /sys/kernel/tracing
T=/sys/kernel/tracing/instances/task-diagnosis
mkdir "$T"
cat "$T/trace_clock"
for e in sched_waking sched_wakeup sched_wakeup_new sched_switch; do
    test -e "$T/events/sched/$e/enable" || { echo "missing $e"; continue; }
    cat "$T/events/sched/$e/format"
    echo 1 > "$T/events/sched/$e/enable"
done
echo 1 > "$T/tracing_on"
taskset -c 0 ./thread_states > /tmp/trace-thread.log
echo 0 > "$T/tracing_on"
cat "$T/trace" > /tmp/thread-diagnosis.trace
for f in "$T"/per_cpu/cpu*/stats; do
    echo "$f"; cat "$f"
done > /tmp/thread-trace-stats.txt
rmdir "$T"
```

在多 CPU 条件下应选择该实例支持且适于跨 CPU 比较的时钟，然后确认实际选项；本实验单 CPU 约束仍需记录时钟。检查每 CPU 的缓冲区统计、是否覆盖或丢失记录，再分析对应线程。若跟踪容量不足，可缩短窗口、限定目标事件或按身份配置事件过滤，不应把缺失事件当作没有唤醒。

请先找出周期线程的编号，然后在匹配的唤醒事件与下一次切换到该线程的事件之间计算时间差。示例中用符号化的时间点表示计算关系：若某次切入记为时刻 C，有效唤醒记为 B，发起唤醒记为 A，则调度等待候选区间是 C 减 B，而 A 到 B 是唤醒处理的区间。不得把 A 到 C 全部归为运行队列等待。线程执行后再次睡眠，就结束当前运行片段。若任务已经可运行，不能简单要求每次切入都存在紧邻的前一个唤醒事件；抢占后再获得 CPU 并非新的睡眠唤醒周期。

## 11. 车载工程诊断流程

```mermaid
flowchart TD
  A["业务异常：超时 / 无响应"] --> I["确认系统实例、线程身份及异常时间"]
  I --> E["读取连续状态与累计统计"]
  E --> R{"是否具有可运行证据"}
  R -->|长时间就绪| Q["对照唤醒、切换与 CPU 约束"]
  R -->|等待为主| W["wchan / 栈 / 业务依赖"]
  R -->|已经退出或重启| P["退出、回收、服务管理器日志"]
  Q --> H["检查负载、策略、控制组"]
  W --> H2["检查锁、I/O、通信、设备状态"]
  H --> V["验证一个可证伪的原因"]
  H2 --> V
  P --> V
  V --> T["复现、对照与回归验证"]
```

AAOS 环境应先借助系统支持的线程栈、服务日志、Perfetto 或授权的内核跟踪设施确定关键请求的上下游。对于电源准备阶段，把业务状态机的请求发起、完成回调以及线程调度事件纳入同一可校准时间基准；如果异步回调根本未发生，应沿对端服务和设备等待检查；若回调线程已经唤醒但排队较久，再关注处理器约束与竞争。Java 线程名可能与 procfs 中有限长度的任务名不同，必须结合 TID，而不是单纯做字符串匹配。

在 Yocto 与 systemd 环境中，可将守护进程的服务单元重启记录、控制组、允许 CPU 集合及线程等待信息配合分析。服务进程变更时重新建立身份映射。对于音频相关故障，音频回调周期超时既可能是调度延迟，也可能来自 DMA、设备中断、音频数据准备或其他任务等待，先用调度事件确定回调线程是否及时获得运行机会，再沿对应音频子系统路径检查，避免把所有卡顿统一归因为 CPU 负载。

在生产环境设计长期可观测性时，推荐使用轻量的常规采样和短时精确跟踪结合：平时记录业务请求身份、关键阶段时间戳及资源概况；异常发生后在授权范围内短时采集相关线程数据；限制采集时间、事件范围、存储空间与敏感内容；记录采样缺口和工具版本；确保诊断线程不会成为额外的性能或唤醒负担。跨多个 Linux 内核实例需要额外的时钟同步和实例身份，不能直接拼接不同内核的单调时钟数值。

## 12. 实验验收记录与复习

| 实验 | 最重要的可观察结果 | 尚未执行 |
|---|---|---|
| 线程状态对照 | 线程身份、不同执行模式与报告状态 | 是 |
| 连续采样 | 计数增量、读取失败、身份校验 | 是 |
| 单核与多核约束 | 允许集合与等待统计对照、多轮重复 | 是 |
| 调度跟踪 | 唤醒发起、实际唤醒、切换执行区间与丢失统计 | 是 |

每份实验记录建议包含现象、测试条件、原始证据、计算方法、支持的结论与不能支持的结论。若某条命令因权限或者配置无法执行，记为受限项并使用其他合法数据补充，不允许把预期输出写成真实运行结果。

自检问题：

1. 为什么 R 状态不能证明线程正在某个 CPU 上执行？如何进一步取证？
2. 等待位置为零的可能原因有哪些？
3. procfs 的一份 status 是否为全局一致的任务快照？从源码说明哪些保护是分别取得的。
4. 调度统计三个数字如何解释？为何全零不能直接理解为零负载？
5. 区分 sched_waking、sched_wakeup 和 sched_switch。
6. 如果容器内部线程编号与跟踪记录不一致，应当核查什么？
7. 如何在服务重启和进程号复用情况下避免错误关联时间序列？
8. 车载服务响应超时，如何先区分运行队列等待与通信对端未完成？
9. 为什么不能把所有 D 状态都解释成磁盘故障？
10. 为何 ARM64 QEMU 实验可以证明观察方法，却不能直接作为真实车载平台性能验收？

总结：诊断 task_struct 不只是读取字段，而是把字段保护、身份、状态转换、累计统计及时间线结合成可验证的故障证据。Day 006 的 A/B/C 由身份与资源关系、生命周期与引用、实践诊断组成完整知识单元。下一专题 Day 007 将深入 fork/clone 创建接口、资源共享参数、复制事务和工程实验。
