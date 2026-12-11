# BlinkLab

AI 驱动的硬件可视化实训平台：用自然语言描述需求，Agent 在画布上放置元件、连线、校验并生成代码。

- LangGraph 六节点工作流：`analyze → plan → act → observe → collect_validation → respond`
- 8 个画布工具：增删元件、连线、接线校验、代码生成等
- 实时过程展示：分析、计划、工具调用与结果逐步推送到对话框
- SaaS BYOK：用户登录后填写自己的模型 Key，后端加密存储、按请求解密
- 单机部署：FastAPI + SQLite + 原生 JS 前端，Docker Compose 一键启动

## 技术栈

- 后端：Python 3.12、FastAPI、LangGraph、LangChain、SQLite、WebSocket
- 前端：原生 JavaScript / SVG 画布（无需 Node 构建）
- 部署：Docker、Nginx、HTTPS/WSS
- 安全：scrypt 密码哈希、AES-256-GCM + HKDF 用户 Key 加密、SSRF 校验

## 架构

```mermaid
flowchart LR
    U[浏览器 / 画布] -- WebSocket --> F[FastAPI]
    F --> G[LangGraph Agent]
    G --> T[工具桥接 WSBridge]
    T -- need_tool / tool_result --> U
    G --> L[LLM Gateway]
    L --> P[用户自己的模型服务商]
    F --> DB[(SQLite)]
```

## 快速开始（本地）

### 1. 环境要求

- Python 3.12+
- 不需要 Node.js（前端是原生 JS）

### 2. 安装依赖

```bash
git clone https://github.com/chenyujie79/BlinkLab.git
cd BlinkLab/backend

python -m venv .venv

# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

### 3. 配置环境变量

```bash
# Windows
copy .env.example .env
# macOS / Linux
cp .env.example .env
```

生成 BYOK 主密钥（32 字节随机数的 base64）：

```bash
python -c "import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode())"
```

编辑 `backend/.env`，至少填写：

```ini
BYOK_MASTER_KEY=<上一步生成的值>
INVITE_CODE=<你自己的邀请码>
```

说明：

- `BYOK_MASTER_KEY` 必须固定保存。丢失后，已保存的用户 Key 无法解密。
- `INVITE_CODE` 留空会关闭注册。
- `LLM_API_KEY` 可以留空。纯 BYOK 模式下服务器不调用模型，只有 `/ready` 探针会用到它。
- `LLM_PROVIDER / LLM_BASE_URL / LLM_MODEL` 是服务端默认值，用户可以在页面里覆盖。

### 4. 启动

```bash
uvicorn blinklab.api.main:app --host 0.0.0.0 --port 8000
```

打开：

```
http://127.0.0.1:8000/static/integrated-source.html
```

### 5. 使用流程

1. 点右上角 **KEY**
2. 用邀请码注册，然后登录
3. 填写自己的模型配置：Provider、Base URL、模型名、API Key，保存
4. 回到画布，用自然语言描述需求并发送

未登录或未配置个人 Key 时，Agent 会拒绝调用模型，不会消耗服务器额度。

## Docker 部署

```bash
cp deploy/.env.example deploy/.env
```

编辑 `deploy/.env`，填写：

```ini
API_KEY=<全局访问令牌，浏览器 KEY 弹窗里填同一个值>
CORS_ORIGINS=https://localhost   # 或你的域名
BYOK_MASTER_KEY=<32 字节 base64>
INVITE_CODE=<邀请码>
LLM_API_KEY=                    # 纯 BYOK 可留空
```

生成自签名证书（测试用；公网请换受信任证书）：

```bash
python deploy/gen-self-signed-cert.py --domain localhost --ip 127.0.0.1
```

启动：

```bash
docker compose up -d --build
```

访问：

```
https://localhost/static/integrated-source.html
```

浏览器会提示自签名证书风险，测试环境选择继续即可。然后在 KEY 弹窗中填入 `deploy/.env` 里的 `API_KEY`，注册/登录并配置个人模型 Key。

> `deploy/.env`、`deploy/certs/`、`backend/data/` 都已在 `.gitignore` 中，不会提交。

## 配置项

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `BYOK_MASTER_KEY` | 是（使用 BYOK 时） | 32 字节随机数的 base64，用于派生用户加密密钥 |
| `INVITE_CODE` | 是（开放注册时） | 注册邀请码；留空关闭注册 |
| `API_KEY` | 生产建议 | 全局访问令牌；留空则不做外层校验 |
| `CORS_ORIGINS` | 生产建议 | 允许的前端 Origin，逗号分隔 |
| `LLM_PROVIDER` | 否 | `openai_compatible` / `openai` / `deepseek` / `qwen` / `anthropic` |
| `LLM_BASE_URL` | 否 | 默认模型服务地址 |
| `LLM_MODEL` | 否 | 默认模型名 |
| `LLM_API_KEY` | 否 | 服务器 Key；纯 BYOK 部署可留空 |
| `SESSION_TTL_HOURS` | 否 | 登录会话有效期，默认 168 小时 |
| `TOKEN_BUDGET_PER_TURN` | 否 | 单轮 token 预算，默认 8000 |
| `COST_LIMIT_PER_TASK` | 否 | 单任务成本护栏（元），默认 1.00 |
| `DB_PATH` | 否 | SQLite 路径，默认 `./data/blinklab.db` |
| `DEV_MODE` | 否 | `true` 开发模式；`false` 生产安全加固 |
| `READY_CACHE_SECONDS` | 否 | `/ready` 探针缓存秒数，默认 60 |

## API 概览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/auth/register` | 邀请码注册，返回会话 token |
| POST | `/api/auth/login` | 登录 |
| POST | `/api/auth/logout` | 退出登录 |
| GET | `/api/auth/me` | 当前用户与 Key 状态 |
| GET | `/api/user/llm-key` | 查看个人模型 Key（只返回掩码） |
| PUT | `/api/user/llm-key` | 保存/更新个人模型 Key |
| DELETE | `/api/user/llm-key` | 删除个人模型 Key |
| POST | `/api/chat` | REST 同步对话 |
| WS | `/ws/agent` | 双向 Agent 通道 |

鉴权：

- REST：`Authorization: Bearer <session_token>`
- WebSocket：`/ws/agent?token=<session_token>`
- 可选外层门：`X-API-Key` 或 WS `?api_key=`

## 安全设计

- 密码：scrypt（n=2^14, r=8, p=1）加盐哈希
- 会话：数据库只存 token 的 SHA-256，明文 token 只返回一次
- 用户模型 Key：HKDF-SHA256 按用户派生密钥 + AES-256-GCM，随机 nonce，AAD=user_id
- 明文 Key 只在请求内存中出现，不写入数据库、不进入 LangGraph State、不打印日志
- 用户 Key 只放在 `RunnableConfig`，避免被 checkpointer 持久化
- Base URL 保存时做 DNS 解析与内网/保留地址拦截，降低 SSRF 风险
- Nginx 对 `/ws/` 关闭访问日志，避免会话 token 写入日志

## 项目结构

```text
backend/
  blinklab/
    api/          FastAPI 入口、鉴权、WS
    core/         配置、LLM 网关
    graph/        LangGraph 节点与状态
    memory/       SQLite 初始化与长期记忆
    security/     用户、会话、BYOK 加密、URL 校验
    tools/        工具 schema 与 WebSocket 桥接
  requirements.txt
  tests/          单元测试
  .env.example
frontend/         前端（HTML + 原生 JS/SVG）
deploy/
  nginx/          Nginx 配置
  .env.example    部署环境变量样例
  gen-self-signed-cert.py
Dockerfile
docker-compose.yml
```

## 常见问题

**`ModuleNotFoundError: No module named 'cryptography'`**
依赖未装全，重新执行 `pip install -r requirements.txt`。

**注册返回 422**
用户名需 3-32 位字母/数字/`_`/`.`/`-`，密码至少 8 位。

**登录提示用户名或密码错误**
先确认是否已经用邀请码注册；注册成功会自动登录。

**发送消息提示 `LLM_KEY_MISSING`**
在 KEY 弹窗里配置个人模型 Key，并确认已登录。

**模型返回 400 / 模型名不支持**
填写服务商实际支持的模型名，例如 `deepseek-flash`、`deepseek-v4-pro`。

**WebSocket 4001 / 4003**
4001 是全局访问令牌错误；4003 是 Origin 不在白名单。检查 `API_KEY` 与 `CORS_ORIGINS`。

**`/ready` 返回 not_ready**
纯 BYOK 部署没有配置服务器 `LLM_API_KEY` 时属于正常现象；容器健康检查使用的是 `/health`。

## 测试

```bash
cd backend
pip install -r requirements.txt pytest
pytest -q
```

CI 会在 push / PR 时自动运行单元测试和 Docker 构建（`.github/workflows/ci.yml`）。

## 已知限制

- 单进程单 worker：WebSocket 桥接和登录限流都在进程内，不支持多副本横向扩展
- SQLite 单机存储：适合个人/小规模部署，高并发场景建议换 PostgreSQL
- 自签名证书仅用于测试；公网请使用受信任证书

## License

MIT
