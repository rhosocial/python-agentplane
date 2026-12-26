# python-agentplane 项目规则

> 本文件为初版。框架代码尚未动工（A0/A1 见下）；仓内已落地 **K0 基线配置**
> `deploy/keycloak/`（本地 Docker 发行者，配置即代码，入库跟踪）。框架 API 以
> "从第二实例收割"为原则（见下）。决议纪要的完整记载见本地 `.claude/plan/2026-11-06/`
> （不纳入 git 跟踪）。

## 项目定位

Agent Data Plane 家族的框架：把符合 **Service-MVC-App** 模式的服务变成
Agent Data Plane 成员。提供统一 **MCP / REST / Web / CLI** 四端 Shell、装配根
（Container）、可插拔扩展模块与架构守护测试。

概念链：

```
Service-MVC-App（模式：怎么写）
        ↓ 由
python-agentplane（框架：提供什么）
        ↓ 产出项目家族
Agent Data Plane（家族：外部域权威数据的跟踪/缓存/有界检索/异步原语服务）
```

家族成员例子：`python-github-actions-tracker`、`python-email-tracker`。

## 框架边界（2026-11-21 拍板）

本仓只交付 **Service-MVC-App 的 Service / Controller / View / App 骨架 + 四端
Shell 契约 + 安全核 + 模块协议 + 守护测试**。模式中的 M 的实现、HTTP 服务器与
应用拓扑都不在本仓实现——这是"框架不为先"的直接推论。职责划分如下：

| 关注点 | 归属 | 为什么做 / 不做 |
|---|---|---|
| 模式层 M（与 C/V/S/App 并列的那一层） | 交给 python-activerecord 系列 | 已有成熟实现；本仓只从 tracker 收割一份薄端口供 C 调用，不重复造 ORM |
| Service 私有 M（能力自带的表 / Redis 键 / 对象存储 / 文件） | 封装在 Service 内部，C 不可见 | 能力自治；C 不需要知道它用了哪些 M、如何交互 |
| ASGI/WSGI 服务器、事件循环、进程管理 | 交给 FastAPI/Flask + uvicorn/gunicorn | 部署关注点，与业务契约无关 |
| 路由 / DI / OpenAPI / 模板 | 交给各 Web 框架 | 端内机制；强行统一会变成同时兼容 ASGI/WSGI 的伪抽象 |
| 请求参数校验 | 可选：`Input` 契约 + `[pydantic]` extra | 是否校验、怎么校验由应用决定；core 零第三方依赖，Pydantic 的 JSON Schema 顺带供 MCP / CLI 生成 |
| 身份与 scope 语义（JWT/JWKS、scope、IdentityProvider 两套、HITL 任务交接） | 框架核，协议无关 | 四端共用一套身份语义；若写成 FastAPI dependency，MCP/CLI/Flask 端就得各写一遍 |
| 第三方回调的第二凭证方案（webhook HMAC 等） | 框架核，从 tracker 收割 | 回调没有用户 JWT，但须与 Bearer 共享同一身份/scope 语义 |
| 用例编排（Controller） | 框架骨架 | FastAPI 的编排绑在 HTTP 上；抬出来才能被四端复用。C 只碰模式层 M，不管 Service 私有 M |
| 有界结果信封（View） | 框架骨架（`views.py`） | "有界检索"是 family 内核；只有 V 统一，四端渲染才一致 |
| 装配 / 生命周期（Container） | 框架骨架 + 各端注册原语 | 借宿主的 lifespan / app factory，不替换它们 |
| MCP / CLI Shell | 框架（A2 吸收 mcpserver） | Web 框架不覆盖；四端一体要求它们同构 |
| 守护测试、探针规范 | 框架 | 模式硬规则须随框架分发，否则各应用自行解释 |

### 两种 M 的归属（关键）

```
App
├── C  ──直接读写──> 模式层 M   （app 领域模型，activerecord 提供；C 是唯一写入方）
│   └──调用──> Service        ← 黑盒：C 不看也不关心它内部用了什么 M、怎么交互
│                 └── 私有 M   （自有表 / Redis / 对象存储；Service 管数据与事务，连接池归 Container）
├── V
└── Adapter / Container / Security / Modules
```

- **模式层 M**：与 C/V/S/App 并列、由 activerecord 提供实现；C 是它的唯一写入方
  （即"C 唯一写 ORM 处"的原意，仅指这一层）。
- **Service 私有 M**：**不是与 C 并列的一层，而是 Service 内部对 M 的使用方式**。
  Service 自己定义 schema / 管事务，连接池由 App 配置并经 Container 注入；C 完全
  不感知。**"私有"指用途与后端绑定，不是必须另写一套类**——ActiveRecord 类围绕
  真实表设计，App M 与 Service M 可复用同一份，也可各自二次派生、混入各自接口、
  绑不同后端。
- **"有私有 M"不构成独立成 App 的理由**——这是 Service 的常态。独立 App 仍需
  "自有数据 + 多端入口 + 独立身份/部署契约"。

分层的职责与退化判据（防止为了分层而分层）：

- `Service`：**自治的小王国**——封装一个能力及其**私有 M**，结构保持简单；自己
  管理这些存储的数据、schema 与事务（**连接池生命周期归 Container**）。
  **Service 内部也可以是 MVC（M/V/C），但不得再内嵌 Service**——保持原子化；
  它的 MVC 是为 App 服务的，**不直接开 Web 服务**。公开签名只接受/返回普通数据
  或 V，**不得暴露内部派生 M 类型**（复用同一份规范 AR 类不算泄漏；泄漏是指 C
  依赖了 Service 内部的派生 / 混入细节）。可独立测试（用测试存储或 fake），
  不要求"无 DB"。
- `Controller`：一组 **Action**（动作）的宿主 + 一组 **Feature**（功能类）的实例列表。
  - **Action** = 一个用例：调 Service、**直接读写模式层 M**、装配 V；它是一个独立的
    `Action` / `AsyncAction` 对象，签名统一为 `run(ctx: ActionContext) -> V`。若某 Action
    只是透传 Service 单调用（无编排/写模式层 M），则它没有价值，让 adapter 直连 Service。
    **不存在 `action_xxx()` 方法约定**：动作只由 `ActionSpec` 声明。
  - **Feature** = 一个可挂载的横切功能（access / logging / idempotency / audit…），以
    `FeatureClass(ConfigClass(...))` 实例形式列在 Controller 上，所有 Action 共享；
    按列表顺序包裹 Action 执行。详见"Controller：Actions + Features"。
- `View`：纯数据信封（截断标记 / 游标 / freshness），不做渲染和序列化，序列化
  交给各 adapter。若 V 只是 dump ORM 对象，则与 Pydantic/response_model 重复，应砍。
- `Adapter`：哑翻译层——协议 ↔ V、凭证提取、错误映射；**禁写流程、禁 import 任何
  持久化模块（含 Service 私有 M）**。这样"同时支持 FastAPI 和 Flask"的成本才可控
  （对应守护规则"流程只写一份"）。

### 后端与连接池：App 配置阶段决定

Service 私有 M 与模式层 M **是否同一个数据库，不由框架或 Service 决定，由 App 配置
决定**。App 可以全局设一个连接池给所有后端共享，也可以分组：一组 Service 共用一个
小池、Web 模式层 M 用大池；池大小、超时、回收/保持时间各异，同库不同 schema 或不同
物理库皆可。Redis、对象存储同理，都算"后端"。

**M 类本身也可复用或派生**：围绕真实表的 ActiveRecord 类写一份即可，没必要写两份；
不同场合可二次派生、混入各自接口封装、绑定不同后端连接。例如 tracker 的 App MVC 与
GitHub Service 都会访问仓库 / runs 数据——基类共享，派生类与后端绑定各自决定。

框架侧机制：

- `StorageModule` 注册**命名后端**及其池参数（这是配置的落点，不是新抽象层）；
- **Service 不能单独启动**：无端点、无 main、无独立部署。由 App / Container 按配置
  **实例化 Service 并注入参数**（含数据库配置 / 后端句柄），Service 只是被调用的原语集合；
- Container 统一持有后端的开闭生命周期（`core/` 的 init/upgrade），Service 只用不关。

使"配置可自由切换"成立的不变式：

1. **不得在代码中固化跨边界 join / 外键**——即使当前同库、AR 类可复用，App M 与
   Service M 之间的关联也只能靠 C 编排；否则分库后就不是只改配置能解决的。
2. **Service 不创建/关闭连接池**，只使用注入的句柄；所有权归 Container。
3. **每个后端自带 schema 迁移声明**，由各自模块提供，App init/upgrade 统一执行。
4. 同库 ↔ 分库切换**不改 Service / C 代码**，只改配置。

### 数据边界：console / user_app 与领域应用（2026-12-18 补充）

- **各管各的库**：`agentplane-console` 与 `user_app` 只负责自己的数据库/表（console 的
  配置表等、user_app 的身份 schema 及其迁移），**不创建、不迁移、不代管**任何领域应用的
  数据库或表。领域应用需要数据库时，由该应用自己配置连接、schema 与迁移。
- **共用数据库时的命名隔离**：首选每个应用独立 PostgreSQL schema；若部署实际共用同一个
  库/模式，各应用自有表必须用应用前缀区分（如 `console_*` / `user_*` / `<app_id>_*`），
  不得使用无前缀的通用表名，避免与其它应用冲突。现有任意部署若仍有无前缀表名，迁入
  本应用 schema 或加前缀即可，不要求为此改动业务语义。
- **不跨领域引用**：不共享表、不跨应用建外键、不做跨域 join；需要其它领域的数据一律走
  对方暴露的接口（如目录快照投影到本地 schema），由应用层编排。
- 控制面内部（console 读 user_app 拥有的身份 schema、向其审计服务写入）按现有约定执行，
  不改变"身份 schema 归 user_app 所有、console 不负责建表"的归属。

### 示例：github-actions-tracker 的划分

| 角色 | 职责 | 持久化 |
|---|---|---|
| GitHub Service | 与 GitHub 的一切交互：凭据管理（token / webhook secret）、webhook payload 解析、调用 GitHub API；向 C 暴露封装好的原语 | **私有 M**：凭据表；DB 配置由 App 实例化时注入 |
| 模式层 M | 仓库（含 secret）、runs 等领域表 | activerecord；App 配置连接池 |
| Webhook Controller | 列 `AccessFeature(AccessConfig(credential=HMAC))`（adapter 提取签名头、security 核验签）；Action 内只做 调 Service 原语 → 更新模式层 M → 装配 V | 只用模式层 M |
| FastAPI / CLI / MCP adapter | 协议 ↔ V、凭证提取、错误映射 | 不碰持久化 |

表中两类 M **不等于两套类**：tracker 的 App MVC 与 GitHub Service 都可能访问仓库 /
runs 数据——AR 类围绕真实表写一份，可复用或二次派生、绑不同后端。划分的依据是
"谁编排 / 谁暴露原语"，不是"表归谁"。

Controller **可以很薄**——webhook C 就是上述几步，这正是预期形状，不要为了"编排感"
把它写胖；它的价值在于承担用例边界（回调后的验签、更新数据表都在这里和模式层 M），
而与外部系统交互的细节全在 Service 里。

### 框架级 Service：判断准则与清单

框架**不实现领域 Service**（GitHub / email / calendar 等由应用自己实现，见上例）。
判断一个 Service 是否属于框架：

| 条件 | 归属 |
|---|---|
| 领域专属（GitHub / IMAP / 某外部 API） | 应用自己实现 |
| 纯协议函数、无状态（验签算法、scope 判定逻辑） | `core/security` 的 async 纯函数 |
| 可插拔的后端实现（Redis / 对象存储 / 外部 client） | `modules/` 的 ProviderModule / StorageModule |
| 领域无关、有私有状态、所有成员都要 | **框架级 Service** |

**确定要做（v0 首发候选，具体签名仍需收割）：**

1. **JWKS / Token 验证 Service（有状态的那一半）**：Keycloak 是发行者，但资源服务器侧
   的本地验证是框架职责。`core/security` 放协议无关的纯验证函数 + 凭证提取接口；
   框架 Service 负责 JWKS 拉取、缓存、刷新（私有 M = 缓存），App 注入 issuer/aud 配置。
   这是四端共享身份语义的前提。
2. **UserTaskService**：原则 5 已定 HITL 任务交接是框架特性而非应用私货；天然有状态
   （短 TTL、`pending` 唯一键、单次完成的比较并交换、`observed` 的后置事实核对、事件表），
   私有 M = 任务行 + 任务事件。App 实例化并注入后端配置，C 调其原语；任务的**页面**与目标
   归属仍归应用（见"任务页"）。

**待收割确认（候选，不进 v0 首发）**：CacheService（有界缓存 + TTL + freshness）、
AuditService（审计写入 + 按 scope 查）、BoundedRetrievalService（cursor / 截断状态）、
AsyncPrimitive / TaskQueue Service。按"框架不为先"纪律，每项须在 tracker 已验证截面
找到对应物才进 v0；其中 TaskQueue 最易越界——"异步原语"是家族成员的业务领域，
不是框架基础设施。

**明确不做**：域 Service、Provider 实现（应用经 ProviderModule 注册）、Web 框架
adapter（属 Shell）、Auth Server（Keycloak）、通用 UoW / Repository 抽象（guard 禁止）。

**约束**：框架级 Service 的私有 M 同样走"命名后端配置"，不因"框架自带"而开特例
自开连接池。

### Controller：Actions + Features（三家调研结论）

对照 Django 5.2 / Laravel 13.x / Yii2 官方文档，三家在 Controller 上高度共识：
**一个动作 = 一个单方法可调用对象**；**跨切面按端点声明**（Django 装饰器 / CBV mixin
属性、Laravel middleware / FormRequest(`rules`+`authorize`) / Policy、Yii2 `behaviors()`
+ `AccessControl::$rules`）；**命名路由可反查**；**配置式命名组件注册表**（Yii2
`components`）。Yii2 更是明确的 **Controller 下分 Action**（`actionXxx()` 内联方法 /
standalone Action 类 / `actions()` 映射）。这些印证了我们的设计方向。

**采用的模型（协议无关）**：

1. **Controller = Actions + Features**。Action 是动作单元（签名 `(ctx: ActionContext) -> V`），
   Feature 是横切功能类。两者都是"类 + 配置"：
   - **Feature = 类 + 配置类**，以 `FeatureClass(ConfigClass(...))` 实例列在 Controller 上，
     所有 Action 共享，按列表顺序包裹 Action 执行。不列 = 不启用；用默认配置 = 默认功能；
     换配置 = 同类传不同 Config；换功能 = 换类。**框架不搞注册/覆盖/默认策略机制**——就是
     普通 Python 组合。
   - **Action 形态**：只有独立的 `Action` / `AsyncAction` 对象（`run(ctx) -> V`）。
     `ActionSpec` 是唯一声明来源：id、输入、输出、scope、effect、四端 binding 都在
     这里。一个 Controller 把同一业务域的 ActionSpec 聚合一次，四端从清单生成
     REST 路由 / MCP tool / CLI 子命令；没有 `action_` 前缀、没有 `dir()` 发现。
   - **配置粒度**：Feature 实例共享于 Controller 级；per-action 差异（如各 Action 的 scope）
     放进 Feature 的 Config（如 `AccessConfig.scopes_by_action`），不另建机制。
2. **框架自带的 Feature 类**：v0 提供 `AccessFeature`、`LoggingFeature` 及其 Config 类；
   其余功能由应用按需写类，框架不拟清单。Feature 类强制 sync/async 成对、方法同名；
   **Config 类共享**（纯数据，不分轨）。需持久化的 Feature（如 access 的 JWKS 缓存 +
   限速计数器）声明**命名后端**，走 App 配置与 contextvars 隔离（见"后端与连接池"）。
3. **端点命名与反查**：`register_*` 原语给 Action 起名，任务行按 action id 引用动作并生成
   任务页 URL（`/admin/tasks/{uuid}`），避免硬编码路径；URL 生成仍归 adapter。

**印证，不改设计**：Yii2 配置式 `components` + DI 分离，正是"命名后端 + App 配置注入"
的先例；三家通用 CRUD 基类（Django generic CBV / Laravel resource / Yii
ActiveController）官方文档均指出其定制限制——再次支持"CRUD 基类不进 core"。

**不采纳**：HTTP middleware 链与 Request 绑定（MCP / CLI 无法复用）；`Yii::$app` 式全局
service locator（隐式、不利测试）；Django CBV 深 mixin（守护规则要求流程可静态检查）；
按命名约定做隐式 model binding（绑死表与路由）。

依据：Django 5.2 `docs.djangoproject.com/en/5.2/topics/http/{views,decorators,middleware}`；
Laravel 13.x `laravel.com/docs/13.x/{controllers,authorization,middleware,routing}`；
Yii2 `yiiframework.com/doc/guide/2.0/en/{structure-controllers,security-authorization,concept-service-locator}`。

### 同步/异步双轨与 Controller 生命周期（2026-12-12 拍板：对等，互不引入）

- **类级别成对、方法同名**：`X` / `AsyncX` 两个类，公开方法名完全一致（`run`、
  `list_runs`、`init`…，`Feature` 的 `wrap`/`observe` 同理），同步类用 `def`、异步类用
  `async def`。Service / Controller / Action / Feature / Container / Application 全部
  强制成对；Config / V / 元数据为纯数据、不分轨。guard 检查成对性、方法名一致，
  缺一轨不通过。
- **互不引入**：同步模块不得 import 异步模块，反之亦然；不得用 `asyncio.run`、
  `to_thread`、`run_in_executor`、`asgiref` 互相桥接。共享只允许纯数据/纯 CPU 的中性
  模块（`ActionSpec`、Config、错误、V、`ActionContext`）。
- **不混轨**：Flask / 同步 CLI 只 mount 同步 Application；FastAPI / 官方 `mcp`
  SDK v2 `MCPServer` / 异步 CLI 只 mount 异步 Application。一个应用可以只实现
  一条轨。
- **Controller 全局常驻（单例）**：由 Container 持有；因无状态要求可跨请求复用。guard
  静态检查：Controller / Action / Feature 不得有可变实例属性，动作执行中不得给 `self`
  赋值；请求态一律进 `ActionContext` / contextvars。若 guard 无法可靠检查，退回每请求
  新建（Django CBV 先例）。
- 按请求选后端 / Service 变体不能靠实例状态，须走 Context 中的策略。

**应用拓扑不规定**：框架只提供 `register_*_rest / register_web / register_mcp`
之类的注册原语，由开发者决定挂一个 app（统一路由 / 连接池 / 依赖服务）还是多个
app。REST 内部按职责再分（用户调用 / 第三方回调）同理，各用不同凭证提取器。

## 架构原则

1. **框架不为先，收割为先**：API 从真实实例截面收集（2026-11-06 修订：收割
   依据 = github-actions-tracker 的已验证截面 + API 冻结面纪律；email-tracker
   暂缓，恢复后作为 v0.x 增量来源）。不做凭空设计。
2. **模式名即契约**：`Service`（能力封装，自带私有 M）· `M`（模式层 models 叶子，
   由 C 唯一写入）· `V`（协议无关返回）· `C`（controllers 流程编排）· `App`
   （adapters/*/app.py + container.py 装配）。分层只允许向下调用；Service 私有 M
   不参与该分层，C 不感知（两种 M 的归属见"框架边界"）。
3. **四端一体**：MCP / REST / Web / CLI 四个 Shell 同构装配；认证授权是**框架核**
   的横切能力（JWT/JWKS、scope），四端共享同一身份语义——这是从
   `python-mcpserver` 吸收后的最大架构收益。
4. **Keycloak 是不可替代的发行者**：唯一 OAuth 2.1 / OIDC 授权服务器（本地 Docker
   部署，取代已封存的 python-authserver 自研计划，决议见 plan
   `idp-adoption-keycloak.md`）；agentplane 属资源服务器框架，本地验证(JWKS)、
   请求路径不回源发行者、`aud` 逐字相等的接轴纪律不变。
5. **结构性约束先行于功能**：MCP 通道 schema 无凭据/敏感级数据字段；**HITL 任务交接
   （User Task：一个动作 + 只读目标 + Agent 事由 + 期限 + 主体，完成读行）是框架特性**，
   不是应用私货；一次性/限时**能力授权**链接仅用于跨人代办（A 授权 B 在窗口内替自己执行），
   本家族没有这种关系，**不实现**。
6. **扩展点是模块**：`StorageModule` / `ProviderModule` / `FrontendModule` 由
   应用注册，框架不写死任何域实现。
7. **守护测试随框架分发**：模式的硬规则（禁 UoW：指 C 与模式层 M 之间不得再插入
   UoW 抽象层，Service 私有持久化的内部组织由 Service 自定；适配层禁 import 任何
   持久化模块；Service 公开签名禁暴露私有 M 类型；流程只写一份；输出有界；
   **X / AsyncX 成对且方法名一致**；**Controller / Action / Feature 无可变实例状态**；
   **Action 签名统一为 `(ctx: ActionContext) -> V`**）做成 conftest 基元，应用项目
   发引入即自动受约束。

### 身份 Provider 与 HITL 任务交接（2026-12-26 定稿）

**Agent 提交任务，不提交能力。** 敏感动作由 Agent 建一条任务（User Task，BPMN 语义），
人用自己的会话在应用自己的源上执行，走与其它入口完全相同的 Action、scope 与审计。任务只
描述"一个动作 + 一个只读目标 + Agent 的限长事由（界面标注未核实）+ 期限 + 主体"，本身
不携带凭据、不授予权限。完成是**类型化读取**：`completed`（`source` = `executed` /
`observed`，`outcome.status` = `succeeded` / `failed`）、`declined`、`expired`；失败不是
独立状态；`observed` 表示后置事实已成立（别处做完了），结束等待而不是等到超时。

**身份是框架能力：两套"全套"都在框架包里，都是库类。**

| 套 | 内容 | 谁用 |
|---|---|---|
| `ConsoleIdentityProvider` | Keycloak JWT、本地 JWKS 验签、共享会话 cookie、`auth_time` / `acr` 证据、issuer / audience / JWKS 配置类、会话与错误码映射 | console 与领域应用 import 同一份 |
| `LocalIdentityProvider` | 签名会话、`local_tokens` 验签、`session_epoch` / 状态重读、会话年龄与重输密码证据；委托 `rhosocial.user` | 同上 |

两套**都不 import `rhosocial.agentplane_console`**；console（`agentplane-console`）只是
消费者与参考宿主，在真实部署里验收。应用只注入**四个点**：目录映射
（`(issuer, subject)` → 本应用用户行）、scope 表、证据阈值、动作绑定；需要时整体注入
自定义 provider。控制器与页面不得出现 `if mode == ...`，也不得猜证据来源——只问 provider。

**依赖方向只朝上**：

```
rhosocial.user（库；不 import agentplane、不 import 任何领域应用）
        ↑ 可选 extra: agentplane[local-identity]
python-agentplane（框架库 + console 应用）
        ↑
领域应用（tracker / schedule / contact / bankcard）
```

`user_app → agentplane[web]` 是"应用用框架"，方向正常。领域应用依赖 agentplane，
**不自行声明 `rhosocial-user`**；本仓 core 保持零依赖，`rhosocial.user` 只在
`local-identity` extra 里（动态 import，缺包时给明确错误）。

**请求路径不回源**：授权留在应用（绑定表 + scope 表 + 目标归属），console 若要权威表达
角色 / 组只走目录投影，不走请求路径 RPC；任何请求路径都不得调用 console 或发行者，token
与会话判定全在本地。

应用只写五件事：四个注入点、动作（`Action` + 类型化 `Input` 模型）、任务白名单与目标字段、
文案（六语言）、必要时覆盖页面；任务对象与 store、任务页与收件箱、wait / status、CSRF、
step-up 挂载、错误码与 JSON 契约、基础模板、静态渲染与守卫测试**随框架分发**，纪律由测试
强制而不是靠约定。

### 权限申告（Permission Declaration）

定义了权限的应用必须同时提供两份申告，且同源：

- **机器可读**：`AppManifest.permissions` 由该应用自己的 scope 词表生成，供部署工具与 console
  汇总。框架不维护第二份权限清单，也不替应用发明权限。
- **人类可读**：应用在自己的管理面提供申告页（如 `/admin/permissions`），说明本应用、每条
  scope 的作用 / 建议持有人 / 风险 / 生效位置，以及依赖的关联系统。数据由应用注入；框架只
  提供页面与渲染原语（如提供），不拥有这些数据。
- **部署一致**：身份提供商的 client scope 目录由各应用的 manifest 生成，部署脚本与 realm
  不再手写第二份。
- **边界**：应用不得替部署宣布别家应用的存在；部署的应用子集由 console / 部署注册表拥有，
  应用只能以只读投影展示。
- **守护**：完整性（每条 scope 有申告、每个工具映射到已申告的 scope、无孤儿）随应用测试
  分发；页面按静态渲染验证（六语言、RTL）。

## 吸收计划（python-mcpserver）

看板见 `python-email-tracker/.claude/plan/2026-11-06/mcpserver-absorption.md`：
三段式（不变期 → 抽取期 → 替换期），tracker / schedule / contact 逐仓迁移，
mcpserver 冻结最后 1.0 版本、只收 bugfix、置顶弃用指引。

## 发行者（Keycloak）

平台唯一授权服务器为 **Keycloak**（本地 Docker 部署；自研 python-authserver
已封存）。claims 契约（realm/aud/scope 命名/算法钉定/2FA 默认）见 plan
`idp-adoption-keycloak.md` §3 —— 它先于框架代码存在，是 `security/` 的输入。
同一 `IdentityProvider` 接口按部署取一套实现（`ConsoleIdentityProvider` /
`LocalIdentityProvider`，见"身份 Provider 与 HITL 任务交接"）；v0 先用
`FixedTokenIdentity` 顶上，切换不触碰四端。

MCP 内核用**官方 `mcp` SDK v2 的 `MCPServer`**（`mcp.server.mcpserver`），
不用独立 FastMCP 4：后者要求 Python 3.11+，且其 server extra 引入第二套
JOSE（`joserfc`）。JWKS 校验用 **PyJWT + `pyjwt[crypto]`**；异步轨走
`AsyncJwksCache`（TTL clamp、`kid` miss 单次 refresh、single-flight），
同步轨可用 `PyJWKClient`。两条轨互不 import。

## 代码规范

沿用组织约定（与姊妹项目一致）：

1. 文件头注释：`# src/rhosocial/agentplane/xxx.py`
2. 行宽 100 字符；类型注解 3.10+；LF 结尾（`.gitattributes` 已强制）
3. Sync/Async 双轨（**强制成对，互不引入**）：同步/异步是**类级别**的区分
   （`GitHubService` / `AsyncGitHubService`、`ListRunsController` /
   `AsyncListRunsController`、`AccessFeature` / `AsyncAccessFeature`），两个类的公开
   方法**同名**（都叫 `run()`、`list_runs()`、`init()`…），仅一为 `def`、
   一为 `async def`。Service / Controller / Action / Feature / Container / Application
   都必须成对出现，由 guard 检查；Config / V / 元数据不分轨。同步模块不得 import
   异步模块，反之亦然；不以 bridge 兜底的单轨实现替代。
4. **类型化 I/O（胖模型瘦控制器）**：web / REST / CLI / MCP 的输入输出必须落在
   数据类上（`InputModel`，应用层首选 `PydanticInput`）；字段校验只写在 Pydantic
   类内（`Field` / validator），**不得出现在 Action 或 Shell 的执行逻辑里**。
   `guard.assert_typed_action_io` 与 `guard.assert_validation_lives_in_models`
   随框架分发。
5. 本地测试只涉当前改动，单次 ≤180 秒；全量交给远程 CI

## 任务页：单页提交、终态幂等

一个任务从打开到结果都在**同一个页面内**完成，提交后不再导航到一次性的 POST URL：
任务在首次提交时已进入终态，再跳转/刷新会让浏览器重新打开一个已结束的地址，把"其实
已经完成"显示成"任务已过期"。

- **一页一动作、目标只读**：目标（仓库、凭据 alias）来自任务行，页面只展示、不接收；
  表单只取该 Action 输入模型里需要用户填的字段，外加拒绝按钮。框架模板固定"事由横幅 +
  目标只读 + 拒绝 + 终态"的结构，应用只能换文案；`action_id` 必须在 task-enabled 白名单内。
- **内容协商**：任务页的提交在 `Accept: application/json` 或
  `X-Requested-With: XMLHttpRequest` 时返回 JSON，否则保持 HTML（无 JS 回退）。
  两轨（`AsyncTaskPages` / `TaskPages`）与 FastAPI / Flask 两个适配器共用同一份契约，
  流程只写一份。
- **JSON 契约**：`state`（pending / completed / declined / expired / invalid）、`source`
  （executed / observed）、`outcome`（status = succeeded | failed，加 error_code /
  message）、`error_code`、`error_message`、`redirect`（仅 step-up 时给 URL）、
  `csrf_token`（仅在服务端轮换时）、`note`。状态码：403（CSRF / 证据不足）、409
  （提交与当前状态冲突，折叠成当前状态）、410（任务不存在或 uuid 无效）；**已结束的
  任务不是 410**，而是 200 加当前终态。
- **终态幂等**：重复提交不重新决定、不重复执行，它读取当前状态（条件更新 CAS，
  `StateConflict` 也折叠成当前状态，而不是一个用户无法处理的错误）。`declined` /
  `expired` 不因重复提交回到 `pending`。
- **不发放凭据**：完成任务没有一次性 payload；读到的就是 `source` 与 `outcome`，
  重复读取回答同一份状态。
- **唯一跳转**：页面脚本只在收到 `redirect`（证据不足 → step-up）时
  `window.location.assign`，其余结果原地显示。`ReauthenticationRequired` 对 HTML
  仍是 303，对 JSON 是 403 + `redirect`；standalone 的重输密码表单留在原地。
- **不变量不变**：主体只从会话推导、动作走同一 scope 表、CSRF 双提交、审计行
  （actor / intent / action / target / outcome / source）仍在 store 与 Surface 层；
  AJAX 只改变答案的媒体类型，模板里的 `<noscript>` 说明无 JS 时表单仍按原方式提交。
  六种语言与 RTL 不变。

## 目录结构（规划，抽取期定稿）

```
src/rhosocial/agentplane/
├── shell/           # 四端 Shell：mcp / rest / web / cli 的 App 基类与装配
├── core/            # 组合根模板、settings、生命周期（init/upgrade）、探针规范
├── security/        # 认证授权核：JWT/JWKS 验证、scope 策略
├── identity/        # IdentityProvider 接口与 Console / Local 两套全套（库类）
├── tasks/           # UserTask 契约、store、任务页、收件箱、wait / status
├── modules/         # 扩展点协议：StorageModule / ProviderModule / FrontendModule
├── views.py         # 协议无关返回数据的公共助手（V 层工具）
└── guard/           # 架构守护测试基元（conftest 可引入）
```

## 实施计划与 A0/A1 骨架契约（2026-11-21 拍板）

分两阶段推进：

**阶段 1 — 框架实现**

1. 冻结本节的 A0/A1 契约（代码动手前的最后闸门）。
2. 核心骨架：Container / settings / 生命周期、命名后端、双轨 Service / Controller /
   Action / Feature / View 基类、security 纯函数、按类选轨的注册原语。
3. `tests/unit/` 与 `tests/guard/`——守护测试随框架分发，属阶段 1 交付物。

**阶段 2 — examples 与验收**

- `examples/{fastapi,flask,mcpserver,cli}_app/`，各带 smoke test：同一 Controller 经
  四端调用、断言 V 一致，作为"四端一体"的验收。
- `tests/examples/`；mcpserver example 排在最后（依赖 A2）。
- FastAPI 走异步轨；Flask / CLI 走同步轨；MCP 两轨都验（stdio + HTTP）。
- 四个 example 各覆盖一种凭证方案：bearer / hmac / none + 本地身份 / stdio 固定身份。
- **入参校验示范是 examples 的职责之一**：至少给出两种写法——不校验（纯 `Input` 数据
  类）与 `[pydantic]` extra 下的 `Input` 模型；后者要演示 `protocol_schema()` 如何
  生成 MCP tool inputSchema 与 CLI 参数 / 帮助文本，以及四端各自的校验失败映射
  （422 / 表单回显 / MCP error / exit code）。

**A0/A1 冻结面（骨架契约）**

```python
# Feature = 类 + 配置类；不列 = 不启用，默认配置 = 默认功能，换配置 = 同类传不同 Config
class AccessConfig:                          # 纯数据，不分轨
    credential: str = "bearer"               # bearer | hmac | none
    scopes_by_action: dict[str, frozenset[str]] = {}
    rate: str | None = None

class AccessFeature:                         # 同步轨
    def __init__(self, config: AccessConfig) -> ...
    def wrap(self, action, ctx: ActionContext) -> V: ...
    def observe(self, ctx: ActionContext, outcome: Outcome) -> None: ...

class AsyncAccessFeature:                    # 异步轨：同名 wrap/observe
    async def wrap(self, action, ctx: ActionContext) -> V: ...
    async def observe(self, ctx: ActionContext, outcome: Outcome) -> None: ...

class ListRuns(Action):                      # 同步轨：独立 Action
    def __init__(self, github: GitHubService) -> ...
    def run(self, ctx: ActionContext) -> V: ...

class AsyncListRuns(AsyncAction):            # 异步轨：独立 Action
    def __init__(self, github: AsyncGitHubService) -> ...
    async def run(self, ctx: ActionContext) -> V: ...

class RunsController(Controller):            # 同步轨：Flask / 同步 CLI
    def __init__(self, github: GitHubService) -> None:
        self._actions = (
            ActionSpec(
                id="list",
                action=ListRuns(github),
                track="sync",
                scopes=frozenset({"github.runs:read"}),
                effect="read",
                rest=RestBinding(path="/runs", method="GET"),
                cli=CliBinding(command=("runs", "list")),
                mcp=McpBinding(tool="runs_list"),
            ),
        )

    @property
    def actions(self) -> tuple[ActionSpec, ...]: ...

class AsyncRunsController(AsyncController):  # 异步轨：FastAPI / HTTP MCP
    ...
```

- **Action 唯一形态**：独立 `Action` / `AsyncAction` 对象，签名 `run(ctx) -> V`。
  `ActionSpec` 是唯一声明来源；一个 Controller 聚合同一业务域的 ActionSpec，四端从
  清单生成 REST 路由 / MCP tool / CLI 子命令。action id 供任务行按名引用动作并生成
  任务页 URL。**取消 `action_xxx()` 方法约定**。
- `Application` / `AsyncApplication` 成对；`MountedAction` / `AsyncMountedAction`
  绑定 `(spec, surface)`，不做混轨。Feature 采用 `wrap` + `observe`，`observe`
  在结果或异常之后收到 `Outcome`。
- Feature 按 `features` 列表顺序包裹 Action 执行；框架 v0 只提供 `AccessFeature` /
  `LoggingFeature` 及其 Config，其余由应用写类。需持久化的 Feature 声明命名后端。
- `Service` 成对：`GitHubService.list_runs()` / `AsyncGitHubService.list_runs()`。
- `Container` / `AsyncContainer` 成对，同名 `init()`（一为 `def`、一为 `async def`）。
- 注册原语按传入类自动选轨：`register_rest(app, container, RunsController, ...)`。
- `ActionContext`：identity、scopes、input、trace_id、请求级 session；不含 HTTP 类型，
  也不含 Service 私有 M 的句柄。
- **参数校验可选**：`Input` 只是协议无关的输入契约；core 仅以 `typing.Protocol` 定义
  `from_protocol_data()` / `protocol_schema()`，**零第三方依赖**。是否校验、如何校验由
  应用决定；框架只在 `[pydantic]` extra 中提供默认实现（`model_validate` /
  `model_json_schema`），其 JSON Schema 顺带供 MCP tool inputSchema 与 CLI 参数 / 帮助
  文本生成。校验发生在 adapter（在构造 Context 之前），Action 内不写校验；失败由
  adapter 映射为 422 / 表单回显 / MCP error / exit code。Input 只管请求形状，业务校验
  属于 Action / Policy。
- `views.py`：有界结果信封（truncated / cursor / freshness），纯数据、不渲染。
- V / Config / guard 为双轨共享。

## 状态与触发条件（2026-11-06 修订）

身份线先行（vistart 拍板，email-tracker 暂缓）：

- [x] **K0**：Keycloak 基线（compose + realm 骨架，claims 契约落地；2026-11-06
      实测通过，验收记录见 `deploy/keycloak/README.md`）
- [ ] **A0/A1**：agentplane v0 内核 —— 收割依据改为 tracker 已验证截面 +
      API 冻结面纪律（原 email-tracker 触发条款废止）；框架级 Service 首发清单
      见"框架边界"
- [ ] **U1/U2**：python-user 应用形态（REST+CLI → Web）—— 应用侧方案与
      细节存 python-user 仓 `.claude/plan/2026-11-06/`
      （python-user-boundary.md / app-implementation-plan.md）；
      框架侧义务见 `identity-line-implementation-plan.md`
- [ ] **A2**：shell/mcp + KeycloakIdentity + provisioning（含吸收
      python-mcpserver 最后 1.0 源码）
- [ ]（不阻塞身份线）github-actions-tracker 迁移到框架 = 框架验收；迁移后
      观察期宣布 mcpserver 弃用归档
- [ ] email-tracker 恢复时：偏离点继续入 deviation-log，作为 v0.x 增量收割
