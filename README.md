# 案例归因台

本地文本分类模型根据标注案例判断问题归属类别，展示判断依据，并将低置信度预测交给人工复核。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 案例登记 | `case` | 案例 | 案例描述、收集渠道、收件日期 |
| 分类树 | `category` | 类别 | 类别名称、父级类别、判定说明 |
| 标注样本 | `annotation` | 标注样本 | 案例编号、标注类别、标注人员 |
| 模型版本 | `model` | 模型版本 | 版本号、训练日期、训练样本数 |
| 预测结果 | `prediction` | 预测结果 | 案例编号、预测类别、置信度 |
| 置信度规则 | `confidence` | 置信度规则 | 规则名称、最低阈值、适用类别 |
| 人工复核 | `review` | 人工复核 | 预测编号、复核人员、复核意见 |
| 纠错反馈 | `feedback` | 纠错反馈 | 预测编号、错误说明、正确类别 |
| 性能指标 | `metric` | 性能指标 | 指标名称、当前值、基线值 |
| 实体提取 | `entity` | 实体提取 | 案例编号、实体名称、实体类型 |
| 关键词映射 | `keyword` | 关键词映射 | 关键词、映射类别、权重系数 |
| 批量处理 | `batch` | 批量处理 | 任务名称、案例数量、开始时间 |
| 数据来源 | `source` | 数据来源 | 来源名称、来源类型、接入方式 |
| 导出报告 | `export` | 导出报告 | 报告名称、时间范围、包含类别 |
| 审计追踪 | `audit` | 审计追踪 | 操作时间、操作类型、操作人员 |
| 阈值配置 | `threshold` | 阈值配置 | 配置名称、阈值参数、生效范围 |
| 重训触发 | `retrain` | 重训触发 | 触发原因、触发时间、新增样本数 |
| 对比视图 | `comparison` | 对比视图 | 对比名称、版本A、版本B |
| 标签建议 | `tag` | 标签建议 | 案例编号、建议标签、关联案例 |
| 超时提醒 | `overdue` | 超时提醒 | 案例编号、超时时长、提醒次数 |

## 同级类别复核区间（新增能力）

分类树中同一父级下的两个同级类别得分接近时（如「物流」79、「售后」78，分差 1），
负责人配置复核区间后，系统按置信度规则的类别范围与分差阈值核验，分差落入区间/低于门槛
即自动分流，生成**候选复核单**供人工核对入选类别及其共用业务解释（父级判定说明）。

领域实现集中在 `backend/app/services/sibling_review.py`，数据落在三个模块表：

| 模块 key | 内容 |
| --- | --- |
| `review_band` | 复核区间设置：配置名称、区间下限/上限、分差阈值、分数区间、适用类别范围、负责人 |
| `candidate_ticket` | 候选复核单：冻结的两个候选选项（实际类别 id/登记编号、名称、原分、父级 id/名称/父级说明）、树版本、分差与阈值、选中身份、办结原分 |
| `tree_snapshot` | 每次分类树读取的版本快照（内容哈希 `tree-<sha1前16位>`），供候选单按同一树版本复原 |

关键语义：

- 候选类别与各自父级说明来自**同一次 `category` 表读取**；候选单永久内嵌该快照与 `树版本`。
- 类别名称重合（同名不同父）时一律以类别记录 id / 登记编号作为实际身份留档，办结按单内冻结身份选择。
- 复查可因两边证据冲突中断（`复查中断`），单据仍可随时 `GET` 取回并 `继续复查`；重复准备按
  「树版本 + 类别身份 + 原分 + 区间」幂等返回未办结的同一单。
- 办结时单据展示触发申请的两项原分（`原分` / `两项原分` / `办结展示.两项原分`），并把入选类别
  回写分类树（`status=已确认`、挂 `复核工单`）与审计；办结后更名/移动类别，历史单仍保留发起时的两个选项。
- `POST /api/sibling-review/prepare` 兼容多种入参：`scores`/`candidates` 列表、`{类别: 得分}`
  字典、`类别A/分数A` 平铺；类别可用 id、登记编号或名称（可带父级线索）。

主要 HTTP 接口（另有 `review-band`、`candidate-review`、`peer-review` 等路径别名，
以及通用 `/api/review_band`、`/api/candidate_ticket` 资源路由与动作通道）：

```text
GET  /api/sibling-review/configs                 区间设置列表
POST /api/sibling-review/configs                 负责人设置区间（可同时带 scores 立即分流）
POST /api/sibling-review/configs/{id}/run        按已存区间执行分流
POST /api/sibling-review/prepare                核验分差并生成候选单
GET  /api/sibling-review/tickets                候选单列表（status/scope/page/size）
GET  /api/sibling-review/tickets/{ref}           候选单详情（含冻结选项与原分）
POST /api/sibling-review/tickets/{ref}/complete   办结：{selected_category_id|choice, 复核人员, 复核意见}
POST /api/sibling-review/tickets/{ref}/interrupt 中断：{reason}
POST /api/sibling-review/tickets/{ref}/resume    继续复查
POST /api/sibling-review/tickets/{ref}/reprepare 按原参数与同一树版本重新准备
GET  /api/sibling-review/tree/{version}          按树版本复原分类树快照
POST /api/category/{id}/rename                   类别更名/移动（办结后更名场景）
PATCH/PUT /api/{module}/{id}                     通用更正通道
POST /api/{module}/{id}/actions                 通用动作（ActionPayload 支持 values 携带选择）
```

前端在左侧导航「同级复核」（路由 `/sibling-review`，`frontend/src/views/SiblingReviewView.vue`）
提供区间设置、发起分流、候选单核对（按身份单选）、中断/继续/办结/重新准备的完整工作台。

79/78 典型流程：

```bash
# 1. 建父级与两个同级类别（经通用分类树接口）
curl -s -X POST localhost:8000/api/category -H 'Content-Type: application/json' \
  -d '{"values":{"类别名称":"客服中心","父级类别":"平台服务","判定说明":"物流与售后共用业务解释"}}'
curl -s -X POST localhost:8000/api/category -H 'Content-Type: application/json' \
  -d '{"values":{"类别名称":"物流","父级类别":"客服中心","判定说明":"物流说明"}}'
curl -s -X POST localhost:8000/api/category -H 'Content-Type: application/json' \
  -d '{"values":{"类别名称":"售后","父级类别":"客服中心","判定说明":"售后说明"}}'
# 2. 负责人设置复核区间（分差阈值 5）
curl -s -X POST localhost:8000/api/sibling-review/configs -H 'Content-Type: application/json' \
  -d '{"配置名称":"同级接近区间","负责人":"周负责人","分差阈值":5,"区间下限":0,"区间上限":5,"适用类别范围":"客服中心"}'
# 3. 79/78 分流（把上一步返回的类别 id 填入 category_id）
curl -s -X POST localhost:8000/api/sibling-review/prepare -H 'Content-Type: application/json' \
  -d '{"config_id":1,"scores":[{"category_id":4,"score":79},{"category_id":5,"score":78}]}'
# 4. 人工按身份办结
curl -s -X POST localhost:8000/api/sibling-review/tickets/1/complete -H 'Content-Type: application/json' \
  -d '{"selected_category_id":4,"复核人员":"小陈","复核意见":"核对共用解释后入选物流"}'
```

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
