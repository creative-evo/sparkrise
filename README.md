# SparkRise

SparkRise 是面向客户的 AI 营销内容生成平台，包含客户前端、独立管理前端和 Python 后端。后端采用九模块的模块化单体，通过独立 HTTP/API 服务对接外部 AI 能力。

本文说明项目依赖文件和部署制品使用的技术栈，不代表所有功能或生产部署已完成。下表为依赖声明范围，精确安装版本以各工程锁文件为准。

## 前端技术栈

客户前端位于 `frontend/`，管理前端位于 `admin-frontend/`；两者独立构建，采用相同基础技术栈。

| 技术 | 依赖声明 | 用途 |
| --- | --- | --- |
| Vue | `^3.5.47` | 页面与组件开发，Composition API |
| TypeScript | `^6.0.3` | 静态类型检查 |
| Vite | `^8.4.2` | 开发服务与生产构建 |
| Vue Router | `^5.7.0` | 路由与 History 模式导航 |
| Pinia | `^4.1.0` | 会话摘要、界面状态与编辑状态 |
| TanStack Vue Query | `^5.108.7` | 服务端数据查询、缓存与变更管理 |
| Element Plus | `^2.14.9` | UI 组件 |
| vue-tsc | `^3.4.1` | Vue 单文件组件类型检查 |
| Vitest | `^5.1.2` | 单元测试 |
| Vue Test Utils / jsdom | `^2.6.0` / `^31.2.0` | 组件测试与 DOM 测试环境 |

前端生产镜像使用 Node.js `22.22.1` 构建，由 Nginx 提供两套独立静态站点。普通接口使用 HTTP/JSON，任务进度和对话事件使用 SSE。

依赖清单：[客户前端 package.json](frontend/package.json)、[管理前端 package.json](admin-frontend/package.json)。各自使用 `package-lock.json` 锁定依赖。

## 后端技术栈

后端位于 `backend/`，使用 FastAPI 提供接口，Celery 执行异步任务。模块之间通过本地 typed port 和 DTO 协作。

| 技术 | 依赖声明 | 用途 |
| --- | --- | --- |
| Python | `>=3.12,<3.13` | 后端运行环境 |
| FastAPI | `>=0.115,<0.116` | HTTP API 框架 |
| Uvicorn | `>=0.32,<0.33` | ASGI 服务 |
| Pydantic | `>=2.10.4,<2.11` | DTO、输入校验和结构化数据 |
| Pydantic Settings | `>=2.7,<2.8` | 配置模型与加载 |
| SQLAlchemy AsyncIO | `>=2.0.36,<2.1` | 异步数据库访问与事务管理 |
| asyncmy | `>=0.2.9,<0.3` | MySQL 异步驱动 |
| PyMySQL | `>=1.1.1,<1.2` | 迁移工具使用的同步 MySQL 驱动 |
| Alembic | `>=1.13,<1.14` | 数据库版本与迁移管理 |
| Celery / Kombu | `>=5.7,<5.8` | 异步任务与消息传输 |
| redis-py | `>=6.4,<7` | Redis 客户端；与 Redis 服务端版本分别管理 |
| HTTPX | `>=0.27,<0.28` | 外部 AI、配置中心及第三方 HTTP 调用 |
| structlog | `>=24.4,<25` | 结构化日志 |
| argon2-cffi | `>=25.1,<26` | 用户口令哈希 |
| cryptography | `>=51,<52` | 签名验证与加密基础能力 |

后端开发检查使用 pytest、pytest-asyncio、pytest-cov、Ruff 和 MyPy。

依赖清单：[pyproject.toml](backend/pyproject.toml)，精确版本：[uv.lock](backend/uv.lock)。

## 数据与中间件

下列版本来自当前 Compose 镜像声明，不代表云端已安装或运行的版本。

| 组件 | 镜像声明版本 | 用途 |
| --- | --- | --- |
| MySQL | `8.4` | 单业务库 `sparkrise`，使用模块表前缀区分数据归属 |
| Redis | `8` | cache/work 两实例，分别承载缓存会话与 Celery Broker 等工作传输 |
| Nginx | `1.27-alpine` | HTTPS 入口、双域路由、API/SSE 反向代理与静态站点 |
| Nacos | `2.4.3` | 非敏感运行配置、SecretRef 与配置版本；不用于服务注册发现，不存密钥值 |
| Qdrant | `1.12.4` | 向量检索存储 |
| 对象存储 | 阿里云 OSS（`SPARKRISE_OBJECT_DRIVER=oss`，非 Compose 镜像） | 私有对象存储；MinIO 已退役（deploy/README.md §7） |

首期部署使用 Docker 与 Docker Compose。当前后端为模块化单体，同一后端制品按 web、control 和六个 Celery prefork worker 分工运行。

密钥和真实环境凭据通过仓库外受控配置及只读挂载提供，不写入 README、源码或依赖锁文件。

## 工程目录

```text
sparkrise/
├── frontend/          # 客户端 Vue 工程
├── admin-frontend/    # 管理端 Vue 工程
├── backend/           # FastAPI、业务模块与 Celery 运行代码
├── db/                # DDL、迁移与数据库生成输入
├── deploy/            # Dockerfile、Compose、Nginx 与备份工具
└── tools/             # 数据库及开发辅助工具
```

部署制品说明：[deploy/README.md](deploy/README.md)。项目协作规则：[AGENTS.md](AGENTS.md)。
