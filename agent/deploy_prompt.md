# 部署提示词：SQL Optimizer Service → 172.20.81.21（Docker）

> 用法：把下方分割线内的全部内容粘贴给任意能执行命令的 AI 助手（如元启平台智能体、另一个 ZCode 会话），
> 它会照提示词完成部署与验证。也可以人工照做，步骤完全一样。

---

你是一名运维部署工程师。请把 GitHub 上的 sql-optimizer-service 用 Docker 部署到目标服务器，并完成验证。

## 目标环境

- 服务器：172.20.81.21（SSH 端口 22，用户 root，密码 456EDC@123）
- 服务器已装好：Ubuntu 24.04、Docker 29.1.3、Docker Compose 2.40.3、git 2.43
- 磁盘剩余 35G，无需额外安装基础软件

## 端口要求（重要）

该服务器上 **8000、8001-8003、8010、8501、8899 等端口已被占用**。
本项目统一使用 **18900** 端口（docker-compose.yml 已配置为 `"18900:8000"`，容器内部仍是 8000）。
部署前后都不要改动这个端口映射，也不要使用 8000。

## 仓库

- 代码仓库：https://github.com/123qq456/sql-optimizer-service （main 分支，直接 git clone 公开仓库即可）

## 部署步骤（按顺序执行）

1. SSH 连接服务器：
   ```bash
   sshpass -p '456EDC@123' ssh -o StrictHostKeyChecking=no root@172.20.81.21
   ```
   （本机无 sshpass 时可用 Python paramiko，或人工输入密码）

2. 克隆代码到 /opt：
   ```bash
   cd /opt && git clone https://github.com/123qq456/sql-optimizer-service.git
   cd sql-optimizer-service
   ```

3. 确认 18900 端口空闲：
   ```bash
   ss -tlnp | grep 18900 || echo "port 18900 free"
   ```

4. 准备环境变量文件（本次部署暂不接真实数据库，先跳过凭据，服务可带 demo-sqlite 运行）：
   ```bash
   cp .env.example .env    # 暂不填写任何真实凭据
   ```

5. 构建并启动：
   ```bash
   docker compose up -d --build
   ```
   首次构建约 3-5 分钟（要编译 pymssql/sasl 依赖）。若 pip 装 requirements-hive.txt 失败，Dockerfile 已做降级（仅跳过 Hive 驱动），构建失败时查看 `docker compose logs` 定位。

6. 验证部署（逐项执行并确认输出）：
   ```bash
   docker compose ps                        # 状态应为 Up (healthy)
   curl -s http://127.0.0.1:18900/health    # 应返回 {"status":"ok",...}
   curl -s http://127.0.0.1:18900/api/v1/datasources | head -c 300
   curl -s -X POST http://127.0.0.1:18900/api/v1/tools/optimize_sql \
     -H 'Content-Type: application/json' \
     -d '{"datasource":"demo-sqlite","sql":"SELECT * FROM orders WHERE id = 1"}' | head -c 400
   ```
   optimize_sql 应返回包含 findings 的 JSON。

7. 确认没有挤占原有服务：对比部署前后 `ss -tlnp` 输出，除新增 18900（docker-proxy）外不应有其他端口变化。

## 完成后的固定接入信息（用于元启平台注册，直接转告用户）

- REST 基地址：`http://172.20.81.21:18900`
- REST 文档（Swagger）：`http://172.20.81.21:18900/docs`
- OpenAPI Schema：`http://172.20.81.21:18900/openapi.json`（仓库内 `agent/openapi.json` 已内置此地址）
- MCP 端点（streamable-http）：`http://172.20.81.21:18900/mcp`
- 智能体系统提示词：仓库内 `agent/system_prompt.md`
- MCP 注册模板：仓库内 `agent/mcp_registration.json`

## 异常处理

- 端口冲突报错：再次确认 `ss -tlnp | grep 18900`，若被占则向用户报告，不要擅自换端口
- 构建失败：`docker compose build --no-cache` 重试一次；仍失败则贴出完整日志
- 容器重启循环：`docker compose logs --tail 100 sql-optimizer` 排查（多为 datasources.yaml 语法错误）
- 后续要接真实数据库：编辑 `config/datasources.yaml` + `.env` 填凭据，然后 `docker compose restart`

## 安全提示

- 本次部署带的是内置 demo SQLite 数据源，接真实生产库前请为服务配置只读账号
- .env 与真实凭据不要提交回 GitHub（.gitignore 已排除 .env）

---
