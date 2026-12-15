# 新增功能评测与本地验收（issue #10）

本目录是 `semester-2` 分支 issue #10 的测试样例、人工答案、检查脚本和原始评测产物。全部验证在本地完成，没有部署到服务器。

被测分支 HEAD 为 `55ea07f17fc118a8200a83a0297b276a03a09788`。新增功能范围是 2026-11-24 以来该分支上的 7 个提交（`f4ff393`、`6346dab`、`0b0efec`、`e5038cf`、`b385c4a`、`c5512c5`、`637557d`）；按用户要求，`55ea07f` 的审查修复不计入新功能范围。逐提交清单和说明见 [feature_scope.json](fixtures/feature_scope.json)。

结论、逐项通过/失败情况和限制见：

- [新增功能评测与本地验收报告](../../docs/新增功能评测与本地验收报告.md)
- [新增功能评测问题清单](../../docs/新增功能评测问题清单.md)

## 目录

| 路径 | 内容 |
| --- | --- |
| `projects/order_service/` | 固定项目一：订单服务，5 个文件、12 个函数 |
| `projects/library_service/` | 固定项目二：图书借阅服务，5 个文件、13 个函数 |
| `fixtures/qa_reference.json` | 20 道问答人工答案：15 道有依据、5 道不足；其中 13 道不出现函数名 |
| `fixtures/scenario_reference.json` | 20 条场景人工答案：两个项目各 10 条，覆盖分支、提前返回和显式报错 |
| `fixtures/calls_reference.tsv` | 24 条函数调用人工参照 |
| `fixtures/project_manifest.json` | 样例文件 SHA-256、行数、函数起止行 |
| `fixtures/environment.json` | 本地模型、运行工具和版本信息 |
| `fixtures/feature_scope.json` | 评测覆盖的提交范围和排除项 |
| `scripts/` | 可重复执行的人工样例校验、问答/场景采集与评分、功能检查、故障测试、验收脚本 |
| `results/` | 原始模型输出、逐条判定、评分 JSON 和验收运行日志 |

样例的人工答案在模型运行前冻结。项目文件名、函数名与代码版本可用 `fixtures/project_manifest.json` 核对；每次运行的上传/索引版本写在对应 `results/**/run.json` 中。人工答案中存在“固定示例答案仍需人工复核”的限制，不把它当成已由业务方签认。

## 本地模型环境

本轮没有配置团队云端模型 API Key，效果评测使用本地模型。模型参数和产物不在仓库中。

- 模型：`Qwen/Qwen2.5-Coder-3B-Instruct-GGUF`，文件 `qwen2.5-coder-3b-instruct-q4_k_m.gguf`，修订 `f74adce6aa16316c625447af059dbebe4983757c`，SHA-256 `724fb256bec1ff062b2f65e4569e871ad2e95ab2a3989723d1769c54294730b7`
- 推理：llama.cpp build `b13298`，commit `4b6414fa9`，Windows CUDA 12.4 运行时
- 服务地址：`http://127.0.0.1:11434/v1`，模型别名 `qwen2.5-coder-3b-instruct`
- 生成参数：温度 0.1；具体上下文和最大输出长度见 `fixtures/environment.json` 与各脚本参数

示例启动命令（模型和运行时路径按本机调整）：

```powershell
# 先启动本地 OpenAI 兼容模型服务
$env:LLM_SERVER_DIR = 'E:\dsh-eval\llama.cpp'
$env:LLM_MODEL_PATH = 'E:\dsh-eval\llm\qwen2.5-coder-3b-instruct-q4_k_m.gguf'
& "$env:LLM_SERVER_DIR\llama-server.exe" `
  -m "$env:LLM_MODEL_PATH" `
  --alias qwen2.5-coder-3b-instruct -c 8192 -ngl 99 `
  --host 127.0.0.1 --port 11434 --api-key local-eval
```

后端使用独立评测数据库，避免污染开发库。以下 PowerShell 命令从仓库根目录执行：

```powershell
New-Item -ItemType Directory -Force -Path ..\.acceptance-work | Out-Null
cd backend
$env:DATABASE_URL = 'sqlite:///../../.acceptance-work/app.db'
$env:STORAGE_DIR = '../../.acceptance-work/storage'
$env:LLM_ENABLED = 'model'
$env:LLM_API_KEY = 'local-eval'
$env:LLM_BASE_URL = 'http://127.0.0.1:11434/v1'
$env:LLM_MODEL = 'qwen2.5-coder-3b-instruct'
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

前端按项目说明启动：

```powershell
cd frontend
Copy-Item .env.example .env
npm ci
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

注意：仓库根目录 `README.md` 还保留旧版本的迁移终点和功能范围描述；本轮验收发现其已过时，见问题清单。评测命令实际以 `alembic upgrade head` 为准。

## 可重复执行的检查与评测

脚本使用后端 Python 环境（含 `httpx`），在仓库根目录执行。多数脚本会自动创建新的评测用户和项目；不需要手工准备账号。默认后端地址为 `http://127.0.0.1:8000`，模型地址为 `http://127.0.0.1:11434/v1`，可用环境变量 `EVAL_BACKEND_URL`、`EVAL_LLM_BASE_URL`、`EVAL_LLM_API_KEY`、`EVAL_LLM_MODEL` 覆盖。

```powershell
cd examples/new-feature-evaluation

# 1) 24 条人工调用与真实 relationships 接口核对
python scripts/verify_calls.py

# 2) 采集系统问答和普通提示问答，再自动检查/人工复核
python scripts/evaluate_qa.py
python scripts/score_qa.py
python scripts/score_qa_manual.py

# 3) 采集场景（rules/assisted）和普通提示场景，然后评分
python scripts/evaluate_scenarios.py
python scripts/score_scenarios.py

# 4) 新功能检查：问答依据、场景确认保存、后台任务、旧图读取与前端契约
python scripts/check_new_features.py

# 5) 两个固定项目各执行 5 次完整 API 演示流程
python scripts/run_acceptance.py

# 6) 超时、中断、重试、模型失败（脚本自行在 8021-8025 端口启动临时后端）
python scripts/check_faults.py
```

`python` 应指已激活的后端虚拟环境，或替换为项目后端虚拟环境解释器。`check_faults.py` 需要本地模型服务在 11434 端口运行；它使用独立临时 SQLite 数据库，不修改主评测库。

### 评分口径

- 问答参考答案在 `fixtures/qa_reference.json`。`score_qa.py` 自动检查代码字面值 token 和证据行范围覆盖；`score_qa_manual.py` 以 `results/qa/manual_review.tsv` 中逐题人工判断为准。人工判断会检查自相矛盾结论、是否虚构源码依据。
- 场景参考在 `fixtures/scenario_reference.json`。`score_scenarios.py` 对系统 rules/assisted 输出要求函数、**完整分支真值序列、条件下文本、返回/异常行为**一致，并独立检查证据是否覆盖所有条件行和结果行；普通提示组还保留了两项人工统计：严格条件下结果正确数、具体输入+结果可复现参考路径数。
- 证据“覆盖”指证据返回的每个文件行范围并集覆盖参考函数完整行范围；不是仅检查答案里是否出现了文件名。

## 已知限制

- 本地 3B 模型只是团队模型不可用时的替代，问答数字不能直接外推到 deepseek-chat 或其他团队模型。完整报告单独标注了模型限制。
- 系统输出行号依赖证据快照。普通提示对照没有使用场景模块的规则校验器，因此其行号和条件完整性明显弱于系统组。
- 本轮通过 API/组件测试/接口契约检查覆盖后端和前端关键路径；未完成全部页面的浏览器点击自动化。页面级契约缺陷另见问题清单。
- 模型调用具有随机性；原始输出和逐题判断已经保留，不能用本轮未重跑的数据直接改成另一个模型的结论。
- 业务预期和人工答案仍需业务/人工复核，不能把生成场景条数当成代码覆盖率或测试通过率。
