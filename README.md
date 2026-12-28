# Test Platform 测试平台

> 基于 Django 的一站式测试平台：覆盖接口测试、功能用例、网页自动化执行、性能采集、代码覆盖率评估与 AI 辅助生成，
> 并内置一个模拟被测业务系统 `demo_biz` 供平台自身演示与自测。

---

## 📦 功能模块

| 应用 | 挂载地址 | 说明 |
|------|----------|------|
| `plat` | `/test_plat/` | 登录 / 注册、平台主页（能力入口） |
| `api_platform` | `/api_platform/` | 接口测试平台：接口管理、用例编排、调试运行、持续集成、AI 接口用例生成、覆盖率评估 |
| `case_platform` | `/test_case/` | 用例测试平台：功能用例管理、AI 生成用例、网页自动化执行、覆盖率评估 |
| `feature_platform` | `/feature_platform/` | 业务后台（功能检测）：模拟用户数据变更 + AI 改动识别助手 |
| `performance` | `/performance/` | 性能测试：客户端采集（Android / iOS）、服务端采集、施压机监控、报告生成 |
| `demo_biz` | `/demo_biz/` | 模拟业务被测系统：登录、用户、钱包、订单、支付、提现 |

> `demo_biz` 的接口清单、测试代码与演示账号见 [demo_biz/README.md](demo_biz/README.md)。

### 🔌 接口测试平台 `api_platform`（`/api_platform/`）

- **接口管理**（`api_manage_view/`）：接口的增删改查，支持 GET / POST / PUT / DELETE 等方法，支持发布 / 未发布状态，可按条件筛选。
- **用例管理**（`case_manage_view/`）：用多个接口（`ApiUsing`）编排用例，用例绑定接口并指定入参；支持标签、模块筛选、ID 查询、导出 xlsx、批量删除、一键删除当前查询结果。
- **接口调试**（`api_main_view/`）：选择测试环境（测试 / 开发 / 线上）运行单个接口或用例。
- **持续集成**（`ci_di/`）：创建 CI 任务，按模块 / 标签 / 用例 ID（三者取并集）命中所选用例，时间点使用滚轮控件选择；
  当前仅做任务展示，不执行定时调度；不填模块和标签时命中全部用例。
- **AI 接口用例生成**（`ai_api_complete/`）：选择模型 + 输入需求文档地址（支持多条）/ 上传本地 PRD 文件 / 填写 PR 地址（支持多条），
  以 PRD 为主分析需求相关接口与影响点；生成结果中给出建议新增的接口与用例，支持单条或一键生成、弹窗修改、删除；
  AI 创建的接口与用例默认「已发布」。
- **代码覆盖率评估**（`coverage_eval/`）：静态分析（不真实执行代码），通过选择接口用例（标签 / 作者 / 模块）与填写前端 PR / 后端 PR（至少填一个）评估用例对 PR 代码的覆盖程度。

### 🧪 用例测试平台 `case_platform`（`/test_case/`）

- **用例管理**（`case_main/`）：功能测试用例的增删改查、详情弹窗、筛选（作者 / 模块 / 标签 / ID）、导出 xlsx、批量导入、一键删除；用例名称与描述可点击查看完整数据。
- **AI 生成用例**（`ai_complete/`）：输入需求文档地址（支持多条、可上传本地 PRD）/ PR 地址 / 需求描述，选择模型后生成 `TestCase` 列表并确认入库；超长字段会统一提示并标红。
- **网页自动化执行**（`run_case/`）：填写测试账号、上传或选择现有用例（取并集）后，由 AI 逐轮决策驱动 Playwright MCP 操作浏览器执行；
  每步动作后做页面真值探针校验，失败时保存截图到 `media/web_case_shots/`，结果分「通过 / 失败 / 未执行 / 无从验证」四态。
- **代码覆盖率评估**（`coverage_eval/`）：上传测试用例表格 + 填写 PR（前端 / 后端至少一个）+ 选择模型，评估用例对 PR 代码的覆盖程度。

### 🧩 业务后台 `feature_platform`（`/feature_platform/`）

- 模拟用户等级、积分、状态变更与批量操作（`api/update_user_*`、`api/batch_operation/`）。
- **AI 助手**：用户用自然语言描述要做的改动，模型识别涉及的表与 Redis 字段变更，前端展示待确认内容；确认后仅提示已修改（演示用途，不真实改数据）。

### 📊 性能测试 `performance`（`/performance/`）

- **客户端性能**（`client_performance_main`、`performance_view`）：Android / iOS 设备信息与服务端信息采集、模板选择、手机下发、结果报告生成。
- **服务端采集**（`service/main`、`service/page`、`service/init`、`service/collect`、`service/stop`）：页面优化显示；勾选即出被测统计表；`test` 模式为下拉可选；使用率保留 3 位有效数字。
- **施压机监控**（`stress/monitor`）：监控施压机状态。
- 配置读取来自 `config/perfromace.YAML`（经 `config/get_fonfig.py` 解析）。

### 👤 平台基础 `plat`（`/test_plat/`）

- 用户注册（`/register_view/`、`/register/`）与登录（`/login/`），Session 存于 Redis。
- 平台主页（`main_view/`）：展示各测试模块入口的能力中心。

### 🏢 模拟业务被测系统 `demo_biz`（`/demo_biz/`）

- 提供登录注册、用户系统、钱包充值、商品订单、支付、提现审核等模拟业务接口，统一返回 `{"code":0,"message":"ok","data":{...}}`。
- 附 87 条 Django 接口自动化测试（独立事务、自动回滚）与初始化脚本。

---

## 🤖 AI 能力架构 `ai_core`

全项目统一的模型调用层（高内聚低耦合）：各业务应用只写 prompt 与业务解析，密钥、端点、超时、报错翻译、JSON 容错、文档抓取全部集中在 `ai_core/`。

```
视图（HTTP）→ 各应用服务（prompt + 业务转换）→ ai_core.client → HTTP
```

常用入口：

```python
from ai_core import chat, AIServiceError, get_model_choices, load_json_lenient
from ai_core.docs.web import fetch_requirement_docs, fetch_pr_diffs
from ai_core.docs.local import parse_local_documents
```

- **模型注册表**（`ai_core/registry.py`）：前端只传 `model_id`，密钥与端点由后端维护；新增模型只需在 `AI_MODEL_CONFIG` 加一条配置，前端下拉框自动出现。
  - 真实模型：`qwen-plus`（默认推荐）、`qwen-max`、`qwen-turbo`。
  - 别名模型：`gpt-4o`、`gpt-4o-mini`、`claude-3-7-sonnet`、`claude-3-5-haiku`、`gemini-2.5-pro`、`deepseek-chat`，底层统一走 `ALIAS_BACKEND_MODEL = "qwen-max"`。
- **报错统一处理**（`ai_core/errors.py`）：`AIServiceError` / `describe_ai_error` / `pop_ai_error_status`，将模型服务异常翻译给前端（如额度不足提示「请续费」）。
- **JSON 容错解析**（`ai_core/jsonx.py`）：`load_json_lenient`、`extract_json_object`、`extract_complete_json_objects`，处理模型返回多包裹/不完整 JSON 的情况。
- **文档抓取**（`ai_core/docs/`）：`web.py` 抓取需求文档与 PR diff（有上限），`local.py` 解析本地上传的 PRD 文件。

---

## 🛠 技术栈

**后端**

| 组件 | 说明 |
|------|------|
| Django 4.1 | Web 框架（Python 3.10 同步模式） |
| Django REST Framework | REST API |
| django-redis | Redis 缓存与 Session（`redis://127.0.0.1:6379/1`） |
| django-cors-headers | 跨域支持 |
| PyMySQL / mysqlclient | MySQL 驱动 |
| PyYAML | YAML 配置解析 |
| requests | 模型 HTTP 调用 |

**前端（静态资源全部本地，不依赖 CDN）**

| 资源 | 位置 |
|------|------|
| TailwindCSS | `static/js/tailwindcss.js` |
| Font Awesome | `static/fontawesome/6.7.2/`（另有 6.0.0） |
| jQuery | `static/js/jquery-1.10.2.min.js`、`jquery-1.8.3.min.js` |
| Chart.js | `static/js/chart.umd.js`、`chart-2.8.0.min.js` |
| Highcharts | `static/highcharts/11.4.1/highstock.min.js` |
| SheetJS (xlsx) | `static/js/xlsx.full.min.js` |
| Bootstrap 样式 | `static/css/bootstrap.min.css` |

**数据与运行时**

- MySQL（库名 `test_platform`）、Redis
- 网页自动化：Playwright MCP（`@playwright/mcp@latest`，经 `npx` 以 stdio JSON-RPC 启动，协议 `2025-06-18`），需要本机安装 Node.js

---

## 📁 项目结构

```
test_platform/
├── manage.py
├── .env.example                 # 模型密钥配置模板（复制为 .env 后填写）
├── ai_core/                     # 统一模型调用层
│   ├── client.py                # chat() 唯一出口
│   ├── registry.py              # AI_MODEL_CONFIG / 别名模型
│   ├── config.py                # 密钥、端点、超时、上限
│   ├── errors.py / jsonx.py     # 报错翻译 / JSON 容错
│   └── docs/                    # web.py（需求/PR 抓取）、local.py（本地文档）
├── plat/                        # 用户认证与平台首页
├── api_platform/                # 接口测试平台
│   ├── models.py                # Api / Case / ApiUsing / Task / Url
│   ├── views.py / urls.py
│   ├── ai_api_service.py        # AI 接口用例生成
│   └── coverage_eval_service.py # 接口侧覆盖率静态评估
├── case_platform/               # 用例测试平台
│   ├── models.py                # TestCase
│   ├── ai_service.py            # AI 生成用例
│   ├── run_case_service.py      # 执行用例入口
│   ├── web_case_service.py      # 网页自动化 agent loop + 页面真值探针 + 失败截图
│   ├── mcp_client.py            # 自研 stdio JSON-RPC 客户端
│   └── coverage_eval_service.py # 用例侧覆盖率静态评估
├── feature_platform/            # 业务后台（AI 改动识别助手）
├── performance/                 # 性能测试
│   ├── views/                   # client_test_view.py / client_views.py / service_views.py
│   ├── get_android_info.py / get_ios_info.py / get_service_info.py
│   └── report/make_report.py
├── demo_biz/                    # 模拟业务被测系统（见 demo_biz/README.md）
├── config/                      # api_platform.YAML / perfromace.YAML / get_fonfig.py
├── static/                      # 本地静态资源
├── templates/
│   ├── api_platform/            # api_main / api_manage / case_manage / ci_di / ai_api_complete / coverage_eval / test
│   ├── case_platform/           # case_main / ai_complete / batch_import / case_coverage_eval / run_case
│   ├── feature_platform/        # feature_main.html
│   ├── performance/
│   └── plat/                    # login / register / main / alert
├── media/                       # 上传文件与执行失败截图（web_case_shots/）
└── test_platform/               # settings.py / urls.py / wsgi.py
```

---

## 🚀 快速开始

```bash
# 1. 创建并激活虚拟环境
python -m venv venv
venv\Scripts\activate

# 2. 安装依赖（项目暂无 requirements.txt，按需安装）
pip install django djangorestframework django-cors-headers django-redis pymysql mysqlclient PyYAML requests

# 3. 配置模型密钥：复制模板并填写
copy .env.example .env
#   .env 中填写：DASHSCOPE_API_KEY=你的百炼 API Key

# 4. 建表并初始化模拟业务数据
python manage.py migrate
python manage.py migrate demo_biz
#   启动服务后 POST /demo_biz/api/seed/ 初始化演示账号与数据

# 5. 启动
python manage.py runserver 8000
#   访问 http://127.0.0.1:8000/test_plat/
```

- 网页自动化执行需要本机安装 Node.js（能找到 `npx`）；如自动查找失败，可在 `.env` 中设置 `PLAYWRIGHT_MCP_NPX` 指向 `npx.cmd` 的完整路径。
- 运行 `demo_biz` 的接口自动化测试：`python manage.py test demo_biz`（87 条用例，独立事务回滚，不污染开发库）。
- 演示账号：`test001 / test123456`（普通用户）、`admin001 / admin123456`（管理员），详见 [demo_biz/README.md](demo_biz/README.md)。

---

## ℹ️ 说明

- 本项目用于测试平台能力的展示与自测演示，部分后端能力（如业务后台的数据变更、持续集成定时调度）为演示实现。
- 模型密钥仅存放于本地 `.env`，不提交到代码仓库；前端下拉框只接收模型 `id` 与展示名，不接触任何密钥。
- 界面上的 GPT / Claude / Gemini / DeepSeek 等为展示用别名，底层统一调用通义千问 `qwen-max`。
