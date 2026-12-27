# AutoTest Agent

面向 Python 的自动化测试生成与缺陷修复原型。模型根据需求提出测试和源码补丁，程序在隔离容器中实际执行，用回归测试和独立保留测试检查修复效果。项目还提供五个开源项目的对照实验、逐条模型回复和中文讲解。

[九个独立案例](specs/P08C-4-九个独立案例.md) · [项目进度](项目计划与进度.md) · [修复说明](specs/AUDIT-03-修复与网页升级.md) · [实验数据](evidence/p08b-v2-06-summary.csv) · [汇报材料包](交付文档/大作业完整汇报.zip)

|任务中心|五项目实验|
|---|---|
|[![三类九例、验证结果和修复对比](docs/screenshots/p08c5-history.png)](docs/screenshots/p08c5-history.png)|[![四种方法对比和项目结果矩阵](docs/screenshots/experiments.png)](docs/screenshots/experiments.png)|

## 打开网站

在仓库根目录运行。推荐 Python 3.12，历史回放和模拟模式只需标准库。

```powershell
python -m web.server --port 8768 --evidence --data artifacts/p08c5/evidence
```

打开 [历史回放](http://127.0.0.1:8768/) 或 [五项目实验](http://127.0.0.1:8768/experiments)。保持终端运行，结束时按 Ctrl+C。网站仅监听本机，使用 127.0.0.1 访问。

1. 在“缺陷案例”中选择“边界条件 → 成年年龄判断”。查看为什么 `age > 18` 漏掉了 18 岁，再看补丁和 130 项独立验证结果。反馈子任务可以跳回父任务。
2. 切换到“空值与类型 → 保留合法零值”。当输入为 0、默认值为 50 时，函数应保留 0。打开“生成测试”和“修复补丁”，对照中文讲解、模型理由和实际修改。
3. 切换到“异常处理 → 传播无关异常”。只有缺少键时才使用默认值，读取过程抛出的 `ValueError` 应交给调用者处理。打开“原始数据”或“导出结果”核对完整任务记录。
4. 进入五项目实验，按方法筛选，查看逐次模型回复和人工语义复核结果。该页独立于九个教学案例。

### 运行方式

|方式|用途|会请求模型吗|
|---|---|---|
|历史回放 `--evidence`|点选九个历史父任务，另有一个覆盖率反馈子任务。只读，支持下载|不会|
|模拟模式，不加模式参数|选择九例中的一例，演示提交、排队、取消和查看示例测试与补丁|不会|
|真实执行 `--enable-real`|从九例中选择一例，由模型生成测试和补丁，在本机 Docker 中执行与验证|提交后会，可能产生费用|

[网页接入与验证记录](specs/P08C-5-三类九例网页接入.md) · [移动端预览](docs/screenshots/p08c5-mobile.png) · [本轮真实任务](evidence/p08c5-web-real.json)

**演练提交**。在另一个终端启动下列服务，打开 [模拟任务中心](http://127.0.0.1:8765/)，选择案例并点击“开始模拟演示”。

```powershell
python -m web.server --port 8765 --data artifacts/p08c5/demo
```

**真实修复**。需要在本机配好模型服务和密钥，启动 Docker，确保已有项目执行镜像。下例使用中科大词元计划已授权的模型。打开 [真实任务中心](http://127.0.0.1:8766/)，核对“真实执行”标记，选择一个案例并点击“提交真实任务”。执行结束后查看模型回复、测试、源码差异和验证结果。仅打开页面不会调用模型。

```powershell
$image = docker image inspect autotest-executor:phase6 --format '{{.Id}}'
python -m web.server --port 8766 --enable-real --model deepseek-flash --image-id $image --data artifacts/p08c5/real
```

三种服务分别使用独立端口和数据目录。任务列表按模式隔离，五项目实验始终只读。网页只接受已审核的案例编号，不开放任意仓库上传、任意命令执行或批量重跑。服务结束后可保留 `server.lock`，请先确认原服务已关闭再重用同一目录。可选覆盖率反馈见 [阶段 7 交接](阶段7_验证与交接.md)。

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

## 查询九个独立案例

**P08C-6 统一真实回归已跑通。** 本轮重新提交三类各三个案例，修复前触发 20 项断言失败。模型为每个案例提出一次源码补丁，最终 468 项通过，其中含 392 项保留测试。九份提案另行禁网重放，结果一致。查看[逐例结果与网页编号](specs/P08C-6-九例统一真实回归.md)或[结构化回执](evidence/p08c6-verification.json)。运行 `python -m scripts.audit_p08c6` 可离线复算本轮汇总，既有历史回放仍使用原记录。

三类缺陷各有三个受控案例。[中文案例清单](specs/P08C-4-九个独立案例.md) 给出具体输入、修复前后的行为、验证重点和演示顺序。[JSON 目录](evidence/p08c4-case-catalog.json) 保留案例编号、原始需求、历史任务与证据位置。

在项目根目录使用项目 Python 环境。以下命令只读本地文件，不调用模型或启动 Docker。

```powershell
python -m workflow.case_catalog
python -m workflow.case_catalog --suite exception_handling
python -m workflow.case_catalog --case null_preserve_falsy
python -m workflow.case_catalog --check
```

任务集可选 `boundary`、`null_type`、`exception_handling`。单例查询会显示可复制的重放命令。给查询命令加上 `--json` 可获得结构化结果。网页三类九例与该目录一一对应。

## 空值与类型错误修复

在项目根目录使用项目 Python 环境。先预览三个受控案例，再选一个案例重放已保存的 DeepSeek 测试和补丁。预览不会启动 Docker，重放不需要模型密钥。重放校验输入清单和本机镜像 ID，镜像不同会提前停止。

```powershell
python -m workflow.orchestrator --suite null_type
$image = docker image inspect autotest-executor:phase6 --format '{{.Id}}'
python -m workflow.orchestrator --suite null_type --case null_preserve_falsy --replay evidence/p08c2-null-type.json --image-id $image --artifacts artifacts/p08c2/demo
```

这个例子演示设定值为 `0` 时如何保留零值。省略 `--case null_preserve_falsy` 可重放全部三例。模型调用、保留测试和首次失败原因见 [P08C-2 验收与复验](specs/P08C-2-空值与类型错误修复.md)。

## 异常处理错误修复

运行以下命令可预览三个异常处理案例。它们分别演示如何返回正确的默认值、让无关异常继续向上传递，以及把解析错误转换为业务异常并保留原始原因。

```powershell
python -m workflow.orchestrator --suite exception_handling
```

例如，读取设置时只有缺少键才使用默认值。回调本身抛出其他错误时，调用者需要看到原始异常。使用 `--case exception_propagate` 可单独选择这个案例。完整命令、测试和修复证据见 [P08C-3 验收与复验](specs/P08C-3-异常处理错误修复.md)。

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
