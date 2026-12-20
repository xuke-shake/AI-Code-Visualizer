# AI Code Visualizer

上传 Python 项目，查看文件树、函数索引和调用图，点击节点回到源码。可以提问、编辑 Mermaid、切换图表版本、确认测试场景并导出结果。以下步骤适用于 Windows 本地演示。

## 目录和环境

- backend 包含 FastAPI 服务、app 下的解析与分析模块、migrations 数据库迁移、tests 和依赖清单。
- frontend 包含 Vue 3、TypeScript、Vite、静态资源及锁文件。浏览器直接访问前端。
- examples 包含可上传样例、调用关系和问答测试数据。scenario-evaluation 下的业务示例供服务使用，results 中的 JSON 和 docs 中的三份 JSON 是自动化测试输入。请保持各目录的相对位置。

在 Windows 安装带 py 启动器的 Python 3.11（验证版本 3.11.9）和 Node.js 24（验证版本 24.13.0，含 npm），重新打开 PowerShell。首次安装要能访问 Python 和 npm 软件源或使用完整缓存。ZIP 演示不需要 Git、Docker、Redis 或外部模型。使用本地可写短路径，先完整解压。下文每个窗口都从含本文件的项目根目录开始。

## 1. 安装依赖

~~~powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
Push-Location frontend
npm.cmd ci
Pop-Location
~~~

请确认每条命令成功后再继续。无需激活虚拟环境。以下环境变量只在当前窗口有效，重新打开窗口后重新设置。

## 2. 初始化数据库并启动后端

~~~powershell
$env:PYTHONUTF8="1"
$env:LLM_ENABLED="off"
$env:LLM_API_KEY=""
$env:LLM_BASE_URL="http://127.0.0.1:1/v1"
$env:DATABASE_URL="sqlite:///./dev.db"
$env:STORAGE_DIR="./storage"
$env:SECRET_KEY=[guid]::NewGuid().ToString("N")
$env:CORS_ORIGINS="http://127.0.0.1:5173"
Set-Location backend
..\.venv\Scripts\python.exe -m alembic upgrade head
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
~~~

保留此窗口。打开 http://127.0.0.1:8000/health 检查服务，接口文档在 http://127.0.0.1:8000/docs 。SQLite 和上传存储分别在 backend/dev.db 和 backend/storage。随机签名密钥会在重新执行以上命令时变化，届时重新登录。

## 3. 启动前端

第二个 PowerShell 窗口执行以下命令。

~~~powershell
$env:VITE_ENABLE_MOCK="false"
$env:VITE_API_BASE_URL="http://127.0.0.1:8000"
$env:VITE_DEV_BACKEND_URL=$env:VITE_API_BASE_URL
Set-Location frontend
npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort
~~~

访问 http://127.0.0.1:5173 ，注册本地测试账号并登录。结束演示时分别在两个窗口按 Ctrl+C。

## 4. 跑通一个示例

直接上传 examples/semester-acceptance/qa_source.zip，或在第三个窗口从项目根目录生成订单和借阅两个 ZIP。重复执行请先更换输出文件名。

~~~powershell
$projects="examples/new-feature-evaluation/projects"
Compress-Archive -Path "$projects/order_service/*.py" -DestinationPath order.zip
Compress-Archive -Path "$projects/library_service/*.py" -DestinationPath library.zip
~~~

1. 用 ZIP 新建项目并解析，在任务中心等待成功，查看文件树及函数列表。
2. 进入工作台，选中项目文件，输入“按源码生成函数调用结构图”。点击函数节点核对代码和行号，下载 Markdown 查看逐次调用。再次生成或编辑保存后，在历史记录中切换版本。
3. 在订单项目选择 payment_status，尝试询问“所选函数定义在哪里？”。打开测试场景，使用规则生成，核对预期，确认并导出。
4. 本地模式支持解析、结构图、源码检索、规则场景和历史查看。开放式业务问答可能提示模型未启用，无法保证生成业务解释。仅在有授权时才按 backend/.env.example 设置 LLM_ENABLED=model、LLM_API_FORMAT、LLM_BASE_URL、LLM_MODEL 和 LLM_API_KEY，并重启后端。外部服务可能收费并接收源码片段。不要共享真实配置、密钥、数据库或上传目录。

## 5. 自动化测试

在项目根目录的新窗口执行。后端用临时数据库，Windows 无符号链接权限时对应测试会跳过。完整套件需要较长时间。

~~~powershell
$env:PYTHONUTF8="1"
$env:LLM_ENABLED="off"
$env:LLM_API_KEY=""
Push-Location backend
..\.venv\Scripts\python.exe -m pytest tests -q -rs
Pop-Location
Push-Location frontend
npm.cmd run check
npm.cmd run test -- --maxWorkers=2 --minWorkers=1
npm.cmd run lint
npm.cmd run build
Pop-Location
~~~

## 常见问题

- 无法连接时先看后端健康检查。若端口占用，更换启动端口并同步调整前端两个地址、后端 CORS_ORIGINS 和浏览器访问地址，重启两个服务。
- 缺表时确认在 backend 目录使用相同的 DATABASE_URL 运行迁移。不要用其他项目的旧库。
- 找不到模块时检查 Python 是否来自本项目 .venv，前端在 frontend 内执行 npm.cmd ci。缺少样例或测试数据时请完整解压，保留 docs 和 examples。
