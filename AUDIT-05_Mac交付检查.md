# AUDIT-05　Mac 交付检查

2026-12-29，Mac 端助手检查版本 `2e96390`。本次只增加检查报告和进度记录。未提交真实模型任务，未重跑正式实验，未改变代码、历史证据或课件。P09 保持暂停。

> 后续更新（AUDIT-05-FIX）　配置与镜像预检、命令行模型覆盖、Mac 一键回放和本机 Git 同步设置已修正。下文保留检查时的现象，最新状态见[进度总表](项目计划与进度.md)。

**课堂可用范围**　历史回放和 39 页离线演示均可使用。这台 Mac 尚不具备五项目现场实跑条件。若只展示实验结果，无需 Docker 或模型密钥。

## 优先处理

|事项|证据与影响|建议|
|---|---|---|
|真实模式缺少启动前检查|本机没有有效模型配置。使用已有开发镜像编号、指定模型、单独开启九例真实模式后，读取 `/api/info` 仍返回 `mode=real` 和 `can_submit=true`。未提交任务。[提交开关](https://github.com/huashuishenqingge/autotest-agent/blob/2e96390b4dadf7d13ab5100d50475a4b9b481ab0/web/server.py#L442)只根据模式决定，[模型配置](https://github.com/huashuishenqingge/autotest-agent/blob/2e96390b4dadf7d13ab5100d50475a4b9b481ab0/web/server.py#L203)在任务开始时才校验。[镜像预检](https://github.com/huashuishenqingge/autotest-agent/blob/2e96390b4dadf7d13ab5100d50475a4b9b481ab0/web/server.py#L698)仅在项目模式下执行。|启动时先检查本地配置和镜像是否可用，缺项时禁用提交并说明原因。检查不应向模型发送请求或回显密钥。|
|命令行模型名不能补上缺失的配置项|[九例](https://github.com/huashuishenqingge/autotest-agent/blob/2e96390b4dadf7d13ab5100d50475a4b9b481ab0/web/server.py#L203)和[五项目](https://github.com/huashuishenqingge/autotest-agent/blob/2e96390b4dadf7d13ab5100d50475a4b9b481ab0/web/projects.py#L166)都先构造配置，再覆盖模型名。用占位值离线验证，只有 API 密钥字段时，[配置构造](https://github.com/huashuishenqingge/autotest-agent/blob/2e96390b4dadf7d13ab5100d50475a4b9b481ab0/models/adapter.py#L74)已经失败，即便命令中传了 `--model` 也走不到覆盖步骤。|先合并命令行和环境中的模型名，再校验。补测只提供密钥和命令行模型名的情况。|
|本机缺少复现实验的资源|启动 Docker 后确认有 `autotest-executor:local-dev`，没有 README 示例使用的 `phase6` 标签和固定 V2 镜像。当前副本缺少五个参考仓库、依赖包目录与原始 V2 执行目录。|演示使用回放。实跑前按 [README](README.md) 核对镜像、版本、依赖与授权配置。开发镜像不得替代固定实验镜像。|
|汇报人信息需统一|仓库版第 1、39 页和讲稿开场的汇报人，与桌面 35 页旧版不同。新版讲稿分 A、B 两人，未列出第二人姓名。|按实际分工核对组员、汇报人和换人位置。修改时同步主稿、讲稿、PDF、离线演示和材料包。|

## 交接与答辩

- 当前本地分支 `integration/audit-p08` 没有上游，默认抓取配置仅指向 `feature/isolated-execution`。虽然本次同步的本地提交与两条远端跟踪引用一致，进度表中的普通 `git pull --ff-only` 指引不适用于此副本。今后应明确同步来源，避免只更新旧分支。锁文件按规定保留 CRLF，标准化后的 Git 内容与 HEAD 一致。
- [进度表](项目计划与进度.md)“当前阻碍与待决策”仍写五项目是候选、适配未完成，与已完成的 P08 记录矛盾。P02 独立复核和 P06 单独确认仍在表内待补，P09 尚未启动。建议清理过期描述，保留真实未决项。
- [签署汇总](evidence/p08d5-member-confirmation.json)记载两人各复核同一批 84 条告警，误报 0 条。仓库未附签名原件及逐条签署表，无法独立验证签字。离线复核页的填写进度属于本机。汇报时限定为这批注入实验，不能外推到一般仓库。
- PPT 第 24、26、30 页的 468 项、19/30、15/30 分别对应九例修后通过测试数、正式实验中至少一次修对的任务数、网页首次独立验证通过数。11 项定向复测使用了变化后的条件，不能与 19/30 合并。第 34 页已说明覆盖率目标缺少证据。

## 本机复核记录

|检查|结果|
|---|---|
|`TMPDIR=/private/tmp python3.12 -m unittest discover -s tests -v`|510 项，506 通过，4 跳过，0 失败。|
|开发镜像禁网只读运行 `python -B -m unittest -v tests.test_worker_measurement.WorkerMeasurementTests tests.test_repository.RepositoryTests.test_case_collision_rejected_when_supported`|2 项覆盖率、1 项区分文件名大小写的测试均通过。合并去重后 509 项通过，剩余 1 项为 Windows 目录联接测试。|
|`python3.12 -m scripts.verify_web_ui`、`python3.12 -m scripts.verify_p08d6_ui`、`node scripts/verify_p08d5_ui.cjs`|Chrome 检查通过，覆盖九例、实验筛选、30 条历史记录、下载、模拟队列与取消、示例 ZIP 和 145 条离线清单。未启用五仓库 ZIP 可选项。|
|`python3.12 -m workflow.case_catalog --check`、`python3.12 -m evaluation.report_v2 --portable` 及分别运行 `python3.12 -m scripts.audit_p08c6`、`scripts.audit_p08d4`、`scripts.audit_p08d5`、`scripts.audit_p08d6`、`scripts.audit_p08d7`|七项可共享检查通过。核对了已保存记录和材料的一致性。|
|`python3.12 -m scripts.audit_p08d3`、`python3.12 -m scripts.verify_p08d6`|分别因缺少原始执行结果、`reference/p08` 而未完成。这两项需要原实验资源。|
|临时回放服务与离线课堂演示|Homebrew Python 3.12 启动后，三个页面均返回 HTTP 200，接口返回 30 条首次记录和 360 条实验记录。断网 Chrome 逐页解码 39 张放映画面，核对讲解、9 个案例、30 个项目任务和 1 个语义反例。未测试现场投影或 Mac PowerPoint 排版。|

## 建议的 Mac 回放方式

在仓库根目录运行以下命令。系统自带的 Python 3.9.6 导入服务失败。本次以 Homebrew Python 3.12.16 在临时端口验证，以下采用讲稿约定的 8770 端口。

```sh
/opt/homebrew/bin/python3.12 -m web.server --port 8770 --evidence --data artifacts/p08d6/evidence-view
```

如不启动服务，可直接打开[离线演示](交付文档/大作业完整汇报/离线演示.html)。用方向键翻页，N 显示讲解，C 打开案例。
