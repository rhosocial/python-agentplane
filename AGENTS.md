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

## 架构原则

1. **框架不为先，收割为先**：API 从真实实例截面收集（2026-11-06 修订：收割
   依据 = github-actions-tracker 的已验证截面 + API 冻结面纪律；email-tracker
   暂缓，恢复后作为 v0.x 增量来源）。不做凭空设计。
2. **模式名即契约**：`Service`（能力封装）· `M`（models 叶子）· `V`（协议无关
   返回）· `C`（controllers 流程，唯一写 ORM 处）· `App`（adapters/*/app.py +
   container.py 装配）。分层只允许向下调用。
3. **四端一体**：MCP / REST / Web / CLI 四个 Shell 同构装配；认证授权是**框架核**
   的横切能力（JWT/JWKS、scope），四端共享同一身份语义——这是从
   `python-mcpserver` 吸收后的最大架构收益。
4. **Keycloak 是不可替代的发行者**：唯一 OAuth 2.1 / OIDC 授权服务器（本地 Docker
   部署，取代已封存的 python-authserver 自研计划，决议见 plan
   `idp-adoption-keycloak.md`）；agentplane 属资源服务器框架，本地验证(JWKS)、
   请求路径不回源发行者、`aud` 逐字相等的接轴纪律不变。
5. **结构性约束先行于功能**：MCP 通道 schema 无凭据/敏感级数据字段；委托确认链接
   （Delegated Action Link：短 TTL + jti 单次兑换 + purpose 绑定 + 兑换后校验
   TOTP/WebAuthn）是框架特性，不是应用私货。
6. **扩展点是模块**：`StorageModule` / `ProviderModule` / `FrontendModule` 由
   应用注册，框架不写死任何域实现。
7. **守护测试随框架分发**：模式的硬规则（禁 UoW、适配层禁 import models、流程
   只写一份、输出有界）做成 conftest 基元，应用项目发引入即自动受约束。

## 吸收计划（python-mcpserver）

看板见 `python-email-tracker/.claude/plan/2026-11-06/mcpserver-absorption.md`：
三段式（不变期 → 抽取期 → 替换期），tracker / schedule / contact 逐仓迁移，
mcpserver 冻结最后 1.0 版本、只收 bugfix、置顶弃用指引。

## 发行者（Keycloak）

平台唯一授权服务器为 **Keycloak**（本地 Docker 部署；自研 python-authserver
已封存）。claims 契约（realm/aud/scope 命名/算法钉定/2FA 默认）见 plan
`idp-adoption-keycloak.md` §3 —— 它先于框架代码存在，是 `security/` 的输入。
`FixedTokenIdentity`（v0）与将来 `KeycloakIdentity` 同实现一个
`IdentityProvider` 接口，切换不触碰四端。

## 代码规范

沿用组织约定（与姊妹项目一致）：

1. 文件头注释：`# src/rhosocial/agentplane/xxx.py`
2. 行宽 100 字符；类型注解 3.10+；LF 结尾（`.gitattributes` 已强制）
3. Sync/Async 对称：模型层成对提供 X / AsyncX，服务层端到端异步
4. 本地测试只涉当前改动，单次 ≤180 秒；全量交给远程 CI

## 目录结构（规划，抽取期定稿）

```
src/rhosocial/agentplane/
├── shell/           # 四端 Shell：mcp / rest / web / cli 的 App 基类与装配
├── core/            # 组合根模板、settings、生命周期（init/upgrade）、探针规范
├── security/        # 认证授权核：JWT/JWKS 验证、scope 策略、委托确认链接
├── modules/         # 扩展点协议：StorageModule / ProviderModule / FrontendModule
├── views.py         # 协议无关返回数据的公共助手（V 层工具）
└── guard/           # 架构守护测试基元（conftest 可引入）
```

## 状态与触发条件（2026-11-06 修订）

身份线先行（vistart 拍板，email-tracker 暂缓）：

- [x] **K0**：Keycloak 基线（compose + realm 骨架，claims 契约落地；2026-11-06
      实测通过，验收记录见 `deploy/keycloak/README.md`）
- [ ] **A0/A1**：agentplane v0 内核 —— 收割依据改为 tracker 已验证截面 +
      API 冻结面纪律（原 email-tracker 触发条款废止）
- [ ] **U1/U2**：python-user 应用形态（REST+CLI → Web）—— 应用侧方案与
      细节存 python-user 仓 `.claude/plan/2026-11-06/`
      （python-user-boundary.md / app-implementation-plan.md）；
      框架侧义务见 `identity-line-implementation-plan.md`
- [ ] **A2**：shell/mcp + KeycloakIdentity + provisioning（含吸收
      python-mcpserver 最后 1.0 源码）
- [ ]（不阻塞身份线）github-actions-tracker 迁移到框架 = 框架验收；迁移后
      观察期宣布 mcpserver 弃用归档
- [ ] email-tracker 恢复时：偏离点继续入 deviation-log，作为 v0.x 增量收割
