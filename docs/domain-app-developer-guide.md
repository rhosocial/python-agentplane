# 领域应用开发指南：standalone / console 与 agentplane 能力

- 状态：草案（2026-12-26）
- 读者：领域应用的开发者与部署者
- 规范契约：[领域应用规范](domain-app-spec.md)、[领域应用用户体系规范](domain-app-user-system-spec.md)
- 本文定位：把两份规范落到“怎么写、怎么选、哪些能力由 agentplane 提供、哪些坑必须避开”

---

## 1. 两种身份模式：standalone 与 console

部署配置里的取值是 `local` 与 `agentplane`；本文用“standalone / console”指代它们的运行形态。

### 1.1 一张表看清区别

| 维度 | standalone（`local`） | console（`agentplane`） |
|---|---|---|
| 身份来源 | 应用自己（经 `python-user`）的本地身份库 | Keycloak 签发 JWT；agentplane 安全核本地 JWKS 验签 |
| 人类登录 | 用户名 + 密码表单（`LocalLoginSurface`），host-only 签名会话 cookie | OIDC 授权码（user_app / console），父域 `RHOSOCIAL_ACCESS` cookie |
| REST / MCP 凭据 | 不透明本地令牌，库中只存 SHA-256 摘要 | 短期 JWT；`aud`、`issuer`、`resource` 逐字校验 |
| 会话撤销 | `session_epoch`：改密码 / 停用即让旧 cookie 失效 | Keycloak 会话 + 短 token；停用由目录/Keycloak 决定 |
| PRM（RFC 9728） | **404**：没有可发现的发行者 | **200**：`authorization_servers` 指向 Keycloak |
| 用户/组织数据 | 应用自己的 schema（`users` / `user_infos` / `password_auths` / `local_tokens`） | console / user_app 持有；应用**不建用户表**，只存不透明主体键 |
| 角色与权限 | 单用户部署通常一套 scope；可选本地 RBAC | console / RBAC → 映射为令牌 scope；应用不解释角色表 |
| 跨应用 SSO | 无；每个 origin 自己的 cookie | 有；父域 cookie + Keycloak 会话 |
| 典型场景 | 单机、离线、边缘、个人工具、本地开发 | 组织内多用户、公开服务、需要统一登录与目录 |
| 运维成本 | 一个 CLI 建号即可；无外部依赖 | Keycloak realm/client、user_app、console、证书与 DNS |
| 多实例 | 无节点内会话；cookie + 每次重读账号行 | 无节点内状态；JWT 本地验签 |
| 适用规模 | 1 人（或极小的固定账号集合） | 多用户、组织、需要停用/审计/角色 |

### 1.2 怎么选

按下面的顺序问，先命中的就是答案：

1. **是否需要“组织级”的统一登录、用户停用、角色/目录、跨应用 SSO？**
   需要 → console；不需要 → 继续。
2. **是否要暴露到公网给多人使用？**
   是 → 通常 console；只给一个人/一台机器 → standalone。
3. **能否接受外部依赖（Keycloak、user_app、console、证书、DNS）？**
   不能（离线/边缘/单机）→ standalone；能 → console。
4. **是否要和其它应用共享同一批用户身份？**
   要 → console；不要 → standalone。

不要为了“以后可能多用户”提前选 console；模式在部署时固定，切换等于新部署 + 数据迁移，不属于应用功能。

### 1.3 两种模式都必须遵守的规范

来自 `domain-app-user-system-spec.md`，这里只列开发者最容易违反的：

1. **一个部署有且仅有一个身份体系**，部署时选定，**请求路径不得嗅探/切换/回退**。
2. **两套人类登录不得同时开启**（本地密码登录与 console 登录互斥）。
3. **身份永远不是输入**：Action / MCP tool / REST / Web / CLI 的字段里不得出现 `user_id`、`owner`、`subject`、`tenant_id`；身份由适配层从凭据解析进 `ActionContext`。
4. **不共享身份表、不跨域 join、不建指向身份库的外键**；需要目录数据时用投影或对方接口。
5. **领域归属键是 `(issuer, kind, subject)`**，三列存储、精确比较，不拼接、不摘要、不折叠大小写。
6. **停用/删除用户不级联删除领域内容**；归属转移是应用自己的显式流程。
7. **凭据与秘密不过 MCP 通道**：PAT、密码、token 只能由用户在页面上输入，工具的入参/出参不得携带。
8. **schema 是 greenfield**：没有迁移历史，不提供升级路径；结构变更 = 重建 schema。
9. **同一份代码支持两种模式**：差异只在启动装配与适配器；业务核心不按模式分支。

### 1.4 实现清单

**共同**

- 设置只在一个 settings 模块读取环境变量；部署值必须显式提供，不写默认。
- 身份只在适配层解析，业务只收 `Principal` / `ActionContext`。
- 错误语义统一：`unauthenticated` / `forbidden` / `principal_disabled`。
- `/livez` 零 I/O；`/readyz` 一次数据库往返；两者都不进身份凭证。
- 同一 `ActionSpec` 生成 REST / MCP / Web / CLI；协议适配层只做翻译。

**standalone**

- 挂 `rhosocial.user.identity.web.LocalLoginSurface`（同进程、同 origin、host-only cookie）。
- 会话 cookie 只带 `sub`、`issued_at`、`expires_at`、`session_epoch`；每次请求重读账号行。
- REST/MCP 用 `AsyncLocalTokenVerifier`（摘要查 `local_tokens`，校验过期/撤销/账号状态）。
- PRM 回答 404；401 挑战不带 `resource_metadata`。
- 账号由 CLI 创建（`rar-user user create --password`），不开放注册。
- 身份表建在应用自己的 schema；`create_all` 带 schema 限定。

**console**

- 本地 JWKS 验签（`AsyncKeycloakResolver` / `AsyncJwksCache`），请求路径不回源发行者。
- 校验 `issuer`、`audience`、`resource`；`aud` 逐字相等。
- Web 面读 `RHOSOCIAL_ACCESS`（父域 cookie），每次请求重新验签。
- PRM 200，指向 Keycloak；401 带 `WWW-Authenticate: Bearer resource_metadata=...`。
- 不建用户/角色/群组表；需要显示名时用目录快照投影（可 `stale`、可降级）。

---

## 2. agentplane 提供什么

### 2.1 四端一体

同一 `ActionSpec` 生成 REST 路由、MCP tool、Web 入口与 CLI 子命令；适配层只负责
协议 ↔ V、凭证提取、错误码映射。新增协议只加适配层，业务核心零改动。

### 2.2 安全核

- 身份：`Principal`（`issuer` / `subject` / `kind` / `scopes`）；JWT 本地验签、JWKS
  缓存（single-flight、`kid` miss 单次刷新）。
- 授权：请求级 scope（action → scope 的词表）+ 领域 ACL（应用自有）。
- 错误：`unauthenticated` / `forbidden` / `step_up_required` 等语义错误，由各 adapter
  映射成 401/403/重定向。

### 2.3 PRM 与 MCP 元数据

`agentplane` 模式发布 RFC 9728 文档；`local` 模式回答 404。MCP 客户端据此发现发行者，
不需要在客户端写死 Keycloak 地址。

### 2.4 探针与清单

- `/livez`：进程与事件循环；零 I/O。
- `/readyz`：一次数据库往返；失败只摘流。
- `AppManifest`：应用暴露面与权限词表；console 由此装配。

### 2.5 目录快照投影（可选）

console 的快照 → 应用自己的 schema（只读缓存、可 `stale`、不建外键、不作为权限唯一
依据）。只在需要显示名/邮箱/群组时启用；不启用就不要声明 `directory_snapshot`。

### 2.6 入参模型：MCP 参数模型严格跟随已发布的 `inputSchema`

`ActionSpec.input` 的 `protocol_schema()` 是**唯一事实来源**：四端都从它生成自己的入口，
校验只发生在应用的 `Input` 模型里。MCP 侧还多一个给 SDK 用的动态参数模型
（`shell/mcp/async_.py::_args_model`），它**只做投影、不做校验**：把已发布 schema 里的一个
属性翻译成 Python 类型，让 SDK 在动作运行之前挡住形状不对的值。投影与校验的分工是纪律，
不是实现细节——参数模型比 `Input` 更严，已发布的参数就可能有合规取值；比 `Input` 更宽
才是允许的（真正拒绝由 `Input` 说话），但**绝不转换类型**。

支持并会解析的形状（含嵌套对象）：

| schema 构造 | 参数模型接受的值 |
|---|---|
| `{"$ref": "#/$defs/Name"}` | 按同一份 schema 的 `$defs` 解析；解析不到即拒绝挂载 |
| `anyOf` / `oneOf`（可判别与不可判别一样对待） | 各分支的并集；`{"type": "null"}` 分支成为 `None` |
| `allOf`（各分支都是对象 schema） | 对象 |
| `{"type": "array", "items": {...}}`（含对象数组） | `list[...]` |
| `{"type": "object", ...}`、`additionalProperties` | `dict[str, Any]`：任何 JSON 对象 |
| `enum` / `const` | `Literal[...]`：只有这些值 |
| `{}`（没有任何约束） | `Any` |

对象一律投影成 `dict[str, Any]`，不另造嵌套 Pydantic 模型：`"$defs"` 里的 `properties`、
`required`、`additionalProperties` 是 `Input` 的事，参数模型只要"这是个对象"就够。这样
对象型入参原样到达 `Input`，也**没有 JSON 字符串走私**——对象分支收到字符串仍然不合法
（SDK 自己为桌面客户端做的宽容解析另说，那不是本框架的规则）。

**无法表达的形状在挂载时被拒绝**：`$ref` 指向不存在或非本地的定义、引用成环、`not` /
`if` / `then` / `else` / `dependentSchemas`、分支不是对象 schema 的 `allOf`、draft-04 的
元组 `items`、空的 `enum` / 空 `type` 列表、`enum` 里不能当 `Literal` 的值、未知的
JSON `type`。拒绝抛 `ConfigurationError`（`validation` 族，code `configuration_error`），
消息点名**工具名、字段名与出错的子 schema**，`details` 里是 `tool` / `field` / `subschema`。
宁可拒绝发布，也不"猜"一个 schema 没有承诺的类型——把 `$ref` 猜成 `str` 正是让对象参数
在 MCP 上没有任何合规取值的那种缺陷。

另外两端检查过，差异不是缺陷：

- **REST**：请求体按 JSON 解析后原样交给 `Input` 模型，嵌套对象天然可用；REST 没有从
  schema 生成的第二套类型。
- **CLI**：`--<field>` 一律是文本选项，标量按 `integer` / `number` / `boolean` 转换，
  数组与嵌套对象**没有命令行形状**——在那里传一个 JSON 字面量就是字符串，会被 `Input`
  模型按对象字段拒绝。这是**文档化的 CLI 缺口**：嵌套对象从 REST / MCP 进得来，从命令行
  进不来；不用"把 JSON 当字符串塞进去"来掩盖。

---

## 3. 委托链接（Delegated Action Link）

这是 agentplane 的框架能力：**让浏览器在一次性页面上完成一个动作，MCP/REST 通道
永远不接触机密**。

### 3.1 适用动作

- `update_pat`：轮换已有 GitHub PAT（一次性）。
- `add_pat`：新建用户自有 PAT（一次性）。
- `manage_repos`：注册/移除仓库（`session_window`，限时、可多次）。

### 3.2 生命周期

1. `delegated_request`（MCP）签发链接：绑定 `purpose`、`subject`、`reason_codes`、
   可选字段（如 `credential_name` 预填别名）；TTL 由用途决定（PAT 用途 900 秒，`session_window` 300 秒）。
2. `delegated_purposes`（只读）先回答词表：每个 purpose 的 code、label、risk、
   基数、`reason_version`。**不要背词表**，每次读。
3. 用户打开链接 → 登录（`GHAT_LOGIN_URL`，`next` 指回链接）→ 页面提交。
4. `delegated_wait` 等到终态（completed / declined / cancelled / expired），
   失败也带 `error_code` / `error_message`。
5. 审计与执行次数由 store 记录；重复提交只读终态，不重复决定/执行。

### 3.3 安全模型（不是“只有 CSRF”）

一次提交同时受以下控制，缺一不可：

| 控制 | 作用 | 失效后果 |
|---|---|---|
| 链接 token（URL） | 一次性能力、purpose 绑定、subject 绑定 | 没有链接无法发起 |
| 浏览器会话 cookie | **每次请求重新认证**：console 用 `RHOSOCIAL_ACCESS`（Keycloak JWT，本地 JWKS）；standalone 用签名会话 + `session_epoch` | 匿名 → 303 登录；失效 → 拒绝 |
| subject 匹配 | `link.subject == principal.subject`；目标 Action 的 `user` 取自链接，不取表单 | 别人的链接无法兑换 |
| CSRF 双提交 | 页面签发 cookie + 表单/请求头同值；在兑换前校验 | 403，且不消耗链接 |
| step-up（可选） | `auth_time` 在窗口内、可选 `acr`（PAT 换发等敏感动作） | 403 + `redirect`（JSON）/ 303（HTML），决定不落库 |
| 一次性兑换 / `max_uses` | `once` 首次 POST 即消费；`session_window` 每次 claim 一次 use | 重放只读终态，不重复执行 |

要点：

- **CSRF 不是认证**，它只证明请求来自能读到 CSRF cookie 的同源页面；会话 cookie 才是
  认证。
- **链接不是权限本身**：`session_window` 的每次提交都要求本人登录、CSRF 与权限判定；
  `once` 链接同样要求会话与 subject 匹配。
- **机密不进 MCP**：PAT 只在页面上输入；链接字段只带别名等非秘密。
- **页面提交是 AJAX 也不改变检查顺序**：`Accept: application/json` 只改变响应格式；
  服务端仍然先认证、再校验链接、CSRF、step-up，最后才执行。

### 3.4 MCP URL elicitation

客户端支持 URL 模式时，服务端把链接作为 `elicitation/create` 发给宿主；宿主展示链接，
用户选择 accept / decline / cancel。**这个回答只表示“是否打开”，不是批准**；决定仍
来自页面与 `delegated_wait`。

无回程通道的传输（默认 stateless Streamable HTTP）没有 elicitation，工具直接把 URL
放在结果里。两条路径都不改变业务状态。若客户端“声明了但没呈现”（例如 OpenCode 的
UI 只显示“等待你的回答”），服务端会一直等；部署应保持 `GHAT_MCP_BACKCHANNEL` 关闭，
让工具直接返回 URL，直到客户端修复。

### 3.5 落地坑（来自 github-actions-tracker 的实测）

1. **`add_pat` 登记后必须探测能力**：用户自有凭据不经过 `credential pat refresh` 时
   `can_write_actions` 未知/false，`can_trigger` 也是 false。已在 tracker 的
   `AddPat` 动作中补上“用该用户首个已登记仓库探测”；探测失败不阻断添加，但能力保持
   unknown，**不要假设有写权限**。
2. **能力是 repository-scoped**：一次探测不能代表所有仓库；单仓 PAT 会被错误报告为
   全组织可触发。正确模型是 `(credential, repository)` 维度的缓存/探测。
3. **跨面 URL**：MCP 与 REST 分主机名时，`public_url` 是 MCP 主机；提示“去哪里加仓库”
   必须用 REST 面的地址（`GHAT_REST_PUBLIC_URL`），否则用户被送到 404/401。
4. **PAT 用途 TTL 已放宽到 900 秒**；`session_window` 仍为 300 秒。登录 + 创建/粘贴 PAT 的人工流程不再被五分钟卡住；过期后重新签发即可。
5. **不要把链接当权限**：链接只描述动作与 subject；权限判定仍走会话与 scope/ACL。
6. **不要让表单选择目标/操作**：`manage_repos` 的 operation/repository 由链接决定，
   页面只提交“决定”；表单里出现可改目标/操作的字段就是二义性。

---

## 4. 拒绝（refusal）：同一份对象，三种投影

应用只需要声明"这是什么错"，各端把它翻译成自己协议的形状。同一个对象
（`rhosocial.agentplane.Refusal`）出现在 REST 状态码、MCP 结果与 CLI 退出码里：

```json
{
  "code": "plan_hash_mismatch",
  "family": "conflict",
  "message": "the plan changed",
  "details": {"plan_hash": "abc", "changed": ["notes.title"]}
}
```

### 4.1 family 由错误类决定，不由 code 字符串决定

| family | 含义 | REST | MCP | CLI 退出码 |
|---|---|---|---|---|
| `validation` | 调用方给的输入/声明不成立 | 422（`payload_too_large` 413） | `isError` + 载荷 | 2 |
| `unauthenticated` | 没带可用的身份 | 401 + 挑战 | 401 + 挑战（无 body） | 3 |
| `unauthorized` | 身份已知但没这个权限/scope | 403 | 403 + 载荷 | 3 |
| `not_found` | 对象或工具不存在 | 404 | `unknown_tool` / -32602 | 4 |
| `conflict` | 与当前状态冲突（含已存在） | 409 | `isError` + 载荷 | 5 |
| `unavailable` | 现在答不了，重试可能有用 | 429 / 408 / 503 | `isError` + 载荷 | 6（限流，按类）／7 |
| `internal` | 框架或应用自身出错 | 500 | 崩溃文本（不暴露细节） | 1 |

**应用自定义 code 不需要登记**：`plan_hash_mismatch` 只要继承 `StateConflict`，就自动
落在 `conflict`，CLI 退出 5、REST 409、MCP 报同族。反过来，继承 `AgentplaneError`
直接、没落在任何具体族的 code 属于 `internal`（退出 1）——这正是"确实是崩溃"的意思，
不要用它来表达可处理的拒绝。

**"是不是限流"由类回答，不由 code 字符串回答**：凡是 `RateLimited` 的实例（含应用自己的
子类），无论它给自己的 code 起什么名字，REST 都是 429、MCP 的 family 都是 `unavailable`、
CLI 都是 6。应用只要**继承限流基类、保留自己的 code**，按 6 分支"退避重试"的脚本语义就
不会丢：

```python
class QuotaExceeded(RateLimited):   # REST 429、MCP family=unavailable、CLI exit 6
    code = "quota_exceeded"         # 应用自己的词，不影响重试语义
```

反过来，`ServiceUnavailable` 的子类（哪怕换了 code）是 503 / 7——只有"限流"这一个区分
需要按类给出，因为 family 把两者放在同一个 `unavailable` 里。

### 4.2 MCP

- **工具拒绝**：`isError: true` 的结果，`structuredContent` 是上面那个对象，`content`
  是一行人类可读文本（`code: message`）。不是 JSON-RPC 异常：客户端库会把它当成
  "工具坏了"，而 `isError` 是"这次调用被拒绝，可以读原因并改正"。**拒绝不改变协议层。**
- **SDK 自己给出的两条拒绝也已经结构化**：未知工具名得到 `unknown_tool` / `not_found`；
  参数与 `inputSchema` 不符得到 `validation_error` / `validation`，`details.fields` 只列
  字段名，不带被拒绝的值。
- **资源读取**只有 JSON-RPC 错误通道，拒绝放在 `error.data`（`not_found` → -32602，
  其余 → -32603），内容与工具载荷同一份。
- **HTTP 403**（缺 scope / 未知工具）的 body 同时有两套字段：OAuth 的
  `error` / `error_description`，以及 `code` / `family` / `details`。
- **HTTP 401** 只有 `WWW-Authenticate` 挑战、没有 body：客户端要靠它发现发行者，
  这条不能承载载荷；它的语义是 `unauthenticated`。

### 4.3 details 的纪律（框架强制）

`details` 是**声明**出来的，不是抓来的：

1. 只携带错误实例构造时给出的键；可用 `declared_details = frozenset({...})` 在错误类上
   声明白名单，超出的键不会离开进程。
2. 一律做有界化：字符串 256 字符、最多 16 个键、序列最多 16 项、嵌套 2 层。
3. 非 JSON 基本值（驱动对象、异常、连接）**直接丢弃，不做 `str()`**——驱动的报错原文
   属于日志，不属于调用方。
4. 因此：**不要把 URL 写进句子里**。需要给模型/脚本的东西（任务页地址、配置页地址、
   plan 哈希、变更的语义名）放进 `details`，由各端结构化输出；句子只留一句人话。

### 4.4 CLI

- 退出码规则，从具体到一般三级：**类规则**优先（`RateLimited` 的实例，含应用自己的
  子类，无论 code 叫什么，一律 6）；再查**已发布的确切 code**（`rate_limited` 仍是 6、
  `service_unavailable` 仍是 7，已部署脚本看到的数字不动）；其余按 family 上表。
  **类规则与 code 覆盖不一致时，类规则胜出**——应用给自己的限流 code 也无法把 6 变成 7。
  **未知 code 不会因为框架不认识就落回 1**——只有 `internal` 才是 1。
- `--json` 输出 `{"error": {"code": .., "family": .., "message": .., "details": {..}}}`，
  与 MCP 的 `structuredContent` 同构；退出码与 JSON 里的 family 出自同一次判定。
  限流的 `retry_after` 与 `details` **并列**，不塞进 `details`（REST 另加 `Retry-After` 头）。
- 不带 `--json` 时输出一行 `code: message`（`argparse` 的用法错误仍是 2，与 `validation` 同族）。

---

## 5. 组合建议

- **单用户/单机**：standalone + `python-user` 的 `LocalLoginSurface`，REST/MCP 用本地
  不透明令牌；PRM 404；不接 Keycloak。
- **组织/多用户**：console + Keycloak + user_app + console；应用只做 JWKS 验签、
  scope 校验与 PRM 200，不自建用户表。
- **同一代码库**：两种模式都实现；模式只在装配层选择，业务核心只认 `Principal`。
- **敏感动作**（换 PAT、改关键配置）：一律走委托链接 + step-up，不走 MCP 参数。

## 6. 参考

- `python-agentplane/docs/domain-app-spec.md` — 应用规范、manifest、权限词表。
- `python-agentplane/docs/domain-app-user-system-spec.md` — 身份体系契约、`Principal`、
  领域归属键、目录投影。
- `python-agentplane/src/rhosocial/agentplane/security/delegated/` — 链接 store、
  usage、subject binding、session window。
- `python-agentplane/src/rhosocial/agentplane/shell/web/pages/async_.py` — 页面、
  CSRF、step-up、JSON 契约。
- `python-agentplane/src/rhosocial/agentplane/shell/mcp/async_.py` — URL elicitation
  能力判定（`supports_url` 需要回程通道）。
- `python-agentplane/src/rhosocial/agentplane/shell/mcp/refusals.py` — 拒绝的 MCP 投影
  （`isError` + `structuredContent`、资源读取的 `error.data`）。
- `python-agentplane/src/rhosocial/agentplane/shell/cli/common.py` — family → 退出码表
  与 `--json` 错误对象。
- `python-agentplane/src/rhosocial/agentplane/errors.py` — `ErrorFamily` / `Refusal`。
- `python-agentplane/src/rhosocial/agentplane/inputs.py` — `SchemaProjection`：把已发布的
  JSON Schema 投影成各端构建的类型（`$ref` / 并集 / 数组 / enum / 对象），无法表达的形状
  由 `SchemaProjectionError` 拒绝。
- `python-github-actions-tracker/src/rhosocial/github_actions_tracker/agentplane_app.py` —
  真实的 `add_pat` / `update_pat` / `manage_repos` 落地。
