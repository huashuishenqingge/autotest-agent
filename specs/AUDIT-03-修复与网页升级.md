# AUDIT-03 复核问题修复与网页升级

2026-12-27。用户要求修复 [检查报告](../AUDIT-03_项目检查报告.md) 所列问题、升级界面，确认将代码和新版材料同步至 main 及 feature/experiments-p08。P09 暂不启动。这里记录现有需求的修复范围与验收依据，用户对各阶段的最终验收仍以进度表为准。

## 变更和验证

|需求|实施结果|复查入口|
|---|---|---|
|REQ-06/13|用 JUnit 的异常类型和摘要首部分类。错误堆栈中出现 assert 不再决定分类。重复运行转为通过时记不可复现，不调用修复器。|[核心回归](../tests/test_audit03_core.py)、[分类器](../execution/results.py)、[会话](../repair/session.py)|
|REQ-02/03/08/11|覆盖率提示优先目标函数的缺行与缺分支，再填入同文件和其他文件。生成错误使用固定原因，避免回显模型原文。|[上下文](../experiments/context.py)、[提案解析](../agents/generator.py)、[回归](../tests/test_audit03_core.py)|
|REQ-09，P07-AC01–05|页面切换先解除旧任务的操作，详情返回后绑定实际显示的 ID。取消同完成并发时按事务判断，旧回复不覆盖新任务。模拟演示匹配三个案例。端口和目录独占。|[服务测试](../tests/test_web_audit.py)、[浏览器回归](../scripts/verify_web_ui.cjs)|
|REQ-09，P07-AC06/07|在同一事务导入历史父子任务，核对父任务 ID，界面可双向跳转。覆盖率标明分母，独立测试与可见覆盖率区分。|[网站实现](../web/server.py)、[任务中心](../web/static/app.js)|
|P07B，REQ-12/13|对照图和项目表能切换统计指标、按组筛选。独立展示技术和语义结果。历史错误的解释与已保存的模型回复分开。|[历史生成失败测试](../tests/test_web_archived_generation.py)、[实验展示](../web/static/experiments.js)|
|REQ-14|修订项目首页、汇报材料和 Git 同步方式。主稿、讲稿、PDF 与离线演示对应同一套 31 页。|[汇报材料校验](../交付文档/大作业完整汇报/交付校验与限制.json)|

## 版本和实验边界

共享 `workflow/state.py` 协议仍为 1.0。SQLite 存储格式和已有 HTTP 请求结构不变，历史父记录补充与真实执行一致的 `result.feedback_child`。模拟任务不调用模型，历史任务禁止写操作。运行服务使用系统文件锁，旧 PID 锁只有在确认进程退出后才迁移。

本次修正涉及 V2 清单内的 `agents/generator.py`、`execution/results.py`、`experiments/context.py` 和 `repair/session.py`。新上下文标记为 `p08-context-v2`。历史 V2 的协议仍为 `p08-context-v1`，不能用新实现和旧回执启动一批新实验。复查时可在独立工作目录查看提交 `41dd622` 的历史代码。当前仓库运行 `python -m evaluation.report_v2 --portable` 可复核共享统计。没有重算历史成绩或改变分母。

对已保存 V2 资料的离线核对发现，Click 索引 166 与 167 的首轮异常按新规则均不属于断言失败。44 条进入第二轮的 B2 记录用新规则重建提示时，44 条均含目标文件，函数内已知的 1 个缺行及 2 个缺分支均保留。这些是离线复查，不代表用新提示重新请求模型后会获得相同或更好的修复率。历史 113 条通用生成错误中，57 条可以核对出缺字段、3 条可核对出文件重名、53 条缺失可供判断的解析对象。网页不推测缺失的原始原因。

## 复查命令

在项目根目录执行 `python -m unittest discover -s tests -v` 和 `python -m evaluation.report_v2 --portable`。可选浏览器验证使用 `python -m scripts.verify_web_ui`，依赖与 Docker 重放步骤见 [README](../README.md)。本机检查日志和工作备份保存在忽略目录中。
