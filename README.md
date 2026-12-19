# SQL Optimizer Service — SQL 性能优化智能体工具后端

将 [awesome-copilot 的 sql-optimization skill](https://github.com/github/awesome-copilot/blob/main/skills/sql-optimization/SKILL.md) 落地为**可部署的全套系统**：

1. **工具后端服务**（本项目）：把 skill 中的数据库能力（慢查询采集、执行计划分析、索引设计）封装为 10 个工具，**MCP + REST 双协议**暴露，供 AI 智能体平台调用
2. **元启平台接入包**（`agent/` 目录）：智能体系统提示词 + MCP 注册模板 + OpenAPI Schema

支持数据库：**MySQL、PostgreSQL、Oracle、SQL Server、SQLite、ClickHouse、Spark SQL、Hive**（Spark 走 ThriftServer 协议）。

## 架构

```
元启平台智能体 ──MCP(/mcp) 或 REST(/api/v1)──▶ SQL Optimizer Service ──▶ 业务数据库(只读)
        │                                             │
        └── agent/system_prompt.md                    └── config/datasources.yaml
            （本仓库移植的 skill 提示词）                （命名数据源，凭据不出服务端）
```

安全设计：
- 凭据只存在于服务端配置（支持 `${ENV_VAR}` 展开），LLM 上下文只见数据源名
- `explain_query` 默认不执行业务 SQL；`EXPLAIN ANALYZE`（真实执行）需 `ALLOW_EXPLAIN_ANALYZE=true`
- analyze/explain 路径强制只读校验（仅 SELECT/WITH/UNION）
- 建议为服务配置只读账号访问各业务库

## 快速开始（本地）

```bash
cd sql-optimizer-service
pip install -r requirements.txt          # Windows/通用驱动
# pip install -r requirements-hive.txt   # 仅 Linux（Hive/Spark）

# 配置数据源（可先用自带的 demo-sqlite）
cp .env.example .env                     # 填写真实库的连接信息
# 编辑 config/datasources.yaml，删掉不用的数据源

python -m uvicorn app.main:app --port 8000
```

验证：

```bash
curl http://127.0.0.1:8000/health
# {"status":"ok","datasources":7,...}

curl -X POST http://127.0.0.1:8000/api/v1/tools/optimize_sql \
  -H "Content-Type: application/json" \
  -d '{"datasource":"demo-sqlite","sql":"SELECT * FROM orders WHERE id = 1"}'
```

- REST 文档：`http://127.0.0.1:8000/docs`
- MCP 端点：`http://127.0.0.1:8000/mcp`（streamable HTTP）

## Docker 部署（推荐，Hive/Spark 依赖需 Linux）

宿主机对外端口为 **18900**（容器内部仍是 8000；因目标服务器 172.20.81.21 上 8000 已被占用）。

```bash
cp .env.example .env   # 填写凭据
docker compose up -d --build

# 可选：顺带起测试库做联调
docker compose --profile test up -d test-mysql test-postgres
```

服务地址：`http://<HOST>:18900` · REST 文档 `http://<HOST>:18900/docs` · MCP `http://<HOST>:18900/mcp`

## 测试

```bash
pip install pytest httpx
python -m pytest tests/ -v
# 22 passed：反模式规则单测 + SQLite 真实库 REST 冒烟
```

## 元启平台接入步骤

### 1. 部署服务

把本目录部署到**能同时被元启平台访问、且能连通业务数据库**的主机，`docker compose up -d`。当前目标：`http://172.20.81.21:18900`。

### 2. 注册工具（二选一，推荐 MCP）

**方式 A：MCP 注册**（平台支持 MCP 时）
- 在元启平台"工具 / 插件"页面选择添加 MCP 服务器
- URL 填 `http://172.20.81.21:18900/mcp`，传输协议选 **streamable-http**（若平台仅支持 SSE，见下方"FAQ"）
- 测试连接，应能看到 10 个工具（`optimize_sql`、`get_slow_queries`、`explain_query`、`suggest_indexes`、`analyze_sql`、`get_index_usage`、`get_table_stats`、`get_schema`、`list_datasources`、`ping_datasource`）
- 模板见 `agent/mcp_registration.json`

**方式 B：REST / HTTP 工具导入**
- 在元启平台"自定义工具 / API 插件"导入 `agent/openapi.json`（OpenAPI 3.1 Schema，已导出全部 11 个端点）
- 按平台要求配置服务器地址后逐个启用工具

### 3. 创建智能体

- 新建智能体（如"SQL 性能优化专家"）
- 把 `agent/system_prompt.md` 全文粘贴到系统提示词
- 挂载上一步注册的工具
- 平台若有"工具调用模式"选项，选择自动/函数调用模式

### 4. 验收

在智能体调试窗口依次测试：

```
1. 列出可用的数据源                          → 应调 list_datasources
2. demo-sqlite 里最近有哪些慢 SQL？           → 应调 get_slow_queries（返回说明性 notes 属正常）
3. 帮我优化这条 SQL：<贴一条带 YEAR()/SELECT * 的慢查询> → 应调 optimize_sql 并输出结构化诊断报告
4. orders 表该怎么建索引？                    → 应结合 get_schema + suggest_indexes 回答
```

## 工具清单

| 工具 | 说明 | 数据源必需 |
|------|------|-----------|
| `optimize_sql` | ★综合诊断：反模式 + 执行计划 + 索引建议 | 可选（提供则含真实计划） |
| `verify_rewrite` | ★改写验证：只读执行改写前后两条 SELECT，机械对比结果集（行数/列/逐行内容），返回差异样本 | 是 |
| `register_datasource` | **对话中动态接入真实库**：试连验证后激活并持久化（凭据只存服务端，不回显） | — |
| `remove_datasource` | 移除运行时注册的数据源（静态配置受保护） | — |
| `get_slow_queries` | 慢查询/Top SQL（performance_schema / pg_stat_statements / V$SQLAREA / DMV / query_log） | 是 |
| `explain_query` | 执行计划（统一 JSON/文本；analyze 需服务开关） | 是 |
| `suggest_indexes` | 索引建议 DDL（对比现有索引去重） | 是 |
| `analyze_sql` | 静态反模式分析（AP001-AP011 规则） | 否 |
| `get_index_usage` | 索引使用统计与冗余索引识别 | 是 |
| `get_table_stats` | 行数/大小估算 | 是 |
| `get_schema` | 列/索引元数据 | 是 |
| `list_datasources` / `ping_datasource` | 数据源发现与连通性 | — |

## 配置说明

`config/datasources.yaml`：

```yaml
datasources:
  prod-mysql:
    db_type: mysql            # mysql|postgresql|oracle|mssql|sqlite|clickhouse|hive|spark
    host: ${MYSQL_HOST}       # ${VAR} 引用环境变量
    port: 3306
    database: appdb
    user: ${MYSQL_USER}
    password: ${MYSQL_PASSWORD}
    description: "生产 MySQL（只读账号）"
```

环境变量：`DATASOURCES_CONFIG`（配置路径）、`ALLOW_EXPLAIN_ANALYZE`（默认 false）、`QUERY_TIMEOUT_SECONDS`（默认 30）。

## 各数据库权限要求（建议只读账号）

| 数据库 | 需要的权限 |
|--------|-----------|
| MySQL | 普通读权限 + `performance_schema`（slow_log 可选） |
| PostgreSQL | 普通读权限 + `pg_stat_statements` 扩展 |
| Oracle | 普通读权限；慢查询需 `SELECT_CATALOG_ROLE`（V$ 视图） |
| SQL Server | 普通读权限；慢查询需 `VIEW SERVER STATE` |
| ClickHouse | 普通读权限 + `system.query_log` 读权限 |
| Hive/Spark | HiveServer2 只读账号 |
| SQLite | 文件读权限 |

## FAQ

**Q: 元启平台 MCP 只支持 SSE 传输？**
A: mcp SDK 兼容 SSE，把 `app/main.py` 里 `mcp.streamable_http_app()` 换成 `mcp.sse_app()` 即可（端点 `/sse`）。

**Q: 平台在内网，无法直接访问服务？**
A: 服务必须与平台网络互通；凭据不出服务端，公网部署请加网关鉴权（平台侧配置 Bearer Token 头）。

**Q: 如何加一个新数据源？**
A: 两种方式。**推荐**：直接在智能体对话里说"帮我接入这个库"，提供连接信息后智能体会调 `register_datasource`（先试连验证，注册持久化在服务器卷上，重启不丢）；也可以编辑 `config/datasources.yaml` 后重启服务。

**Q: 对话里传密码安全吗？**
A: 密码只经过一次工具调用写入服务端持久化文件，之后的分析调用只传数据源名；`list_datasources` 和注册响应都不回显密码。若平台对话记录敏感，建议用服务端配置文件方式登记。

**Q: EXPLAIN ANALYZE 打不开？**
A: 该模式会真实执行查询，默认关闭。确认风险后设 `ALLOW_EXPLAIN_ANALYZE=true` 并重启。

## 项目结构

```
app/
├── main.py            # FastAPI 入口（REST /api/v1 + MCP /mcp）
├── api.py             # REST 路由
├── mcp_tools.py       # MCP 工具定义（与 REST 共用 service 层）
├── config.py          # 数据源/服务配置（YAML + ${ENV} 展开）
├── registry.py        # 数据源注册 + SQLAlchemy 引擎池
├── models.py          # 统一响应模型
├── adapters/          # 8 个数据库适配器（慢查询/执行计划/索引统计）
├── analyzer/          # sqlglot 多方言解析 + 反模式规则 + 索引建议
└── services/optimizer.py  # optimize_sql 综合编排
agent/                 # ★ 元启平台接入包
config/datasources.yaml# 数据源配置
tests/                 # 22 个测试（规则单测 + SQLite 真实库冒烟）
```
