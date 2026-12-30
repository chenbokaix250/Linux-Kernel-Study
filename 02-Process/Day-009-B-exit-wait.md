# Day 009-B｜exit、wait 与任务回收：源码、并发与异常

> 基线：Linux v6.12.121，ARM64。本文聚焦退出事务的执行次序、通知和跨线程等待协议。A 篇讨论对象关系，C 篇将进一步展开实验。以下源码来自 gregkh/linux 固定标签镜像的完整文件读取，未独立校验 kernel.org 官方 tarball 哈希。实验方案未运行。

## 1. 先抓住两个并发问题

退出不是一次简单的释放操作。内核面对的是两种同时发生的活动：退出者自身必须在自己的执行上下文中拆除资源，外界则希望通过父子关系、线程组、PID 以及调试接口观察或消费退出结果。两个活动由不同 CPU 执行，没有理由认为彼此严格串行。尤其在 ARM64 弱内存序环境中，不能只凭源文件的书写顺序推断另外一个处理器已经看到了资源释放结果。

阅读本篇应不断问三个问题：谁拥有当前对象，什么条件使对象从可观察变为可回收，哪个同步原语确保观察者看到的是一致结果。答案涉及三层不同的同步域：任务拓扑由全局 tasklist_lock 保护；信号及线程组退出协作由 sighand 的 siglock 保护；能够越过拓扑锁而继续访问对象的读者依靠引用计数和 RCU。还存在专门的统计序列锁和内存屏障，不能把它们混为一种万能锁。

本篇不讨论整个地址空间的销毁算法，也不假定厂商的 Android GKI 分支与稳定版完全一致。我们只沿着已核验的退出和等待主链解释该版本保证了什么，再将其映射为可验证的工程现象。

## 2. 源码基准与证据

| 固定标签文件 | Git blob SHA | 本篇证据 |
|---|---|---|
| [kernel/exit.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/exit.c) | 5b1b1c52e72c557d2499d1e6d841827899c276b4 | do_exit、exit_mm、exit_notify、release_task、wait 全路径 |
| [kernel/signal.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/signal.c) | b89ff1e615adcfabe67fbb1b35a715827a80d343 | do_notify_parent、停止通知 |
| [kernel/exit.h](https://github.com/gregkh/linux/blob/v6.12.121/kernel/exit.h) | 278faa26a6532821c133f69ebc975b9503e66538 | wait_opts、waitid_info |
| [include/linux/sched.h](https://github.com/gregkh/linux/blob/v6.12.121/include/linux/sched.h) | 139735e265c5d055c89392d549d30070f2ebb825 | task_struct、退出与调度状态 |
| [include/linux/sched/signal.h](https://github.com/gregkh/linux/blob/v6.12.121/include/linux/sched/signal.h) | 32c464f94d6d4f107b30a1045d2cfef784f4dbb2 | signal_struct、sighand 与线程组 |
| [kernel/pid.c](https://github.com/gregkh/linux/blob/v6.12.121/kernel/pid.c) | 8552cc7edca488fbc82c16ee6aa231dae10f09e4 | PID 对象、查找与解除关联 |

源码路径应结合实际设备内核配置核对。这里保存的是文件内容对象的 SHA，并非源码提交的 SHA，也并非发行压缩包的校验值。

## 3. 退出路径是一项不可返回的事务

在 kernel/exit.c 中，exit 系统调用将普通退出码低八位左移八位后进入 do_exit；exit_group 则进入 do_group_exit。二者区别不是参数格式，而是范围：前者结束当前任务，后者要求线程组共同结束。用户态的库函数如何选择系统调用，应看实际 libc 实现，不能从函数名推定一定只退出一个线程。

do_group_exit 首先检查 signal 的 SIGNAL_GROUP_EXIT 标志；若已有人发布组退出码，则沿用该结果；若组内正处于多线程 exec 协调，则采用对应的零退出码分支。需要启动新一轮组退出时持有 siglock，再重复检查条件，最终发布组退出码、退出标志，并调用 zap_other_threads。第一次无锁检查节省常见路径的成本，第二次锁内检查才避免两个线程同时决定退出原因。这里的精髓是确定唯一的组退出语义，并不是让其他线程在本次函数调用返回之前瞬间消失。每个线程仍须走自己的退出路径。

进入 do_exit 后先执行 synchronize_group_exit，在 siglock 下递减 quick_threads，必要时确立组退出标志和退出码。随后是调试、核心转储协调、退出事件、异步文件操作取消和 exit_signals 等步骤；exit_signals 设置 PF_EXITING，使其他依赖退出状态的操作能够识别任务已进入退出流程。接下来释放 seccomp 相关资源并更新记账，采用 atomic_dec_and_test 对 signal->live 递减，只有最后一个活线程承担组级操作。这里的 live 与线程链表元素个数不能等同：已不再活跃的线程可能尚未解除拓扑关联，组长更可能以僵尸形式存在。把这两类判断混用会产生提前通知或重复释放。

最后活线程需要处理组定时器、最高 RSS 等组级收尾，并对全局 init 退出执行特别处理。全局 init 若最后线程退出，源码直接 panic；这是关键系统根进程不可失去的内核约束，与普通服务被杀后的重启策略不同，也不等同于任意 PID 命名空间里的编号一。

在资源拆除阶段，perf_event_exit_task 先于 exit_mm，注释明确解释采样可能接触地址空间，同时要在父进程被退出通知唤醒前交付继承的计数。紧接着是 exit_sem、exit_shm、exit_files、exit_fs、控制终端、命名空间、task work、架构线程资源及 cgroup 退出。这里的调用顺序具有依赖含义：资源使用者停止之后才能断开底层对象；共享资源使用各自引用计数协议，当前任务放弃引用不意味着其他线程或进程持有的对象立即销毁。

退出通知并不处于函数的最后一行。exit_notify 之后仍有连接器事件、内存策略、缓存以及栈记账等清理。随后禁用抢占、完成 RCU 与 lockdep 相关收尾，进入 do_task_dead，不再返回调用者。因而观察到退出事件不能据此证明内核对象和所有后续动作均已消失。

```mermaid
flowchart TD
    A[exit 或 exit_group] --> B[组退出协调]
    B --> C[PF_EXITING 与 live 递减]
    C --> D[统计和 perf 收尾]
    D --> E[exit_mm 与文件等资源]
    E --> F[exit_notify]
    F --> G{是否自动回收}
    G -->|是| H[EXIT_DEAD 与 release_task]
    G -->|否| I[EXIT_ZOMBIE 等待父进程]
    I --> J[wait_task_zombie 原子争抢]
    J --> H
    F --> K[退出者自身剩余清理]
    K --> L[do_task_dead]
    H --> M[RCU 延迟释放及引用归零]
```

图中两条分支不表示两个 CPU 的所有动作一定按图中纵向时刻排列；尤其 release_task 的触发与退出者自身的收尾可以交错。对象引用协议保证这种交错下结构仍然有效。

## 4. 地址空间切换：为什么需要明确的屏障

exit_mm 先运行 exit_mm_release。如果当前任务没有 mm 就直接返回，这是处理无用户地址空间任务或相关生命周期分支的必要检查。对有 mm 的任务，内核获取 mmap 读锁、通过 mmgrab_lazy_tlb 获得相应的惰性 TLB 引用，并检查 mm 与 active_mm 的关系。

关键片段是 task_lock 之后显式的 smp_mb__after_spinlock。源码注释具体指向 membarrier 的快速路径：远程处理器遍历任务或运行队列时，可能因为看到目标任务已经没有 mm，或者不再具有相应的 membarrier 状态而不发送 IPI。若退出任务此前的用户内存访问尚未按要求排序，这个优化就可能破坏 membarrier 的保证。因此需要在发布 mm 为空以及更新运行队列的 membarrier 状态前，建立对先前内存访问的排序约束。不能依据 ARM64 上自旋锁通常有获取释放语义而省略这里特定的屏障。

随后局部禁用中断，保存用户 dumpable 相关状态，将 current->mm 置空，调用 membarrier_update_current_mm，再进入 lazy TLB；恢复本地中断并释放任务锁。之后释放 mmap 读锁，更新 mm owner 候选并执行 mmput。如果当前任务曾被标记为内存耗尽的受害者，还退出对应的 OOM 受害者状态。

这段代码说明逻辑关联已断开与地址空间物理回收是不同事件。mm_users 下降后是否销毁映射取决于是否仍有使用者；惰性 TLB 及其他引用又属于另外的生存期。设备上看到退出者仍保留部分内核记账，不能立即判定泄漏；相反，如果长时间资源不下降，需检查共享引用、驱动持有对象及退出阶段是否真正完成。

在配置了内存控制组的场景中，mm_update_next_owner 还会尝试在孩子、兄弟乃至其他进程中寻找共享 mm 的新拥有者。找不到且存在其他使用者时可以把 owner 设为空，注释说明可能与交换、proc、ptrace 或页迁移等临时获取引用过程竞争。owner 是管理和记账关联，并不是判断地址空间是否有效的唯一指针。

## 5. 父子关系变更与退出通知的锁协议

exit_notify 持有 tasklist_lock 写锁并关闭本地中断，先调用 forget_original_parent。父进程离开时，需要让仍活着的子进程能够被某个合适的新父进程观察和回收。find_child_reaper 先查当前 PID 命名空间的回收者；如果退出者就是回收者，尝试同线程组中尚未设置 PF_EXITING 的任务。若没有可用线程，函数存在释放并重新获得 tasklist_lock 的分支，先处理待回收列表，再执行命名空间清理。阅读调用者时必须允许这个暂时解锁窗口，不能假定函数整个执行期间拓扑完全静止。

真正为普通孤儿选择新回收者的 find_new_reaper 优先同线程组活线程；其次寻找满足条件的上级 child subreaper，并限制在相应 PID 命名空间层级；最后才退回命名空间回收者。采用线程组内接替时，不需要将此次变化当作跨进程父子关系重建；跨组迁移则调用 reparent_leader，调整退出信号并处理已经退出的孩子及孤儿进程组情况。

forget_original_parent 遍历孩子及其线程，以 RCU 指针发布 real_parent，对非 ptrace 任务同步 parent。已注册父死亡信号的任务还可能收到对应信号。它不是简单修改一个 PPID：调试器父关系、信号通知、链表迁移和组级语义必须一致。源码最后通过链表拼接将旧父进程的孩子列表移交。所有需要执行完整 release_task 的对象先进入临时 dead 列表，避免在持有拓扑写锁时再次获取该锁。

完成拓扑处理后，exit_notify 将退出状态设为 EXIT_ZOMBIE，并按状态决定通知及自动回收。若组长已退出但仍有子线程，不能把它视作最终可等待回收的组长；delay_group_leader 是重要门槛。普通非组长线程一般立即自动回收。组长在其余线程全部离开时才通知父进程；ptrace 路径需考虑是否为被调试组长、组是否为空以及调试者是否改变了父关系。pidfd 通知也与组长的可见性有关，不能把每个线程的退出事件等同于整个进程可等待。

kernel/signal.c 中的 do_notify_parent 在任务拓扑锁保护下读取父进程身份，通过 RCU 构造父命名空间可见的 PID 和 UID，并在父进程的 siglock 内判断是否发送信号、是否允许自动回收。显式 SIGCHLD 设置为 SIG_IGN 或 SA_NOCLDWAIT 时，普通非调试退出能够自动回收；默认信号处置虽然通常不要求应用显式信号处理，却不等同于显式设置忽略后的自动回收条件。即使信号不发送，函数仍然调用 __wake_up_parent，因为等待者可能需要发现已不存在可等待的孩子并返回 ECHILD。

因此用户态既不能把 SIGCHLD 次数当作退出次数，也不能把没有收到 SIGCHLD 当作没有退出。标准信号可能合并，等待结果才是消费退出事件的接口。这也是服务管理器应循环收割而不是在一次信号回调中仅调用一次 wait 的原因。

## 6. 等待端：先登记，再检查，避免丢失唤醒

wait_opts 定义于 kernel/exit.h，包含选择 PID 类型的 wo_type、过滤条件 wo_flags、引用的 wo_pid、结果结构与状态码、资源统计指针、等待队列项 child_wait 和 notask_error。它把系统调用参数翻译为内部可复用等待协议；waitid_info 则只保存 PID、UID、原因和状态，不直接持有用户指针。

kernel_wait4 根据 upid 转换选择器：负一代表全部孩子，零代表当前进程组，其他负值表示指定进程组，正值表示目标 PID；特殊 INT_MIN 直接拒绝，避免有符号取反溢出。wait4 隐式加入 WEXITED。kernel_waitid_prepare 则显式校验选项必须包含至少一种事件类型，并区分 P_ALL、P_PID、P_PGID、P_PIDFD；非阻塞 pidfd 可使内部等待带 WNOHANG，而调用本身没有指定 WNOHANG 时相应路径可能返回 EAGAIN。

do_wait 首先初始化队列项并加入 current->signal->wait_chldexit，随后才把当前任务设置为可中断且可冻结的睡眠状态并执行 __do_wait。这样建立了经典的先登记后检查模式：若孩子已经退出，扫描可以立即找到；若孩子在检查之后退出，已登记的等待者能够被唤醒。若只是某个不符合条件的孩子触发事件，醒来仍要重新扫描，而非直接返回成功。

__do_wait 将 notask_error 初始化为负 ECHILD，检查目标 PID 是否已有相应任务关联，再获取 tasklist_lock 读锁。选择单个 PID 时使用 do_wait_pid 快速路径，根据 PIDTYPE_TGID 查找自然子进程，根据 PIDTYPE_PID 查找可等待的调试目标，并进一步检查有效父子关系。其他选择器则遍历当前线程的孩子和调试列表，除非设置 __WNOTHREAD，否则还遍历同组其他线程。这样多个线程可以协作等待本进程的孩子，同时也带来竞争同一个退出结果的可能性。

每个候选交给 wait_consider_task。它首先通过 READ_ONCE 读取 exit_state，排除 EXIT_DEAD，执行 PID 和 clone 类别过滤，识别 EXIT_TRACE 对自然父进程是否仍有等待价值，然后根据组长延迟回收和 ptrace 可见性选择僵尸消费、停止事件或继续事件分支。如果某候选虽尚无事件，但未来可能产生匹配事件，则清除 notask_error。扫描结束意味着三种语义：没有合格孩子时返回 ECHILD；有孩子但没有事件且指定 WNOHANG 时返回零；有孩子但没有事件且允许阻塞时返回内部 ERESTARTSYS。

do_wait 将最后一种情形解释为继续等待的条件。如果当前有待处理信号则离开循环，交给系统调用重启或中断机制；否则 schedule 后重试。循环无论何种退出路径都恢复 TASK_RUNNING 并删除等待队列项。这与真正的错误返回不同，用户态不应直接把内核内部 ERESTARTSYS 当成普通 errno。调用者需要处理 EINTR 以及实际 libc 的行为。

```mermaid
sequenceDiagram
    participant P as 父线程
    participant Q as wait_chldexit
    participant C as 退出子任务
    P->>Q: 注册等待项
    P->>P: 设置可中断状态并检查
    C->>C: 发布 EXIT_ZOMBIE
    C->>Q: 按目标任务唤醒
    Q-->>P: 符合过滤条件则唤醒
    P->>P: 重新检查与原子消费
    P->>Q: 移除等待项
```

pid_child_should_wake 的过滤条件检查目标 PID、以及 __WNOTHREAD 下的父线程身份；唤醒只是提示而非退出结果所有权。若等待者从睡眠中醒来却没有拿到退出结果，可能另一个等待线程已消费，或只是停止、继续、信号等状态变化。

## 7. 僵尸的唯一消费者：cmpxchg 与引用协议

wait_task_zombie 调用时保证 tasklist_lock 读锁已持有。若未要求 WEXITED 就不处理该事件。若要求 WNOWAIT，读取组退出或任务退出码，增加 task_struct 引用后释放拓扑读锁；必要时统计资源，然后归还引用，最后填充等待信息。WNOWAIT 的意思是观察而不消费，并不意味着永久锁定这个孩子：另一个线程仍可能在观察者返回前使用普通等待取得回收权。因此监控线程不能把一次 WNOWAIT 观察当作独占交接承诺。

正常回收采用 cmpxchg 将 p->exit_state 从 EXIT_ZOMBIE 改为 EXIT_DEAD，或在被 ptrace 改父的组长情形改为 EXIT_TRACE。两个父线程可能同时持有读锁并观察同一个僵尸，但只有一个比较交换能够成功；失败者返回零，继续扫描。这是原子所有权协议的关键。只加拓扑读锁是不够的，因为读者允许并发；如果简单写入 EXIT_DEAD，那么两个线程都可能认为自己拿到回收权，重复累计资源、解除 PID 关联或释放对象。

成功者释放 tasklist_lock，避免把资源统计和后续操作置于长时间持有的全局锁下。对最终回收的组长，内核把线程组及已经回收子进程的统计合入当前父线程组的 signal_struct。这些字段又由父线程的 stats_lock 序列锁保护，防止不同等待线程同时累计其他孩子时丢失统计。退出码优先采用已发布的组退出码，否则使用任务退出码。用户态必须通过 WIFEXITED、WEXITSTATUS、WIFSIGNALED 等宏解释 wait4 的编码状态，不能直接将原始整数当退出原因。

当状态是 EXIT_TRACE，回收者重新获取拓扑写锁，调用 ptrace_unlink 并把通知转交自然父进程；自然父进程可能仍需要看见僵尸，也可能要求自动回收。这个分支说明调试器与自然父进程不是同一退出事件通道，两阶段可见性由不同状态协调。普通场景则直接进入 release_task。

停止和继续事件使用另一套协议。wait_task_stopped 在 siglock 内重新检查停止码，若没有 WNOWAIT 就清零已经消费的停止信息；wait_task_continued 则重新检查并消费 SIGNAL_STOP_CONTINUED 标志。两者在离开拓扑锁前都先取得对象引用。不能将这些操作解释为所有线程已经退出，更不能因为收到停止通知就释放整个进程的业务资源。

## 8. 从逻辑回收走到真正的结构释放

release_task 先处理用户进程计数和 cgroup_release，随后获取 tasklist_lock 写锁，执行 ptrace_release_task、取得线程 PID 引用并执行 __exit_signal。在 __exit_signal 中，持有目标 sighand 的 siglock，聚合死亡线程统计，使用 stats_lock 保护统计更新，并执行 __unhash_process；后者解除 PID 关联、删除任务或线程链表节点。组长还需要解除 TGID、PGID、SID 等对应关联。这里的解除关联与 PID 对象内存释放不同，PID 本身可能仍有其他持有者。

__exit_signal 用 smp_store_release 将 sighand 指针置空，与相关获取路径的内存序约束配对，确保之前的状态变更得到正确发布。源码在关闭了拓扑及信号保护后，再执行 proc_flush_pid、put_pid、release_thread 及 put_task_struct_rcu_user。后者只有在 rcu_users 归零时才通过 call_rcu 安排 delayed_put_task_struct；该回调还负责一些延迟清理并调用 put_task_struct。最终任务内存释放还需满足其他引用约束，不意味着运行到 EXIT_DEAD 的瞬间即刻释放。

若回收者正是最后一个非组长线程且组长早已成为僵尸，release_task 检查 thread_group_empty 与组长退出状态，必要时通知组长的父进程；若通知的返回结果表示自动回收，令组长进入 EXIT_DEAD 并通过 repeat 路径处理。它补齐了组长提前退出的边界情形，避免父进程永远等待一个已经没有活线程的组。

另一方面，make_task_dead 处理内核严重故障，不是普通应用退出流程的等价替代。它检查中断上下文和 idle 任务等不能正常退出的条件，必要时修正本地中断和抢占状态，并通过 oops_count 与 oops_limit 限制反复错误造成的引用泄漏风险。若已带 PF_EXITING 又递归出错，源码选择特殊处理并要求最终重启，而不是承诺完全回滚。工程上应把这种情况视为内核一致性已受损，不能用用户空间重启服务证明系统恢复正常。

## 9. 车载 Android / Yocto 的故障分析映射

对于 Android 座舱或智能驾驶的下电流程，框架请求终止、进程实际离开用户空间、父进程收割退出状态、全部内核资源归还、驱动完成设备关断是不同观测点。电源状态机如果把收到应用退出通知直接映射为设备已空闲，就可能与下一次快速上电发生竞争。应以业务定义的注销完成、驱动电源状态及必要的服务管理回收确认作为分层证据，不能只依赖 PID 不存在。

例如某服务收到退出信号后迟迟未重启：先核对其是否还有活线程，区分可中断等待、不可中断阻塞与僵尸；再判断管理进程是否仍以正确身份等待以及 SIGCHLD 处置是否改变；接下来查看是否出现重启竞态使多个管理路径竞争相同退出结果。若目标已是僵尸，应检查父进程的消费逻辑而非再次发送 SIGKILL。若目标陷入不可中断状态，需继续查阻塞所在资源，例如文件系统、设备 I/O 或驱动完成量，而不是认为信号已成功投递便一定能立即退出。

使用 pidfd 在支持相应接口的系统中可以降低数字 PID 重用导致的误操作风险，但仍需验证目标内核、libc、权限和安全策略；它不是替代所有服务生命周期协议的统一控制接口。Android 的 init、应用孵化与进程管理策略，以及 Yocto 上的 init 系统或 systemd 配置存在差异，本篇不把稳定版源码推导为特定车型的已验证行为。建议在测试设备上结合实际 BSP 补丁和公开接口建立退出链路时序，并避免采集用户数据或内部专有日志。

## 10. 可以复现的最小验证设计（未执行）

环境：独立 ARM64 Linux 测试机或 QEMU 来宾，内核 v6.12.121，具备 C 编译器和 procfs；禁止在行车或量产设备上故意制造退出阻塞。先记录 uname、内核配置、PID 命名空间及当前用户权限。以下程序验证普通等待、只观察与双等待线程竞争，执行结果仍需在目标系统确认。

```c
#define _GNU_SOURCE
#include <pthread.h>
#include <sys/wait.h>
#include <unistd.h>
#include <stdio.h>
#include <errno.h>
#include <string.h>

static pid_t child;
static pthread_barrier_t gate;
static void *consume(void *p) {
    int st = 0;
    pthread_barrier_wait(&gate);
    errno = 0;
    pid_t r = waitpid(child, &st, 0);
    int err = errno;
    printf("waiter %ld ret=%d errno=%d code=%d\n",
           (long)p, r, err,
           r > 0 && WIFEXITED(st) ? WEXITSTATUS(st) : -1);
    return NULL;
}
int main(void) {
    child = fork();
    if (child < 0) { perror("fork"); return 1; }
    if (!child) _exit(37);
    siginfo_t si = {0};
    if (waitid(P_PID, child, &si, WEXITED | WNOWAIT)) {
        perror("waitid"); return 1;
    }
    printf("peek pid=%d status=%d\n", si.si_pid, si.si_status);
    pthread_t a,b;
    pthread_barrier_init(&gate, NULL, 3);
    if (pthread_create(&a,NULL,consume,(void*)1L) ||
        pthread_create(&b,NULL,consume,(void*)2L)) return 2;
    pthread_barrier_wait(&gate);
    pthread_join(a,NULL); pthread_join(b,NULL);
    pthread_barrier_destroy(&gate);
}
```

```sh
cc -O2 -Wall -pthread wait-race.c -o wait-race
./wait-race
# 测试机可选：根据实际配置与权限捕捉调度事件
ls /sys/kernel/tracing/events/sched/ | grep process
```

预计只观察阶段会报告退出码三十七；两个消费线程不保证谁先取得所有权，但预期恰有一个成功返回目标 PID 和状态，另一个得知没有匹配孩子而返回 ECHILD。若系统结果不同，先检查是否设置了自动回收的 SIGCHLD 处置、编译执行方式和实际版本，再比对源码。扩展实验可分别测试 WNOHANG、SA_NOCLDWAIT、线程组长先退出以及 WNOWAIT 与竞争等待的交错，但不要将这些预期写成已实测结论。

## 11. 自查与复习

1. 为什么 PF_EXITING、signal->live 为零、EXIT_ZOMBIE 和 EXIT_DEAD 不能视为同一个状态？
2. 两个线程均持有 tasklist_lock 读锁时，为什么仍必须使用 cmpxchg 争抢回收权？若把比较交换替换成普通赋值，会破坏哪些统计与真实生命周期约束？
3. exit_mm 在清空 mm 及 membarrier 状态之前加入屏障是为了解决什么跨 CPU 观察问题？
4. 为什么显式忽略 SIGCHLD 后仍然需要唤醒等待队列？没有匹配孩子与存在孩子但暂无事件分别应返回什么？
5. 当组长提前退出而其他线程继续运行时，由哪个路径最终补发父进程通知？
6. WNOWAIT 为什么不是独占保证？ptrace 如何使回收分为两个可观察阶段？
7. 为什么车辆快速下上电分析不应把用户态退出通知、设备空闲和内核对象释放画成一个瞬时事件？

建议在源码阅读时为每个函数标出进入时所持的锁、可能放锁的位置、退出后仍有效的引用与失败返回语义。正确地画出这些边界，比记住函数名字更接近独立定位退出故障的能力。

关联：[009-A 架构与数据结构](Day-009-A-exit-wait.md)；下一课 009-C 将围绕僵尸、线程组和等待竞态构建更完整的工程实验。