# Keycloak 基线（K0）

平台唯一 OAuth 2.1 / OIDC 发行者。决议与 claims 契约见
`.claude/plan/2026-11-06/idp-adoption-keycloak.md`（本目录是 §4 部署基线的落地）。

设计原则：**配置即代码**——realm/clients/scopes 全部由 `realm-rhosocial.json`
定义，`docker compose up` 即可重放到全新环境；禁止只在控制台手工配置。

## 启动

```bash
# 1) 准备凭据（.env 已被 .gitignore 忽略，不会入库）
cp .env.example .env   # 然后改掉 bootstrap admin 的 change-me-now
                       # （DB 段默认即 postgres_exts_18 场景值，无需改）

# 2) 确保后端数据库存在（已建好，2026-11-06；幂等重建如下）
#    在 db-dev-1-n.rho.im:17689 上执行：
#    CREATE DATABASE "keycloak" ENCODING 'UTF8' TEMPLATE template0;  -- 若已存在则跳过

# 3) 启动（导入 rhosocial realm）
docker compose up -d
```

容器内绑回环地址（`127.0.0.1:8080`），本地明文 http 仅限开发使用；
生产部署固定 hostname + TLS（`KC_HOSTNAME` + 反向代理 TLS），另行建模。

> 注意：`docker pull` 不读 PowerShell 的环境变量，Docker Desktop 需在
> 其设置里配置代理（Registry Mirrors / Proxies）才能拉取 quay.io 镜像。

## 验证（K0 验收门）

| 检查 | 命令/位置 | 对应契约 |
|---|---|---|
| 启动日志无 realm 导入错误 | `docker compose logs keycloak` | 配置即代码可重放 |
| 发现端点 | `curl http://127.0.0.1:8080/realms/rhosocial/.well-known/openid-configuration` | issuer = realm `rhosocial` |
| JWKS | `curl http://127.0.0.1:8080/realms/rhosocial/protocol/openid-connect/certs` | 发现/JWKS 可达 |
| 签名算法 | 发现端点 `id_token_signing_alg_values_supported` / client 高级设置 | RS256 钉定 |
| `scope` claim | 取一个 user_app 令牌（可选 scope 任选）解码 | scope 显式入 token |
| 后端数据库建表 | `keycloak` 库出现 `kc_` 前缀表（重置即 drop 库 + 重放） | 数据不入本机名为卷 |
| 健康/指标 | `curl http://127.0.0.1:9000/health`（管理端口） | 运行可观测 |

管理控制台：<http://127.0.0.1:8080>（用户名/密码即 `.env` 的 bootstrap admin）。

## 骨架内容 vs claims 契约清单

| 契约项 | realm JSON 中的落点 |
|---|---|
| realm `rhosocial`（单 realm，零 PII token） | 顶层 `realm: rhosocial`；claims 仅默认集合（iss/sub/aud/exp/iat/nbf/jti/client_id/scope），无 PII mapper |
| RS256 钉定 | `defaultSigningAlgorithm: RS256` |
| aud 逐字相等（RFC 8707 resource） | `user_app` 带 audience mapper（aud `user`）；audience 占位 client：`rhosocial.email_tracker`、`rhosocial.github_actions_tracker`（bearerOnly） |
| scope 命名 `<service>.<resource>:<action>` | client scopes `user.users:read / user.users:manage / user.audit:read`（可选 scope，按请求授权） |
| OAuth 2.1 纪律 | `directAccessGrantsEnabled: false`（禁 password grant）；public client + PKCE |
| 刷新令牌轮转 + 重用撤销 | `revokeRefreshToken: true`，`refreshTokenMaxReuse: 0`；access token 300s |
| 2FA 默认强制 TOTP、WebAuthn 可选 | requiredActions `Configure OTP`（`defaultAction: true`）、`webauthn-register`（非默认）；rebuilt OTP 策略为 TOTP |
| 蛮力破解防护 | `bruteForceProtected` + 递增等待（锁 900s 封顶、非永久锁） |

## 已知偏离 / 待终拍事项（在收敛时处理，勿静默改）

1. ~~数据库自带容器~~ **已撤销**（2026-11-06 vistart 指示）：后端改为
   **共享实例 `postgres_exts_18`**（`db-dev-1-n.rho.im:17689`，即
   `python-activerecord-postgres tests/config/postgres_scenarios.yaml`
   的场景之一），独立数据库 `keycloak` 与家族库（`github_actions_tracker`、
   `schedule_manager_db`）并排。compose 自此**不自带数据库容器**。
2. **user 服务的 resource/aud 名称未终拍**：scope 前缀是 `user.`，aud 占位 mapper
   写的是 `user`，而 placeholder client 用 `rhosocial.<service>` 命名——两套命名
   在 A2 落 `KeycloakIdentity` / `@requires_scope` 时统一终拍。
3. **user_app 具体重定向 URI**：现在是 `http://localhost:8000/*` 占位；
   U1/U2 落 REST/Web 时按实际端口修订。
4. Keycloak **升级策略**（镜像 tag 滚动与 realm 导出快照节律）待部署运行期定。

## 重放语义

`--import-realm` 在 realm 已存在时**跳过**导入（日志可见 skip）；控制台里手工
做的任何改动以后**必须反映回 JSON**，再删除 realm 重建验证重放（realm 导出
→ 全量删除 → `docker compose up -d` 重放 → 行为一致）。这是本目录的正确性
不变式。
