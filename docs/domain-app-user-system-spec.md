# 领域应用用户体系规范（Domain Application User System Specification）

- 状态：草案（2026-12-20）
- 适用：所有领域应用（包括单机运行的部署与接入 `rhosocial-agentplane` 管理面的部署）
- 上位规范：[领域应用规范](domain-app-spec.md)
- 落地指南：[领域应用开发指南](domain-app-developer-guide.md)
- 范围：身份体系的选择与边界、认证主体的生产与传递、目录数据的使用、领域数据与审计中的身份标识、四端一致性
- 不包含：界面视觉规范（见 `rhosocial-webui` 的前端规范）

## 1. 基本原则

1. 每个应用部署**有且仅有一个身份体系**（identity system）。
2. 身份体系在部署时选定，**选定后永久不可变更**。
3. 应用业务核心只依赖认证后的身份主体 `Principal`，不依赖具体身份体系的实现。
4. 凭据、账号、目录（用户/群组/角色）与应用的领域数据分属不同边界，不共享表、不跨域 join、不建外键。
5. 令牌 / API key 是所选身份体系的凭据形态之一，**不构成第二套用户体系**。

## 2. 身份体系及其选择

### 2.1 内置身份体系

| 身份体系 | 定位 | 人类用户与组织数据归属 | 提供方 | 典型场景 |
|---|---|---|---|---|
| `local` | 应用自带的本地用户体系 | 应用自己的身份库 | `python-user`（后端与前端一并提供） | 单机运行，不接入 console / Keycloak |
| `agentplane` | 接入 agentplane 平台 | console / `python-user`（Keycloak 发行，console 管理） | agentplane 安全核 + 可选目录快照投影 | 接入管理面的部署 |

- **`local`**：职责全部由 `python-user` 承担，包括**后端**（账号、会话、令牌、校验，可选 RBAC）与**前端**（登录/登出、会话管理、账户自助、step-up 等页面或组件）；应用只负责接入，不自行实现一套本地账号界面。若应用不愿依赖 `python-user`，必须自行提供符合本规范的 `local` 适配器（含前后端），并满足 §4 的下限要求。
- **`agentplane`**：认证由 agentplane 安全核完成（Keycloak 为唯一发行者，本地 JWKS 验签）；应用不建用户、群组、角色表；需要显示名或群组时按 §5 使用目录投影。
- 两种模式的名称是稳定标识，部署配置取值分别为 `local` 与 `agentplane`。

### 2.2 其他平台

- 接入 `agentplane` 之外的平台时，由用户自行开发**身份体系适配器**，实现 §3 的端口契约（凭据验证产出 `Principal`，可选目录投影），并以独立名称注册为部署配置中的身份体系。
- 本规范不预设其他平台的名称与协议；适配器仍须遵守本规范关于 `Principal`、令牌、目录与领域身份标识的全部约束。

### 2.3 部署选择与不可变性

- 部署配置以显式项（如 `IDENTITY_SYSTEM=local|agentplane|<adapter>`）在进程启动时选定并校验；**请求路径不得按来源嗅探身份体系、不得按请求切换，也不得以“查不到就退回另一套”的方式回退**。
- **选定后永久不变**：同一个部署、同一份领域数据不提供身份体系切换，不提供“本地账号升级为 agentplane 账号”或反向迁入。更换身份体系视为新部署加独立的数据迁移项目，不属于应用功能；本规范不定义、也不要求任何自动或半自动切换流程。
- 同一部署内**不允许同时开启两套人类用户登录**（例如同时开放本地密码登录与 console 登录）。`local` 与 `agentplane` 互斥，不能作为主备或阶段并存。
- 令牌不是例外：`local` 模式下的本地令牌由 `local` 身份体系签发与校验；`agentplane` 模式下的服务令牌、`client_credentials` 等由 Keycloak / agentplane 签发与校验。它们与人类凭据同属**同一个**身份体系。
- 当前选定的身份体系应可从部署配置与诊断输出读取（如启动日志、`/readyz` 的非敏感信息），便于确认；不得暴露任何密钥。
- 应用代码不得出现按身份体系分支的领域逻辑；差异只存在于启动装配与适配器层。

## 3. 统一身份内核：`Principal`

### 3.1 `Principal` 值对象

- 每个经过认证的请求在进入业务前产出冻结的 `Principal`（沿用 `agentplane.security.Principal` 或各轨等价实现），至少包含：`issuer`、`subject`、`kind`（`user` | `service`）、`scopes`、`expires_at` 等。
- `issuer` 标识签发方：`local` 适配器使用部署内稳定的命名空间（如 `local:<app_id>`）；`agentplane` 使用 Keycloak issuer；其他平台遵循其规范。`subject` 是不透明字符串，在 `issuer` 内唯一。`kind` 区分人类用户与服务身份，服务身份的 `subject` 使用客户端标识，不得冒充用户。
- 身份由协议适配层从凭据解析后放入 `ActionContext`（或等价上下文）。**任何 Action / MCP tool / REST / Web / CLI 的输入字段都不得携带身份**（不得以 `user_id`、`owner`、`subject`、`tenant_id` 等作为身份依据）。解析完成后原始秘密（令牌原文等）不再进入业务逻辑与日志。
- 四端（REST / MCP / Web / CLI）共用同一 `Principal` 语义：CLI 在 `local` 模式下经本地登录或令牌取得主体，在 `agentplane` 模式下经平台令牌取得主体；不得存在某一端独有的“隐式用户”。

### 3.2 身份体系适配器端口

- 适配器的最小契约：从协议层凭据（Bearer 令牌、会话 cookie、API key 等）验证并产出 `Principal`；验证失败返回统一的未认证错误，不泄露可供枚举的细分原因（本地登录表单可给出通用提示，但仍不区分“用户名不存在”与“密码错误”）。
- 需要本地目录数据的 `agentplane` 部署额外实现目录快照消费者（见 §5）；不需要时不得实现无用同步，也不得在 manifest 中声明 `directory_snapshot`。
- 适配器与业务之间只通过 `Principal` 交互；业务代码不得 import 具体适配器，也不得读取适配器的私有表。

## 4. `local` 身份体系

- 首选实现由 `python-user` 提供：后端库（身份锚点、会话/令牌、可选 RBAC）与前端页面/组件一并交付，应用按部署配置接入。应用不在自己的领域 schema 中重建账号或角色表；`python-user` 的身份库归其自身所有，领域应用只通过 `Principal` 与稳定主体标识引用用户，不直接读写其表、不建外键。
- 若应用不使用 `python-user`，其自建 `local` 适配器至少满足：
  - 令牌 / 会话只保存不可逆哈希或等价的可验证签名凭证，可吊销、可设过期，账号可停用；
  - 密码等凭据不得明文存储，不得有默认口令；首个管理账号经 CLI / 初始化流程创建；
  - 登录失败有节流，错误提示不泄露账号是否存在；
  - 提供与后端配套的前端登录/登出、会话管理与账户管理界面，并符合组织前端规范。
- `local` 模式完全独立运行：不请求 console、不要求 Keycloak 可用、不要求 manifest。若发布 `AppManifest`，其 `identity` 描述本地体系，`capabilities.directory_snapshot` 为 `false`。

## 5. `agentplane` 身份体系

- 人类用户与组织数据（账号、群组、成员关系、角色）归 console / `python-user`；应用不建用户表、群组表、角色表。
- **认证**：Keycloak 签发令牌，应用经 agentplane 安全核本地验签（JWKS），请求路径不向发行者或 console 回源。
- **授权分两层**：
  - 请求级 scope：应用在 manifest 声明自己的权限词表（`<app_id>.<resource>:<action>`），令牌 scope 是请求级授权信号；
  - 资源级授权：归属、协作者、可见性等由应用自有的领域 ACL 依据 `Principal` 判定。
  - 角色语义归 console / RBAC，应用不读取、不解释角色表。目录群组若需要影响应用权限，只能通过“console 将角色映射为令牌 scope”或“目录快照中的 `permissions` 映射”显式达成，不按名称猜测。
- **目录快照投影**（可选）：
  - 仅在需要显示名、邮箱、群组等目录数据时启用，契约以 `rhosocial-user` 的 `DirectorySnapshot` 为唯一来源（状态 + 墓碑，按 `version` 增量应用）；
  - 投影写入应用自己的 schema，是只读缓存，不作为权限的唯一依据；请求路径不访问 console；同步失败标记 `stale` 并降级显示（可回退为截短的主体标识），不阻塞业务；
  - 来源方的整数 `user_id` 仅用于投影内部与墓碑定位，**领域数据归属不得使用它**；
  - 用户停用、删除或投影过期只影响访问判定与显示，**不级联删除领域内容**；归属转移走应用自己的显式流程。
- 应用可在自己的库中保留最小的调用方标识行（如配额/计费所需的 `issuer`、`subject`、`kind`、状态、时间），但不得扩展为档案表（不存角色、群组、密码、邮箱档案等）。

## 6. 领域数据与身份标识

- 领域数据（文档、日程、联系人、运行记录及审计列等）以认证后的主体标识归属与操作者；鉴权只依据服务端解析出的 `Principal` 与领域 ACL，绝不信任请求参数中的“我是谁”。
- 应用不与管理面 / 身份库共享表、不建跨库外键、不做跨域 join；需要目录数据时走目录投影或对方接口。
- **领域归属键：`PrincipalKey = (issuer, kind, subject)`**（2026-12-20 定稿）：
  - `kind` 属于身份的一部分，取值 `user` / `service`；`issuer` 与 `subject` 为不透明字符串，精确比较，不折叠大小写、不 trim、不做 Unicode 归一化，不得截断。
  - **存储为三列**，不用单列拼接串、定长摘要或应用内代理键：`<role>_issuer`、`<role>_kind`、`<role>_subject`（如 `created_by_issuer` / `created_by_kind` / `created_by_subject`）；领域 ACL 表用 `principal_issuer` / `principal_kind` / `principal_subject`。类型建议 `issuer` 为 `varchar(512)`、`kind` 为 `varchar(16)`、`subject` 为 `varchar(255)`，均 `NOT NULL`；不使用 `citext` 等不区分大小写的比较类型。
  - 不建指向身份库、console 或目录投影表的外键；投影墓碑不得破坏领域数据。
  - 索引由查询模式决定：归属/操作者查询建 `(issuer, kind, subject)` 复合索引；ACL 表以“资源 + 主体三元组 + 关系”作唯一约束，并为“共享给某主体”的查询建主体三元组反向索引。
  - 接口与 View 以结构化对象 `{issuer, kind, subject}` 表示主体标识，**不定义也不暴露拼接规范串**；运行期若需缓存键可自行编码，但不得把编码串存入数据库再解析。
  - 后台与系统动作使用应用声明的服务主体（`kind=service`，`issuer` 为部署所选身份体系的签发方，`subject` 明确且不与真实主体冲突），不以 `NULL` 或空串表示操作者。
  - 存量：llm-center 已有的 `(principal_issuer, principal_subject, principal_type)` 与本规范一致，只统一术语；`local` 模式下既有以整数 `user_id` 隔离的应用可继续沿用，新表按本节设计，不得新增强依赖本地自增用户 id 的设计。
- 用户停用、离职或被删除不删除其领域内容；内容可见性、所有权转移与协作者清理由各应用按自身领域语义处理。
- 受众 / 可见性（如内容管理中的 audience）是领域语义，不是身份体系或权限，不得混作授权依据。

## 7. 展示与错误契约

- 需要向界面展示“谁”的接口返回统一的主体投影 DTO：主体标识 `{issuer, kind, subject}`、`display_name`（可空）、`source: local | directory`、`stale: bool`。目录投影缺失时正常降级，不因显示名缺失返回错误页。
- 错误语义至少区分：`unauthenticated`（未提供或无效凭据）、`forbidden`（缺 scope 或领域 ACL 拒绝）、`principal_disabled`（账号停用或目录投影标记停用）；各协议的状态码与错误体映射沿用适配层约定。
- 展示名来自身份体系接口或目录投影缓存，不复制到领域表作为事实；复制只允许作为带 `stale` 标记的缓存。

## 8. 与 `AppManifest`、目录快照的关系

- 只有 `agentplane` 模式的部署发布 `AppManifest` 并接入 console；`local` 部署不依赖 manifest，也不受 manifest 演进影响。
- `agentplane` 部署的 manifest `identity` 声明绑定的身份（`binding`、`audience`、`scopes`）；`capabilities.directory_snapshot` 只在实际实现投影时为 `true`，不得声明未实现的能力。
- 目录快照契约以 `rhosocial-user` 的 `DirectorySnapshot` 为唯一来源，各应用不重复定义同构 JSON。
- 其他平台适配器不借用 agentplane 的 manifest 语义；若接入平台有类似服务目录，由适配器与平台另行约定。

## 9. 测试要求

- 身份适配器测试使用假实现或本地假令牌，不依赖真实 Keycloak、console 或网络。
- 至少覆盖：未认证与无效凭据被拒；两个不同 `issuer` 下相同 `subject` 不串数据；`service` 与 `user` 主体不能互相冒充；停用主体被拒；目录投影中的停用/墓碑生效后访问被拒且领域内容保留；投影缺失或 `stale` 时页面降级而非报错；请求路径无对外部身份服务的调用。
- 部署配置层固化身份体系：配置解析拒绝未注册的名称；测试断言同一部署不会因请求头或参数切换身份体系。
- 本地测试只涉当前改动且单次 ≤180 秒；全量交 CI。

## 10. 待讨论事项

1. `local` 模式下 `python-user` 的具体接入形态（同库 / schema、独立服务、前端页面嵌入方式），由 `python-user` 的接入指南给出。
2. 其他平台适配器的名称与注册方式，待首个真实适配器出现后确定。
