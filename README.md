# 销售训练营

从审核过的知识组织销售训练，比较选题的相关性和多样性。学员可存草稿、交卷并查看逐项依据，主管可复核和校准成绩。

[查看实机操作视频 · 21.2 秒](docs/media/walkthrough.mp4)　[五轮复审与复验](docs/RELEASE.md)　[快速启动](docs/QUICKSTART.md)　[接口清单](docs/API.md)　[工程实现](docs/ENGINEERING.md)　[验收记录](docs/VERIFICATION.md)

![销售训练营的操作工作台](docs/media/overview.png)

## 运行自己的实例

需要 Linux、Bash、Docker Engine 和 Compose 插件、Buildx、Python 3、OpenSSL、GNU coreutils 与 flock。公开仓库可以直接克隆。Docker 会构建前后端并准备 PostgreSQL，首次启用 CLI 时会下载本地模型。无需在宿主机安装 Node 或单独维护 PostgreSQL。

```bash
git clone https://github.com/along315/atlas-coach.git
cd atlas-coach
./scripts/atlas.sh up
./scripts/atlas.sh admin owner shop-a 管理员
./scripts/atlas.sh status
curl -fsS http://127.0.0.1:8620/health
```

打开 [本机工作台](http://127.0.0.1:8620/)，使用刚创建的账号和交互输入的口令登录。默认仅监听回环地址。远程部署需要 HTTPS 代理，按[正式部署与恢复](docs/QUICKSTART.md)初始化。

## 从一条入园手册题源做到首次评分

1. 培训运营或管理员在「题源管理」输入商品编号 `GARDEN-PASS` 并点「切换商品」。在「本地题源审核」点「新建题源」，来源名称填“植物园入园手册”，销售场景填“商品介绍”，置信度填 `95`。
2. 客户问题填“植物园通行证如何激活？”，参考回答填“在植物园入口扫码激活。”并「提交审核」。同店销售主管或管理员核对原文，填写审核意见，选「通过并发布」并「提交审核结论」。使用本地题源无需先同步 P02。
3. 正式环境需单独配置可达的向量服务 `COACH_EMBED_BASE_URL` 和已安装的 `COACH_EMBED_MODEL`。在「检索索引」点「构建一批向量」直到待处理为零。默认文字 CLI 可用于规划、出题和评分，无法生成这些向量。演练使用词面检索时可跳过建索引。
4. 同店销售学员（`agent`）在「实战训练」选同一商品，训练目标填“练习解答植物园通行证激活问题”，题目数量选 1，难度选「基础」。点击「预览组卷」核对命中题源后「开始训练」，作答后点「交卷评分」→「确认交卷」。在「我的答卷」核对参考回答与逐题五维依据。若已锁卷但评分中断，刷新后仅「发起评分」。

[题源管理](docs/SOURCES.md)

## 多样化组卷与逐题评分

可以选择向量检索，按场景和知识来源筛题并去重。评分绑定题号和知识版本，每题保留维度、理由和审核记录。

题目和评分在岗位使用前须由主管校准。使用个人数据前先明确告知及留存范围。

[业务复核](docs/BUSINESS_REVIEW.md) · [页面复核](docs/FRONTEND_REVIEW.md) · [部署与账号](docs/DEPLOYMENT_REVIEW.md) · [升级和回退](docs/UPGRADE.md) · [就绪检查](docs/READINESS.md)

下图来自本机 HTTPS 配置，使用独立空库创建管理员后登录。没有导入演练数据。部署时先用 `/health` 确认进程存活，再检查 `/ready` 和管理员接口 `/api/admin/readiness`。上游凭据及模型效果另行验收。

![销售训练营首次登录](docs/media/production.png)

## 复现视频中的案例

在另一份全新克隆的仓库目录里运行下面的命令。若本机已运行当前项目，先停止前一实例或在首次启动时加上 `--port 新端口`。样本只写入全新的本机验收库，不能导入已经创建管理员的实例。

```bash
./scripts/atlas.sh up --offline
./scripts/atlas.sh seed --prompt
./scripts/atlas.sh status
```

用 `admin-a` 和刚设置的样本口令登录。B 店账号为 `admin-b`，两店数据彼此隔离。录制使用合成数据和显式离线的模型配置。

1. 选择「商品介绍」，将题量改为 1 题。在「检索过程与基线对比」查看 MMR 与 Top 30 对照结果。
2. 点击「开始训练」，围绕实际抽到的服务包问题作答，保存草稿并刷新答卷，核对回答后确认交卷。
3. 对照学员答案和参考答案，查看五项评分、百分制总分及逐项评分依据。

评分采用当前环境实际启用的引擎。演示仅新建一份模拟答卷，不修改题源或主管评分。

[打开或下载 MP4](docs/media/walkthrough.mp4) · [重跑浏览器场景](e2e/README.md)

![销售训练营的案例结果](docs/media/result.png)

## 技术栈与调用链

| 层次 | 实现 |
|---|---|
| 浏览器 | React 19、TypeScript、Vite、Node.js 22 构建，依赖见 [package-lock.json](web/package-lock.json) |
| 应用 | Python 3.12、FastAPI、SQLAlchemy、psycopg、httpx、Argon2，会话与页面同源 |
| 数据 | PostgreSQL 17、pgvector，独立数据库与文件卷。SQLite 用于隔离回归 |
| 专项依赖 | MMR 选题、题源快照、五维量表、成绩版本与校准 |
| 模型 | Ollama CLI 默认使用 `qwen2.5:3b`，也支持兼容 Chat Completions 的 AppKey |
| 发布 | Docker 多阶段构建、非 root 运行、Compose 健康检查、GitHub Actions |

```mermaid
flowchart LR
    A["审核题源与多轮检索"] --> B["难度组卷和答卷保存"] --> C["五维评分、复核与校准"]
    B --> D["本店业务记录与审计"]
```

默认由 CLI 生成题目并评分，也支持 AppKey。COACH_MODEL_MODE=gateway 使用 P05，local 使用本地规则。模型生成的参考事实必须与审核材料一致，结构错误不发布成绩。

模型参数存放在本机 `runtime.env`。使用 AppKey 时，先执行 `./scripts/atlas.sh init --mode appkey --model 模型名`，通过安全编辑器设置 `ATLAS_LLM_BASE_URL` 和 `ATLAS_LLM_APPKEY`，再执行 `./scripts/atlas.sh up`。已有实例直接编辑原配置。禁止提交密钥。详见[模型接入和失败语义](docs/MODELS.md)。

## 执行脚本

| 命令 | 作用 |
|---|---|
| `./scripts/verify-release.sh fresh` | 用正式配置从版本 SQL 建立独立空库，检查两店权限、会话与本仓业务 |
| `./scripts/verify-release.sh upgrade` | 通过 Git 历史恢复上版结构，带数据升级并执行相同检查 |
| `./scripts/atlas.sh account create editor shop-a operator 运营` | 交互创建独立岗位账号 |
| `./scripts/atlas.sh account revoke editor shop-a operator` | 撤销该账号已有会话 |
| `./scripts/atlas.sh config` | 校验配置，不输出完整密钥 |
| `./scripts/atlas.sh test` | 构建页面并在隔离容器中运行后端测试 |
| `./scripts/atlas.sh logs app` | 查看近期应用日志 |
| `./scripts/atlas.sh backup` | 短暂停止业务，备份数据库和文件卷 |
| `./scripts/atlas.sh restore 备份目录 restore-check` | 在新项目和空卷里恢复，不覆盖原实例 |
| `./scripts/atlas.sh down` | 停止本仓容器，保留数据卷 |

直接开发可先安装[系统依赖](docs/OPERATIONS.md)，再运行以下命令。前端构建结果由 FastAPI 托管。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
(cd web && npm ci && npm run build)
```

## 交付范围

评分用于训练反馈，正式考核需要主管校准和人工复核。CLI 的温度为请求目标，命令行不保证实际采样参数。不得从单次分数推断销售效果。

- [产品目标与权限](docs/PRODUCT.md) · [分项验收设计](docs/DELIVERY.md) · [前端版本说明](web/docs/features/README.md)
- [后端版本与建库](versions/f-261228-atlas-coach/update.md) · [OpenAPI 文件](docs/openapi.json) · [运维手册](docs/OPERATIONS.md)
- 可选关联仓库　[对话数据工坊](https://github.com/along315/atlas-conversations) · [模型治理网关](https://github.com/along315/atlas-gateway)
- 实现参考　[langchain](https://github.com/langchain-ai/langchain)。具体采用范围和取舍见[工程说明](docs/ENGINEERING.md)。
