# AutoTest Agent

面向 Python 的自动化测试生成与缺陷修复原型。模型根据需求提出测试和源码补丁，程序在隔离容器中实际执行，用回归测试和独立保留测试检查修复效果。项目还提供五个开源项目的对照实验、逐条模型回复和中文讲解。

[项目进度](项目计划与进度.md) · [本次修复说明](specs/AUDIT-03-修复与网页升级.md) · [实验数据](evidence/p08b-v2-06-summary.csv) · [汇报材料包](交付文档/大作业完整汇报.zip)

|任务中心|五项目实验|
|---|---|
|[![任务中心的覆盖率、验证结果和修复对比](docs/screenshots/tasks.png)](docs/screenshots/tasks.png)|[![四种方法对比和项目结果矩阵](docs/screenshots/experiments.png)](docs/screenshots/experiments.png)|

## 打开网站

在仓库根目录运行。推荐 Python 3.12，历史回放和模拟模式只需标准库。

```powershell
python -m web.server --port 8767 --evidence --data artifacts/classroom-demo
```

打开 [任务中心](http://127.0.0.1:8767/) 或 [五项目实验](http://127.0.0.1:8767/experiments)。保持终端运行，结束时按 Ctrl+C。网站仅监听本机，使用 127.0.0.1 访问。

1. 在任务中心选择“成年年龄判断”。对照原来的 `age > 18` 和修复后的 `age >= 18`，再查看独立验证的 130 项结果。
2. 进入“反馈子任务”查看继承测试后新增的测试。可以返回父任务，对照两次覆盖率。
3. 打开五项目实验。切换有效检出、技术验证和语义确认。点击项目与方法交叉处的数字，查看这一组的全部 18 条记录。
4. 选择“查看真实回复与操作示例”，展开中文讲解和已解析的模型 JSON。再看未通过复核的补丁，了解为什么仅通过测试还不够。

### 运行方式

|方式|用途|会请求模型吗|
|---|---|---|
|历史回放 `--evidence`|读取已保存的三项案例和一个反馈子任务，支持下载|不会|
|模拟模式，不加模式参数|创建、排队和取消三个固定案例，测试及补丁按案例展示|不会|
|真实执行 `--enable-real`|在本机请求模型并运行 Docker 测试，须配置模型、密钥与本地镜像 ID|会，可能产生费用|

实验页面在三种模式下都只读。任务中心只接受三个审核过的 Python 边界案例。没有开放任意仓库上传、任意命令执行或网页批量重跑实验。

模拟模式可使用另一个端口与目录。

```powershell
python -m web.server --port 8765 --data artifacts/demo
```

打开 [模拟任务中心](http://127.0.0.1:8765/)，点击“新建任务”。同一时间一个端口或一个数据目录只允许一个服务。服务停止后 `server.lock` 可以保留，操作系统会释放锁。旧版锁指向的进程仍存活或无法核实时，服务会拒绝启动。请保留锁文件，先检查旧服务是否退出。真实执行的配置、反馈和限制见 [阶段 7 交接](阶段7_验证与交接.md) 和 [历史命令](历史阶段说明.md)。

## 五项目实验的结论与范围

Click、Jinja、ItsDangerous、MarkupSafe、dateutil 五个项目共 30 个指定函数，每项目 6 个。使用受控注入缺陷，每种方法对每项任务重复三次，共 360 条记录。每组分母固定为 90，保留所有失败。

|方法|有效检出|技术验证|语义确认|确认率|
|---|---:|---:|---:|---:|
|B0 原测试|0|0|0|0%|
|B1 单轮生成|41|35|35|38.89%|
|B2 两轮生成，有覆盖率反馈|21|16|15|16.67%|
|A0 两轮生成，无覆盖率反馈|22|15|15|16.67%|

66 条记录通过技术验证，其中 65 条通过补丁语义复核。重复试验包含同一缺陷的多次尝试。本批真实历史缺陷数为 0，目标函数已经给定。旧版的异常分类、反馈截断和严格复现门槛会限制方法对比。两组各 15 条无法证明覆盖率反馈的因果效果。

- 统计口径见 [V2 分析](阶段8_V2统计与语义复核.md) 和 [方法勘误](阶段8_V2方法名称勘误.md)。原分析的 B2 与 A0 文字写反，以上表格采用勘误后的定义。
- 开发版调整了异常判断、反馈选取和诊断信息，保留所有原始记录。历史 V2 的旧实现与固定清单可在 [41dd622](https://github.com/huashuishenqingge/autotest-agent/tree/41dd622) 核对。不能把修订后的开发代码当作当时的冻结实现。
- Git 共享数据足以展示网页、下载和复算派生指标。原始容器执行目录、本地配置及未保存的原始提示词不在交付包中。

## 验证与协作

```powershell
python -m unittest discover -s tests -v
python -m evaluation.report_v2 --portable
```

若已安装 Chrome、Node.js 和可解析的 `playwright-core`，可运行 `python -m scripts.verify_web_ui`。浏览器测试使用自动创建的临时历史与模拟服务。需要指定浏览器时设置 `CHROME_PATH`。

具备 Docker 时可重放历史提案，无需模型密钥。

```powershell
docker build -t autotest-executor:phase6 execution
$image = docker image inspect autotest-executor:phase6 --format '{{.Id}}'
python -m workflow.orchestrator --replay evidence/p06-real-workflow.json --feedback --image-id $image --artifacts artifacts/local-replay
```

任务分工、交叉验收和后续确认以 [进度总表](项目计划与进度.md) 为准。请同时参考 [协作约定](AGENTS.md)、[规格索引](specs/README.md) 和 [历史阶段记录](历史阶段说明.md)。

## 课程汇报

[31 页可编辑 PPT](交付文档/大作业完整汇报/大作业完整汇报_模板1讲解增强版.pptx) · [逐页讲稿](交付文档/大作业完整汇报/逐页讲稿与演示指南.docx) · [PDF 预览](交付文档/大作业完整汇报/汇报演示预览.pdf) · [需求与设计说明书](交付文档/大作业完整汇报/需求分析与软件设计说明书.docx)

下载并解压 [完整材料包](交付文档/大作业完整汇报.zip)，可在无网络时打开其中的“离线演示.html”。网页交互需要另行启动本地服务。
