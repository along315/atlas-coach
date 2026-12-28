# HTTP 接口索引

以下列表从应用路由生成。参数、请求结构和响应类型请导入 [OpenAPI 文档](openapi.json)。接口按会话授权，未登录返回 401，无操作权限时返回 403。浏览器修改请求须来自允许的来源，凭据不要放入 URL。

| 方法 | 路径 | 处理说明 |
|---|---|---|
| GET | `/health` | 无参数，检查数据库连通性后返回状态字典，数据库异常使探针失败 |
| POST | `/api/auth/login` | 校验 Login、Request 来源和 Session，给 Response 设置 Cookie，返回身份字典，失败抛 401 或 429 |
| POST | `/api/auth/logout` | 从 Request 读取令牌，在 Session 和 Response 同时撤销，返回状态字典，数据库异常回滚 |
| GET | `/api/auth/me` | 返回 Actor 身份字典，身份缺失由依赖抛 401 |
| GET | `/api/audit` | 按 Actor 店铺从 Session 分页读取审计，整数 limit 和 offset 限制范围，可选追踪串筛选；返回字典，越权或参数无效抛 HTTPException |
| GET | `/ready` | 接收 Request，仅返回包含 ready 布尔值的 JSONResponse，未就绪为 503，无预期异常 |
| GET | `/api/admin/readiness` | 按 Request 与已认证管理员 me（Actor）实时核验本店，返回字典，未登录或越权由依赖抛 HTTPException |
| GET | `/api/sources/local` | 按身份 me、商品 product_id、可选状态 status 和整数 limit、offset 分页，使用 session 返回送审记录字典，鉴权失败抛 403 |
| POST | `/api/sources/local` | 将管理者 me 的 body（SubmissionInput）用 session 送审，返回记录字典，敏感输入抛 422，冲突抛 409 |
| POST | `/api/sources/local/{submission_id}/review` | 在 session 由审核身份 me 按 submission_id（str）及 body（DecisionInput）作出决定，返回材料字典，越界、过期或违规抛 403、404、409 或 422 |
| GET | `/api/products` | 分页发现商品 |
| GET | `/api/sources/index` | 读取当前商品索引 |
| POST | `/api/sources/index` | 按缺失版本建立一批语义向量 |
| GET | `/api/sources` | 列出题源元数据 |
| POST | `/api/sources/sync` | 同步审核来源 |
| POST | `/api/sources/{source_id}/withdraw` | 停用同一发布的文章和片段 |
| POST | `/api/plan` | 预览主题检索与固定基线 |
| GET | `/api/exams` | 分页查询本人或主管工作台 |
| POST | `/api/exams` | 按审核来源创建试卷 |
| GET | `/api/exams/{exam_id}` | 读取授权答卷 |
| PUT | `/api/exams/{exam_id}/answers` | 保存答题进度 |
| POST | `/api/exams/{exam_id}/submit` | 锁定所有答案 |
| POST | `/api/exams/{exam_id}/grade` | 运行首次评分或主管重评 |
| POST | `/api/exams/{exam_id}/review` | 追加主管校准记录 |
