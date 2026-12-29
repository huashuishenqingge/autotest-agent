# AutoTest Agent

面向 Python 的自动化测试生成与缺陷修复原型。模型根据需求提出测试和源码补丁，程序在隔离容器中实际执行，用回归测试和独立保留测试检查修复效果。项目还提供五个开源项目的对照实验、逐条模型回复和中文讲解。

[九个独立案例](specs/P08C-4-九个独立案例.md) · [项目进度](项目计划与进度.md) · [修复说明](specs/AUDIT-03-修复与网页升级.md) · [实验数据](evidence/p08b-v2-06-summary.csv) · [汇报材料包](交付文档/大作业完整汇报.zip)

|任务中心|项目测试|五项目实验|
|---|---|---|
|[![三类九例、验证结果和修复对比](docs/screenshots/p08c5-history.png)](docs/screenshots/p08c5-history.png)|[![选择项目、模块和函数并查看首次验收](docs/screenshots/p08d6-projects.png)](docs/screenshots/p08d6-projects.png)|[![四种方法对比和项目结果矩阵](docs/screenshots/experiments.png)](docs/screenshots/experiments.png)|

**本轮网页验收**覆盖五个项目的 30 个注入任务。首次 15 项通过独立验证，12 项被检查拦截，3 项中断。中断后单独补测 3 项，通过 1 项。首次结果与原 V2 实验分别保留。查看[逐项结果和停止原因](specs/P08D-6-网页项目测试.md#全部任务明细)、[原始下载及核对记录](evidence/p08d6-web-runs.json)或[ZIP 检索示例](docs/screenshots/p08d6-zip.png)。

## 打开网站

**Mac 一键回放**　在 Finder 中双击仓库根目录的 [启动 AutoTest Agent.command](启动%20AutoTest%20Agent.command)。保留终端窗口，浏览器会打开任务中心。可从顶部切换到项目测试、五项目实验。回放不需要 Docker 或密钥，不会提交新任务。按 Control+C 结束，临时数据库随服务关闭而删除。

默认端口为 8770。端口被占用时，启动器会选择空闲端口并打开新地址。浏览器未自动打开时可复制终端显示的网址。若找不到 Python 3.11 及以上版本，会打开随附的[离线演示](交付文档/大作业完整汇报/离线演示.html)。手动启动等效回放可在项目根目录运行以下命令。

```sh
python3.12 -m web.server --evidence --open-browser --port 8770
```

### 固定目录回放

在仓库根目录运行。推荐 Python 3.12，历史回放和模拟模式只需标准库。

```powershell
python -m web.server --port 8770 --evidence --data artifacts/p08d6/evidence-view
```

打开 [任务中心](http://127.0.0.1:8770/)、[项目测试](http://127.0.0.1:8770/projects) 或 [五项目实验](http://127.0.0.1:8770/experiments)。保持终端运行，结束时按 Ctrl+C。网站仅监听本机，使用 127.0.0.1 访问。

搭档拿到完整的 Git 工作副本后，也可以用以上命令回放，没有 Docker 或模型密钥也能查看。运行 `python -m scripts.audit_p08d6` 可以离线核对 30 条首次记录、3 条补测和两个日期函数的补充对照。

1. 在“缺陷案例”中选择“边界条件 → 成年年龄判断”。查看为什么 `age > 18` 漏掉了 18 岁，再看补丁。网页历史任务 `4b045bb0` 通过 130 项（8 项可见、122 项保留）。[统一回归](specs/P08C-6-九例统一真实回归.md)任务 `7a471036` 少生成一条测试，通过 129 项（7 项可见、122 项保留）。反馈子任务可以跳回父任务。
2. 切换到“空值与类型 → 保留合法零值”。当输入为 0、默认值为 50 时，函数应保留 0。打开“生成测试”和“修复补丁”，对照中文讲解、模型理由和实际修改。
3. 切换到“异常处理 → 传播无关异常”。只有缺少键时才使用默认值，读取过程抛出的 `ValueError` 应交给调用者处理。打开“原始数据”或“导出结果”核对完整任务记录。
4. 打开[项目测试](http://127.0.0.1:8770/projects)，选 Click、`_textwrap.py` 和 `TextWrapper._handle_long_word`。先看宽度为 1 的输入，再点“查看本次记录”。对照修复前的两条失败和补丁去掉的 `+ 1`。这批验收记录按原样回放，不请求模型。
5. 在“本地 ZIP”下载示例，选择刚下载的 ZIP，搜索 `delivery_fee`，查看运费函数和对应测试的行号。也可以用自己的 Python 项目试用。
6. 进入五项目实验，按方法筛选，查看逐次模型回复和人工语义复核结果。记录详情中的“在项目测试中打开此函数”会定位到对应目标。

### 运行方式

|方式|用途|会请求模型吗|
|---|---|---|
|历史回放 `--evidence`|查看九例、一个覆盖率反馈子任务和五项目 30 条首次验收记录及单独补测。只读，支持下载|不会|
|模拟模式，不加模式参数|选择九例中的一例，演示提交、排队、取消和查看示例测试与补丁|不会|
|真实执行 `--enable-real`|从九例中选择一例，由模型生成测试和补丁，在本机 Docker 中执行与验证|提交后会，可能产生费用|
|项目实跑 `--enable-real --enable-projects`|保留九例，再从五个固定版本的 30 个注入任务中选择一项|提交后会，每个项目任务最多一轮生成和一次修复|

[网页接入与验证记录](specs/P08C-5-三类九例网页接入.md) · [移动端预览](docs/screenshots/p08c5-mobile.png) · [本轮真实任务](evidence/p08c5-web-real.json)

**演练提交**。在另一个终端启动下列服务，打开 [模拟任务中心](http://127.0.0.1:8765/)，选择案例并点击“开始模拟演示”。

```powershell
python -m web.server --port 8765 --data artifacts/p08c5/demo
```

**真实修复前的检查**　先启动 Docker 并准备执行镜像。参考 `.env.example` 在本机配置 `USTC_LLM_API_KEY`，模型名优先取 `--model`，其次取环境变量和 `.env` 的 `USTC_LLM_MODEL`。服务会先检查本地配置和镜像，缺失或无效时提示原因并退出，保留原任务状态。预检不联系模型服务，实际授权在提交任务后核对。密钥只保存在本机。

下例使用中科大词元计划已授权的模型。打开 [真实任务中心](http://127.0.0.1:8766/)，核对“真实执行”标记，选择一个案例并点击“提交真实任务”。执行结束后查看模型回复、测试、源码差异和验证结果。仅打开页面不会调用模型。

```powershell
$image = docker image inspect autotest-executor:phase6 --format '{{.Id}}'
python -m web.server --port 8766 --enable-real --model deepseek-flash --image-id $image --data artifacts/p08c5/real
```

### 在网页上运行一个开源项目任务

仅查看验收结果或预览 ZIP 时，上面的历史服务就够用。实跑还需五个仓库位于 `reference/p08`，已审核资源位于 `artifacts/p08a/image/wheels`，Docker 中有 P06 和五项目的两个固定镜像。仓库地址及提交号见[版本清单](experiments/projects.json)，本机资源未放入 Git。用以下命令检查本机输入并开启同时支持九例和项目测试的服务。

```powershell
python -m scripts.verify_p08d6
docker image inspect sha256:1756fbdd32c39afbdc437e6595f5b69e71128c75de260e02aaae73f709506dcf --format '{{.Id}}'
$image = docker image inspect autotest-executor:phase6 --format '{{.Id}}'
python -m web.server --port 8771 --enable-real --enable-projects --model deepseek-flash --image-id $image --data artifacts/p08d6/interactive
```

打开[项目测试](http://127.0.0.1:8771/projects)。选项目，或用“使用 Git 地址”匹配清单中的地址，如 `https://github.com/pallets/click.git`。服务在启动时核对本机提交、标签、工作区和测试清单，不会拉取分支。选择模块和目标函数，核对中文示例，按“运行此任务”并确认。程序只修改临时副本。

在“单次运行记录”查看进度或取消。关闭详情不影响任务，取消会等当前步骤结束。结果可下载为 JSON，有源码差异时可单独下载 `.patch`。补丁对应注入版，应用前须复核。通过独立测试仍需人工核对语义。

首次打开实跑页时记录为空。这里的任务保存在本机 `artifacts/p08d6/interactive`，重启时保持相同的 `--data` 即可继续查看。首次验收的 30 项和单独补测在[只读回放](http://127.0.0.1:8770/projects)中查看。它们与原来的 360 条实验分开统计。

**ZIP 只预览结构。** 归档在本机内存中解析，不执行、不落盘、不发给模型。最多 4 MiB、512 项、展开总计 12 MiB，单项 1 MiB，每个 UTF-8 Python 文件最多 256 KiB，函数与方法合计最多 2,000 个。超限、语法或编码问题会提示。更多约束见[项目测试规格](specs/P08D-6-网页项目测试.md)。

同时运行多个服务请使用不同端口和数据目录。服务结束后可保留 `server.lock`，请先确认原服务已关闭再重用同一目录。九例的可选覆盖率反馈见[阶段 7 交接](阶段7_验证与交接.md)。五项目只读对照实验仍在 `/experiments`，不会从网页批量重跑。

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

## 查看模型能读到哪些仓库资料

在仓库根目录运行下面两条命令。它们只做本地预览，不请求模型，也不执行待测代码。第一条把本仓库作为分析对象，第二条用内置年龄案例演示如何指定可见测试。

```powershell
python -m examples.inspect_repository . --target evaluation/coverage.py --requirement "Summarize coverage for exactly the approved source files."
python -m examples.generate_tests --demo --reference-test test_app.py
```

分析自己的项目时，把路径换成实际项目目录，独立需求写进 UTF-8 文本文件。以下路径仅作示例。

```powershell
python -m examples.generate_tests .\my-project --target reading.py --requirements-file .\requirements-for-reading.txt --reference-test test_reading.py
```

在 `context_preview` 中看 `selected` 和 `omitted`，可查源码与测试的取舍。在 `project_info` 中看 README、配置字段和省略原因。比如 `prompt_budget` 表示加上该文件会超过消息长度上限。生成命令默认不发送已有测试正文，需要时逐个指定 `--reference-test`。静态检查命令则会列出自动匹配的相关测试。两种预览都只显示摘要和范围。真实调用前仍需检查原文有无敏感内容。

网页九例继续使用已审核材料。已准备五个指定版本的本地仓库及实验资源时，可运行 `python -m scripts.preview_p08d2` 核对 30 个任务的预览。详见[仓库上下文与验证记录](specs/P08D-2-仓库上下文.md)。

## 怎么判断一个错误真的复现了

例如两次都在同一行发现“空列表被替换成默认对象”。Python 在两次运行中给对象分配的地址可能不同。系统会检查测试名、输入文件、断言、输出和重复引用关系，只有识别出这种显示差异时才允许地址变化。对测试直接生成的随机 UUID 也只处理特定的身份和类型断言。订单号、普通十六进制数、字符串内部空格或异常类型发生变化，都会停止修复。

新任务的 `repair.reproduction_checks` 记录每次比较。看 `stage` 可区分修复前完整测试、首次复跑与回滚后复跑。看 `reason` 可知道内容完全一致、只有允许的动态值变化，还是失败发生了变化。每次提案仍须通过可见测试与独立验证。

```powershell
python -m unittest tests.test_failure_reproduction tests.test_p08d3 -v
```

这条命令不需要 Docker、模型密钥或本机原始日志。详见[复现判定规则与实测](specs/P08D-3-失败复现判定.md)及[验证记录](evidence/p08d3-reproduction.json)。五项目正式结果沿用原统计。

## 原实验中没修对的 11 项后来怎么样了

[逐项复测报告](specs/P08D-4-十一项定向复测.md)列出原失败原因、补丁行为和每次中止的处理。11 个注入缺陷中，7 个在定向主测通过，其余 4 个经过 5 次补测通过。公开用法提示经过人工整理，模型也与当时不同。五项目原实验口径不变，30 个任务中有 19 个至少一次得到语义确认。

在项目根目录运行以下命令可核对[共享记录](evidence/p08d4-recheck.json)，不需要模型密钥、Docker 或原机器的运行目录。

```powershell
python -m scripts.audit_p08d4
```

已准备固定版本的五个参考仓库、实验资源和 V2 镜像时，可运行下面的例子。程序从日期比较缺陷的原始版本开始，在禁网容器内重新运行已保存的测试和修复提案。省略 `--tasks` 和后面的编号可重放全部 11 个任务。重放不会向模型发送请求。

```powershell
python -m scripts.recheck_p08d4 --saved --tasks dateutil_relativedelta___eq
```

## 生成测试质量与告警复核

[五项目统计报告](阶段8_生成测试质量与误报复核.md) · [离线逐条复核](evidence/p08d5-review.html) · [复跑与判定规则](specs/P08D-5-测试质量与误报统计.md)

两名项目成员各自独立复核全部 84 条正式告警并分别签署结论，均判定误报 0 条。本批次人工误报率为 **0%（0/84）**，详见[双人复核汇总](evidence/p08d5-member-confirmation.json)。另列参考版拦下的 50 组测试和缺陷版执行异常的 11 组测试。离线清单可查阅触发用例、源码行号和判定依据。

以下命令使用共享的实验摘要，不发起模型请求或容器执行。

```powershell
python -m scripts.audit_p08d5
python -m scripts.review_p08d5
```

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

**同步本地副本**　先用 `git status -sb` 检查修改和上游。把在做的工作保存到自己的分支。执行 `git fetch origin` 后用 `git branch -vv` 核对跟踪关系。跟踪 `origin/main` 的分支可运行 `git pull --ff-only`。如果本地和上游都已有独立提交，先核对差异，按协作流程合并。提交到个人分支时显式指定目标，避免把其他分支当成共享主线。

任务分工、交叉验收和后续确认以 [进度总表](项目计划与进度.md) 为准。请同时参考 [协作约定](AGENTS.md)、[规格索引](specs/README.md) 和 [历史阶段记录](历史阶段说明.md)。

## 课程汇报

[完整材料包](交付文档/大作业完整汇报.zip) · [39 页可编辑 PPT](交付文档/大作业完整汇报/大作业完整汇报_模板1讲解增强版.pptx) · [逐页讲稿与演示指南](交付文档/大作业完整汇报/逐页讲稿与演示指南.docx) · [PDF 预览](交付文档/大作业完整汇报/汇报演示预览.pdf) · [需求与设计说明书](交付文档/大作业完整汇报/需求分析与软件设计说明书.docx)

**双人排练。** 建议 A 讲第 1 至 20 页的需求与设计，B 讲第 21 至 35 页的实验和演示。第 36 至 38 页供答疑，第 39 页致谢。讲稿第 8 页给出约两分半钟的现场操作，第 9 页介绍启动方式。说明书第 24 章对应老师提出的需求和设计各 10 项。

**离线放映。** 下载并解压完整材料包，用浏览器打开[离线演示.html](交付文档/大作业完整汇报/离线演示.html)。用方向键翻页，按 `N` 看讲解，按 `C` 查案例，按 `F` 切换全屏。可查看三类九例、五项目 30 条首次记录、3 条补测和 1 个语义反例。回放已有结果无需密钥。要操作完整网页，请按[打开网站](#打开网站)启动 8770 端口的本地服务。

**核对数据。** 第 24 页的 468 项来自九例修复后的验证，第 32 页的 510 项来自 P08D-6 的跨平台工程测试。第 26 页的 19/30 表示正式实验中至少有一次修复获得语义确认的任务数，第 30 页的 15/30 表示网页首次运行通过独立验证的任务数。复测结果另列。

在完整仓库根目录运行 `python -m scripts.audit_p08d7`，可离线核对主稿、讲稿、说明书、案例数据和压缩包。详见[阶段汇报材料核对记录](specs/P08D-7-阶段汇报材料同步.md)。
