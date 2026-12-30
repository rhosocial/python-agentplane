# 领域应用规范（Domain Application Specification）

- 状态：草案（2026-12-17）
- 适用：接入 `rhosocial-agentplane` 平台管理面（`agentplane-console`）的领域应用
- 不适用：只以单机形态运行、不接入管理面的应用（它们仍可遵守本规范，但不强制）
- 配套规范：[领域应用用户体系规范](domain-app-user-system-spec.md)（身份体系选择 `local` / `agentplane`、不可变原则、目录投影与用户数据边界）

## 1. 定位

管理面与领域应用之间只有两条关系：

1. **服务目录**：管理面知道“有这么个应用、它声明了哪些能力与权限、健康与否”。
2. **展示编排**：管理面把应用声明的卡片放进用户的首页；卡片的语义与渲染归应用。

管理面**不代理**领域数据，也不进入用户访问应用时的请求路径。应用必须能在管理面不存在时
独立工作（单机形态是受支持的目标形态，不是降级）。

## 2. 一个领域应用由什么构成

| 组成部分 | 必需 | 作用 | 明确不做 |
|---|---|---|---|
| 身份接入 | 是 | 按 [用户体系规范](domain-app-user-system-spec.md) 选定唯一身份体系（`local` 或 `agentplane`）并接入：本地验签或本地用户体系 | 不自己实现账号体系；不混用两套身份体系 |
| `AppManifest` | 接入管理面时必需 | 声明身份、入口、权限、卡片、健康 | 不含任何机密 |
| 权限目录 | 接入管理面时必需（可空） | 应用能授予的权限/scope 清单 | 不定义角色；角色归管理面 |
| Widget | 可选 | 首页卡片的声明（`summary` / `link`；`embed` 预留） | 不在卡片里返回未转义 HTML |
| Feed | 可选 | 周期性摘要（默认拉取；推送为可选能力） | 不存领域真相到管理面 |
| 健康探针 | 是 | `/livez`（零 I/O）、`/readyz`（一次数据库往返） | 不把第三方可达性算作自身就绪 |
| 目录快照消费者 | 可选 | 需要本地投影时按版本拉取 `DirectorySnapshot` | 不与管理面共享表 |
| 协议面 | 至少一个 | Web / REST / MCP / CLI 各自适配层 | 业务核心不因新增协议而改动 |
| 数据边界 | 是 | 自己的数据库/schema，连接与迁移自己配置；共用数据库时表名带应用前缀 | 不共享表、不跨应用 join/外键；不依赖控制面数据库 |
| 失败降级 | 是 | 管理面不可用时照常工作；卡片失败只影响该卡片 | 不把管理面当作运行前提 |

### 2.1 数据归属与隔离

- **领域应用只负责自己的数据库**：连接参数、schema 与迁移都由应用自己提供；管理面
  （console）与身份应用（user_app）不代建、不代管领域应用的库或表。
- **控制面只负责自己的库**：console 与 user_app 只维护各自拥有的表；领域应用不得假定
  它们会为自己建表或迁表。
- **共用数据库时防命名冲突**：首选每应用独立 PostgreSQL schema；若部署实际共用同一库
  或模式，自有表统一加应用前缀（`<app_id>_*`），不使用无前缀的通用表名。
- **禁止跨领域引用**：不共享表、不建跨应用外键、不做跨域 join；需要身份/组织数据时按
  §4.2 拉取目录快照并投影到自己的 schema，其它领域数据走对方接口。

## 3. `AppManifest`

发布在 `/.well-known/agent-app.json`，无需认证，但**不得包含机密**（服务令牌只保存在
管理面一侧）。

```json
{
  "schema_version": 1,
  "app_id": "ghat",
  "name": "GitHub Actions Tracker",
  "version": "1.0.0-dev1",
  "build": {"revision": "…", "built_at": "…"},
  "owner": {"name": "…", "contact": "…"},
  "source": "https://github.com/rhosocial/python-github-actions-tracker",
  "license": "Apache-2.0",
  "languages": ["en", "zh-CN", "ar", "fr", "ru", "es"],
  "default_language": "en",
  "entry_points": {
    "web": "https://ghat.example.com/",
    "rest": "https://ghat.example.com/api/v1",
    "mcp": "https://ghat.example.com/mcp"
  },
  "health": {"live": "https://ghat.example.com/livez", "ready": "https://ghat.example.com/readyz"},
  "identity": {
    "binding": "token_claims",
    "audience": "ghat",
    "scopes": ["ghat.runs:read", "ghat.repos:write"]
  },
  "permissions": [
    {"name": "ghat.runs:read", "label": {"en": "Read runs", "zh_CN": "读取运行"}}
  ],
  "widgets": [
    {
      "id": "latest-runs",
      "kind": "summary",
      "title": {"en": "Latest runs", "zh_CN": "最近运行"},
      "url": "https://ghat.example.com/internal/widgets/latest-runs",
      "required_permission": "ghat.runs:read",
      "size": "wide",
      "refresh_seconds": 60
    },
    {
      "id": "open-console",
      "kind": "link",
      "title": {"en": "Open tracker", "zh_CN": "打开 tracker"},
      "url": "https://ghat.example.com/"
    }
  ],
  "feeds": [],
  "capabilities": {"directory_snapshot": false}
}
```

规则：

- `app_id` 是稳定标识（小写、`[a-z][a-z0-9_-]*`），决定权限命名空间的前缀。
- 权限名形如 `<app_id>.<resource>:<action>`；应用声明的权限是它**自己能判定**的权限。
- 未知字段忽略；未知 `kind` 的 widget 跳过并在管理面标注，不报整页错误。
- `schema_version` 变化才需要管理面发版；新增字段不算。
- `source` 是公开仓库地址（私有应用可省略）；`license` 用 SPDX 标识符（如 `Apache-2.0`），
  无法确定时写 `NOASSERTION`。

### 3.1 版本号的兼容解析

不同语言的 semver 实现有细微差异（前导 `v`、PEP 440 的 `dev`/`a`/`post`、构建元数据），
管理面按一套**宽容归一化**解析，应用不必猜消费方用哪种规则：

| 输入（应用可能给出） | 归一化后 | 说明 |
|---|---|---|
| `v1.2.3` | `1.2.3` | 去掉前导 `v`/`V` |
| `1.0.0.dev1` | `1.0.0-dev1` | PEP 440 开发版 → semver 预发布 |
| `1.0.0a1` / `1.0.0b1` / `1.0.0rc1` | `1.0.0-a1` / `-b1` / `-rc1` | 同上 |
| `1.0.0.post1` | `1.0.0+post1` | 后发布版 → 构建元数据 |
| `1.2` | 无效 | 三段式是下限，缺段即无效 |

- 预发布低于同号正式版；数字型预发布标识按数值比较，字母型按 ASCII 比较；构建元数据不参与排序。
- 归一化失败的 manifest 记为 `invalid`，管理面不渲染其卡片，但保留最后一份有效缓存。

### 3.2 语言与区域

- `languages` 用 BCP 47 规范大小写（`zh-CN`、`ar`、`fr`、`ru`、`es`），`en` 为源语言；
  目录拼写里的下划线（`zh_CN`）会被归一化为 `zh-CN`。
- **第一方应用**必须支持联合国六种工作语言（`en`/`zh-CN`/`ar`/`fr`/`ru`/`es`）；
  **第三方应用**若声明 `widgets`，至少要支持 `en`，其余按实际能力声明。
- 声明了 RTL 语言（`ar`、`fa`、`he`、`ur`）即视为 RTL 交互达标：页面的 `dir`、
  逻辑属性布局、镜像图标由应用自己负责，管理面按声明信任。
- **协商**：管理面在拉取 widget/feed 时发送 `Accept-Language: <console 语言>, en;q=0.8`；
  应用必须在自己声明的语言里回答，并在响应头带 `Content-Language`。管理面发现回答的
  语言不在 `languages` 里时，标记该卡片“语言未按声明提供”，而不是静默接受。
- 管理面自己的页面始终按其 UI 语言渲染；它不把应用返回的文本再翻译一次。

### 3.3 `app_id` 的唯一性与生命周期

- **`app_id` 是初始化配置项，允许自定义**：应用在初始化配置时由用户选定，只需满足格式
  约束（`[a-z][a-z0-9_-]*`）。不需要全局预分配，也不强制组织前缀或反向域名（`.` 已是
  `<app_id>.<resource>` 的分隔符，不得出现在 `app_id` 中）。
- **唯一性只在登记范围内要求**：管理面只在自身登记表中检查唯一性；多个管理面互不感知，
  同一应用可以被多个管理面分别登记。跨部署的全局唯一性靠应用侧自律，不是技术强制。
- **登记后不再修改**：`app_id` 是应用记录标识，也是权限命名空间 `<app_id>.<resource>:<action>`
  的前缀。更改它等同更换应用身份：旧的角色授权、审计与登记记录不会自动迁移，相关权限
  需要重新配置。初始化与配对提示应明确告知这一点。
- **不随版本/部署变化**：同一应用的多个实例、多台机器、ipvlan 或负载均衡部署共享同一
  `app_id` 与公开入口；不同环境（prod/staging）若由同一个管理面管理，应使用不同 `app_id`
  （如 `ghat-staging`）。
- **冲突处理归管理面**：
  - 同一 `app_id`、同一公开 base URL：视为同一应用重新配对/更新，幂等更新描述信息；
  - 同一 `app_id`、不同 base URL：报冲突，不静默覆盖；由管理员取消，或明确确认替换旧登记；
  - 应用改名后是“新应用”，旧登记由管理员清理；权限目录变化时标记待处理的权限，
    不自动删除已有角色授权。

## 4. 与管理面的交互

### 4.1 发现与刷新

- 运维在管理面登记 `app_id` + `base_url` + 服务令牌；管理面从 `base_url` 拉取 manifest。
- 默认**拉取**：manifest、widget、feed 都在管理面需要时按需拉取，按 ETag/版本缓存。
  管理面不做后台轮询；应用不需要知道管理面的地址。
- 推送只用于“周期性摘要”这类管理面不必实时拉取的内容：应用以服务令牌向
  `/internal/feeds` 推送（幂等键 + outbox 重试），管理面不可用时应用照常工作。

### 4.2 身份与授权

两种绑定，应用在 manifest 里声明：

| 模式 | 管理面做什么 | 应用做什么 |
|---|---|---|
| `token_claims`（默认） | 管理角色→权限，Keycloak 在签发时写入 claim | 本地验签，按 claim 判定 |
| `directory_snapshot` | 暴露版本化快照（全量/增量/墓碑） | 拉取并本地投影，标记 `stale` |

- 授权变更在**下一次签发**或**下一次快照**时生效；管理面不做推送式 RPC。
- 应用对自己的每个接口再判定一次；不信任“来自管理面”的请求本身。
- 机器客户端用 `client_credentials` + 窄 scope；client 由管理面的身份适配器开通。
- 本节只描述接入管理面后的 `agentplane` 身份体系（目录快照投影属于其中的可选能力）；身份体系的选择与不可变性见 [领域应用用户体系规范](domain-app-user-system-spec.md)。

### 4.3 卡片（Widget）

- `summary`：应用返回结构化数据，管理面用通用组件渲染。

  ```json
  {"title": "…", "items": [
    {"label": "…", "detail": "…", "severity": "info|warn|error",
     "at": "2026-12-17T09:18:45Z", "href": "…"}
  ]}
  ```

  文本由应用按请求的语言本地化；管理面只负责排版与转义。

- `link`：标题 + 深链，仅导航。
- `embed`（**首版不启用**）：预留为沙箱 iframe；启用时管理面按 manifest 配置 CSP
  `frame-src` 白名单，并依赖浏览器同源隔离。
- 无权访问的卡片按 `required_permission` 过滤；单个卡片失败只显示该卡片的错误态。

### 4.4 Feed

- 条目形状：`{source, id, title, summary, severity, at, href}`，不携带领域正文以外的解释。
- 拉取：`url` 返回最近条目（支持 `since`）。
- 推送（可选）：`POST /internal/feeds`，服务令牌 + `X-Idempotency-Key` + outbox。
- 管理面只存条目与链接；用户点开后回到应用。

## 5. 安全规则

### 5.1 HTML 与脚本

- 模板默认自动转义（Jinja 的 `autoescape` 保持开启）；**禁止**对领域数据使用
  `|safe` / `Markup` / 手工拼接 HTML。
- 卡片返回**数据**，不返回 HTML；管理面用 DOM API/文本节点渲染，不用 `innerHTML`
  承载跨应用内容。
- 同源服务端渲染的片段（如刷新一个列表区域）可以用 `innerHTML`，但只允许来自
  本应用自己的、已转义的服务端渲染结果。
- 不引入内联脚本；脚本以静态文件提供，受 CSP 约束。

### 5.2 浏览器边界

- 每个应用是独立源；管理面不把应用的 HTML 注入自己的文档树。
- 将来启用 `embed` 时：iframe `sandbox`（至少 `allow-scripts allow-same-origin` 二选一
  需评审）、`frame-ancestors` 限定管理面来源、独立源优先。
- 管理面 CSP 基线：`default-src 'self'`，按需为静态资源、卡片来源开口。

### 5.3 服务间

- 服务令牌只保存在管理面一侧；manifest 不含令牌、密钥、内部地址的机密部分。
- 拉取/推送都设超时与并发上限；失败不阻塞首页其它卡片。
- 应用对管理面的请求做来源认证（服务令牌）与权限校验（该服务能读什么）。

### 5.4 主题

主题分三种情况，不能用一个要求覆盖：

1. **管理面渲染的 `summary`/`link` 卡片**：样式完全归管理面，应用只给数据。
2. **跳转出去的应用页面**：跨源无法强制样式。统一只能靠**共享设计系统**
   `rhosocial-webui`（设计 token + 基础组件），第一方应用与管理面都用它。
3. **`embed`（预留）**：启用时用 `postMessage` 做主题握手——管理面发送
   `{type: "agentplane:theme", colorScheme, tokens}`，应用自行应用；跨源 iframe 之间
   不存在别的样式通道。所有页面同时尊重 `prefers-color-scheme`。

## 6. 验证

- **Manifest 校验**：JSON Schema + 语义检查（`app_id`、semver 归一化、`license`、
  `languages`/`default_language` 一致、权限前缀、必填字段、URL 协议）。校验失败的
  应用在管理面标记为 `invalid`，不渲染其卡片；未知 widget `kind` 不算校验失败。
- **Conformance 测试**：框架提供一套用例（manifest 必需字段、健康探针语义、卡片形状、
  feed 幂等），应用可引入。
- **Guard**：领域应用仓库引入框架的 guard 后，自动检查“四端同构”“无共享表”
  “适配层不碰持久化”等既有规则。

## 7. 版本与兼容

- `schema_version` 是整数；新增字段向后兼容，管理面忽略未知字段。
- 删除/改名字段必须升 `schema_version`，管理面按旧版本继续读取一轮再停止。
- 单机形态不读取 manifest，因此 manifest 的演进不影响独立部署。
