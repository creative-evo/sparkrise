"""免鉴权 / 免 CSRF 路径的**唯一事实来源**。

## 为什么要有这个文件

原先「免会话」白名单存在 **三份**：`auth.py`（类从未实例化）、
`auth_guard.py`（真正生效）、`csrf.py`（`CSRF_EXEMPT`）。三份各自演化后漂移，
已经造成过一次真实故障：

有人把 `/api/v1/account/invitation-claims` 加到了 `auth.py` 那份白名单——
**但 `main.py` 注册的是 `AuthGuardMiddleware`，`auth.py` 里的 `AuthMiddleware`
全仓零实例化**。于是改动完全没生效，线上 AC-17 邀请领取仍然 401，
**新用户点邀请链接必然被拦住**。

**改白名单只改一处就静默失效**——这种结构注定重复踩，因为改的人会 grep 到
正确的常量名，然后改错文件。所以合并为单一来源：任何新增免鉴权路径，
**只改这里**。

## 两份清单不是同一件事

- ``PUBLIC_PREFIXES``：**免会话**（`AuthGuardMiddleware` 放行，不要求登录态）
- ``CSRF_EXEMPT``：**免 CSRF 校验**（`CsrfMiddleware` 对 POST/PUT/PATCH/DELETE 放行）

清单不同是**故意的**：`invitation-claims` 要免会话，但不需要免 CSRF——
未登录时 `CsrfMiddleware` 读不到 session，本来就直接放行。
"""

from __future__ import annotations

#: 免会话路径前缀（``AuthGuardMiddleware`` 放行，不做认证）
#:
#: ``/public/`` 与 ``/callbacks/`` 是**外部前缀**：前者给 Nginx 静态直出，
#: 后者给第三方平台回调（签名校验替代会话），应用内没有对应路由。
PUBLIC_PREFIXES: tuple[str, ...] = (
    "/healthz",
    "/readyz",
    "/public/",
    "/callbacks/",
    # 登录/登出本身不需要会话
    "/api/v1/account/auth/login",
    "/api/v1/account/auth/logout",
    # 邀请领取必须免会话——用户此时还没有账号，无法登录。
    # 安全由 token 本身保证（一次性、绑定邮箱、有有效期）。
    "/api/v1/account/invitation-claims",
    # 自助注册必须免会话——注册就是要拿到第一个账号，此前必然没有会话。
    # 与 ``invitation-claims`` 同样**只在** PUBLIC_PREFIXES、不在 CSRF_EXEMPT：
    # 未登录时 CsrfMiddleware 读不到 session 本就放行。
    "/api/v1/account/registrations",
)

#: 免会话的**精确路径**（不做前缀匹配）。
#:
#: 为什么需要单独一份：``PUBLIC_PREFIXES`` 用 ``startswith`` 匹配，
#: 加 ``/api/v1/account/sessions`` 做前缀会把 ``/api/v1/account/sessions/current``
#: 一起放行——那是**已登录**才许访问的会话查询，等于把鉴权捅了个洞。
#: 所以 preauth 挑战端点只能按**精确路径**放行。
PUBLIC_EXACT: tuple[str, ...] = (
    # `03` §1 / `31` §52：GET /sessions 建立短时 preauth 事务
    "/api/v1/account/sessions",
    # `31` §17/§22 监控网只读指标：无客户会话，身份由 private Nginx 的
    # mTLS + metrics-proxy 用途 header 保证（端点内三件校验）。必须**精确匹配**，
    # 否则前缀放行会让同名兄弟路径被误放行。
    "/internal/metrics",
)

#: 免 CSRF 校验的不安全方法路径前缀（``CsrfMiddleware`` 放行）
#:
#: 登录：还没有会话，无法有 csrf token；回调：平台签名校验替代。
CSRF_EXEMPT: tuple[str, ...] = (
    "/api/v1/account/auth/login",
    "/api/v1/account/auth/logout",
    "/callbacks/",
    "/healthz",
    "/readyz",
)
