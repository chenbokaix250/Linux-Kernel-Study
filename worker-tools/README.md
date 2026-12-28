# Linux-Kernel-Study 独立生产 Worker

目标：把长正文生产从短时 ChatGPT 定时任务分离。Worker 在长期在线、已授权的 Mac 或 Linux 服务器运行；原每六小时任务只检查 GitHub main 的真实交付。当前云端会话不能保证进程在会话结束后常驻。仅已在隔离的本地 Git 仓库测试索引、提交、模拟拒绝推送及恢复；尚未在真实持久主机完成 Codex 生成与 GitHub 推送的端到端验收。

## 安装前提

- Python 3.10+，Git，支持 `codex exec --sandbox workspace-write --ephemeral` 的 Codex CLI。
- 在执行主机上以实际运行 Worker 的普通用户完成 Codex 登录（`codex login status`），确保其套餐/额度允许非交互执行。若改用 API，需要用户自行配置授权及费用；本项目不保存凭据。
- Git 已获得本仓库 main 写权限和可信 CA；不要设置 `http.sslVerify=false` 或 `GIT_SSL_NO_VERIFY`。
- 源码使用公开 stable 标签 v6.12.121，独立克隆不修改，将源码 checkout 验证为预期标签；记录镜像/发布包核验边界。
- 使用专用 checkout，不与日常修改共用工作目录。初次运行前检查 Git 身份及远端。

```bash
mkdir -p "$HOME/kernel-study-worker"
cd "$HOME/kernel-study-worker"
git clone https://github.com/chenbokaix250/Linux-Kernel-Study.git study
git clone --depth 1 --branch v6.12.121 https://github.com/gregkh/linux.git linux
git -C study switch main
git -C study status --short
git -C linux rev-parse v6.12.121
codex login status
python3 study/worker-tools/produce.py --repo "$PWD/study" --source "$PWD/linux" --state "$PWD/state" --max-articles 1
```

第一次真实运行的验收条件：新正文 4000–8000 汉字，源码 blob SHA 与本地固定标签一致；正文和四索引在同一 Git commit 提交 main；远端回读每文件 blob 一致；state/last-success.json 保存实际 commit SHA。仅进度报告不能通过。当前编号以真实文件和用户确认的顺序决定：005–180 按 A/B/C 主线递增（目前 009-A），001–004 独立补缺，默认主线结束后处理；历史提示不得打断主线。默认每轮一篇，通过验收后可逐步增加至 4–6 篇，实际产能需测，不保证达成历史里程碑。

## 持久化调度（Linux / Mac）

第一次真实提交通过后，使用运行用户的 cron 或平台原生定时器，每六小时执行一次。以下是 cron 示例（机器时区设为北京时间，或按本机时区换算；不修改系统时区）。替换 Python、Codex 路径；先确认机器安装 cron 并且可从非交互环境调用登录后的 Codex。

```cron
PATH=/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin
0 0,6,12,18 * * * cd "$HOME/kernel-study-worker" && mkdir -p state && python3 study/worker-tools/produce.py --repo "$PWD/study" --source "$PWD/linux" --state "$PWD/state" --max-articles 1 >> state/worker.log 2>&1
```

建议使用长期在线 Linux 主机，或 Mac 的 launchd（睡眠/关机无法保证及时执行）。不要同时部署多个 Worker；本脚本用 state/worker.lock 阻止同一主机状态目录的并发运行。

## 失败恢复

- 生成/校验中断：state/drafts/<ID>/article.md 与 manifest.json 保留。下轮修复不合格草稿，不删除或重做已合格草稿。
- 推送失败：state/pending.json 保留正式本地 commit；下次优先尝试补推与回读，绝不强推。若远端分叉或文件变化，停止并由操作员处理。
- 工作区非干净、远端配置不符、源标签不存在、索引锚点异常：停止，保留现场。不要 reset --hard；先查看 git status、git log 和 state 日志。
- 索引与正文同一原子提交，索引不写自引用 commit SHA；可用 git log -1 -- <正文路径> 和实际回读记录查询。验收任务只统计真实正文，不统计生产程序及测试代码。

自动门槛只校验字数、路径、固定标签 blob、基本格式与索引；技术准确性、图示及实验质量仍需人工/后续审查。未经运行的实验明确标注，不假报实测。公开仓库不得加入公司内部资料或凭据。

## GitHub 托管 Linux runner（独立生产可选方案）

此前会话型云计算环境的 Codex home 为只读，设置可写 SQLite/日志位置后仍无法启动子进程；会话也没有 GitHub 命令行凭据。GitHub Actions 使用独立 runner，官方 Codex Action 在仅有仓库读权限的生成任务中运行，独立发布任务使用临时 GITHUB_TOKEN 写权限，并由 Worker 重新验证固定源码、正文、四索引和远端 blob。两任务之间仅传递正文和 manifest，不传递密钥。依赖 Actions 固定到经查询的 commit SHA，生成任务使用 drop-sudo 与 workspace-write，不关闭 TLS 或安全策略。

默认不启用付费生产。修改工作流或生产脚本的 push 触发仅预检；也可在仓库 Actions 选择 Kernel study production，手动 Run workflow → preflight；该模式只核验源标签、下一编号与 Git dry-run，不调用模型、不生成正文、不提交。dry-run 不等于真正拥有最终写入权限。经用户同意按量 API 计费后，在仓库 Settings → Secrets and variables → Actions 新建仓库 Secret LINUX_STUDY_OPENAI_API_KEY（不要发到聊天或提交到仓库），以及仓库 Variable LINUX_STUDY_PRODUCTION_ENABLED=true。随后手动选择 produce，等待实际 main 新正文提交和 SHA 回读成功。定时触发才会在显式启用变量后运行，每 6 小时一次（北京时间 00/06/12/18；GitHub 排队可能延迟）。任何一次只处理一个子篇，跨次限额及实际产量需另测。

若生成阶段失败，不允许发布空稿；publish 使用 --require-draft 禁止再启动子 Codex，并以 --expected-base 防止基线变化导致误发布；非强推，远端发生并发更改时停止。未实际运行托管 workflow 前不得宣称端到端修复；API 额度与 ChatGPT 订阅额度不同。
