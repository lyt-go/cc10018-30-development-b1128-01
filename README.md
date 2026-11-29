# 海洋环境监测数据分析系统

海洋学家、监测工程师和数据分析师共同管理海洋监测站点，记录水质与生物多样性数据，分析生态环境变化趋势后按监测周期编制评估报告。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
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
| 站点登记 | `station_register` | 监测站点 | 站点编号、站点名称、所属海域 |
| 水质监测 | `water_quality` | 水质数据 | 监测站点、水温读数、盐度读数 |
| 浮游生物调查 | `plankton_survey` | 浮游生物记录 | 调查站点、网具型号、采样深度 |
| 底栖生物调查 | `benthos_survey` | 底栖生物记录 | 调查站点、底质类型、采样工具 |
| 沉积物分析 | `sediment_analysis` | 沉积物样品 | 采样站点、采样深度、粒度组成 |
| 营养盐监测 | `nutrient_monitor` | 营养盐数据 | 监测站点、硝酸盐浓度、磷酸盐浓度 |
| 赤潮预警 | `red_tide_alert` | 赤潮记录 | 发生海域、优势藻种、藻密度 |
| 海气观测 | `meteorological_obs` | 气象数据 | 观测站点、风速读数、风向数据 |
| 海流测量 | `current_measure` | 海流数据 | 测量站点、流速数据、流向数据 |
| 生物多样性评估 | `biodiversity_index` | 评估记录 | 评估区域、Shannon指数、Simpson指数 |
| 污染源排查 | `pollution_source` | 排查记录 | 排查区域、污染类型、疑似来源 |
| 栖息地制图 | `habitat_map` | 栖息地图层 | 图层名称、覆盖海域、底质类型 |
| 设备部署 | `equipment_deploy` | 设备记录 | 设备编号、设备类型、部署站点 |
| 数据校准 | `data_calibration` | 校准记录 | 仪器编号、校准项目、标准值 |
| 调查航次 | `research_voyage` | 航次档案 | 航次编号、调查海域、起止日期 |
| 模型模拟 | `model_simulation` | 模拟记录 | 模拟主题、模型类型、输入参数 |
| 评价报告 | `assessment_report` | 报告档案 | 报告标题、监测周期、评价海域 |
| 协作单位 | `cooperation_unit` | 协作档案 | 单位名称、协作内容、协作周期 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个模块仍保留独立`backend/app/services/<模块>.py`，用于承载各模块业务逻辑。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 海况交接包（调查航次随班交接）

值班员为航次档案制作随班交接的海况依据，下一班凭交接包编号确认哪段海况已查、能否出航。
领域逻辑在 `backend/app/services/sea_handover.py`，HTTP 适配在 `backend/app/routers/handover.py`，
前端面板为 `frontend/src/views/SeaHandoverPanel.vue`（挂在“调查航次”页）。

业务规则：

- 只接受计划海域**同站**（按站点登记的所属海域校验）且观测时间落在**航次时段**内的海气观测，
  跨区域、跨时段误选直接拦截并说明原因。
- 风速与风向必须来自同一次实测；缺项时返回明确的待测时段，不允许进入交接包。
- 交接包按已核验证据组内容签名，相同版本的重复导出复用同一份结果；新版本递增版本号，旧版本保留可查。
- 下载文件末行内嵌 `sha256` 校验和，出航确认必须按文件内容复核通过、证据快照未被改写；
  一次成功出航确认必须随附一份合法交接包，并在航次档案记录证据编号与实际采用来源。
- 迟到的恶劣海况记录（风速 ≥ 10.8 m/s 或观测被标记“恶劣海况”）会使已下载交接包失效，
  确认页提示“不能继续、需重新取包”；已确认档案只附原始材料快照，不回写新增读数。
- 失败的交接请求同样登记，可从下载页按原选择重试。

接口（均以航次 id 隔离）：

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/research_voyage/{id}/handover` | 确认页/下载页汇总：候选观测、结论、交接包、请求与确认记录 |
| POST | `/api/research_voyage/{id}/handover/export` | 制作交接包（`selected_ids` 为空则自动选取同站同时段实测） |
| POST | `/api/research_voyage/{id}/handover/requests/{rid}/retry` | 重试失败的交接请求 |
| GET | `/api/research_voyage/{id}/handover/packages/{pid}` | 按文件内容复核交接包 |
| GET | `/api/research_voyage/{id}/handover/packages/{pid}/download` | 下载带校验和的交接包文件 |
| POST | `/api/research_voyage/{id}/actions` | `确认出航` 动作，body 带 `package_id` |
