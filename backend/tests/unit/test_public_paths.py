"""白名单单一来源的回归守卫。

## 为什么需要这个文件

「免会话 / 免 CSRF」白名单曾经有**三份**（`auth.py`、`auth_guard.py`、`csrf.py`），
各自演化后漂移，造成过一次真实线上故障：有人把 `invitation-claims` 加到了
`auth.py` 那份，而 `main.py` 注册的是 `AuthGuardMiddleware`，
`AuthMiddleware` 全仓零实例化 —— **改动完全没生效，AC-17 邀请领取仍然 401**。

本文件用 ``is`` 断言（而非 ``==``）锁死「三处引用的是同一个对象」，
再加「挂载的必须是哪个类」「白名单每项都得有路由」两条，防同类遗留堆积。
"""

from __future__ import annotations

import inspect
from pathlib import Path

from sparkrise.app.middleware import auth as legacy_mod
from sparkrise.app.middleware import auth_guard, csrf, public_paths
from sparkrise.app.middleware.auth_guard import _is_public

APP_DIR = Path(__file__).resolve().parents[2] / "src" / "sparkrise" / "app"

#: 白名单里**故意**没有应用内路由的项（外部前缀）。
#: `/public/` 走 Nginx 静态直出；`/callbacks/` 是第三方平台回调，签名校验替代会话。
EXTERNAL_PREFIXES = frozenset({"/public/", "/callbacks/"})


class TestSingleSource:
    """三处常量必须是**同一个对象**，不是三份副本。"""

    def test_auth_guard_reexports_same_object(self) -> None:
        assert auth_guard.PUBLIC_PREFIXES is public_paths.PUBLIC_PREFIXES

    def test_legacy_auth_reexports_same_object(self) -> None:
        """死类那份也必须是同一对象——防止有人复活 `AuthMiddleware` 时用旧清单。"""
        assert legacy_mod.PUBLIC_PREFIXES is public_paths.PUBLIC_PREFIXES

    def test_csrf_reexports_same_object(self) -> None:
        assert csrf.CSRF_EXEMPT is public_paths.CSRF_EXEMPT

    def test_guard_and_csrf_are_different_lists(self) -> None:
        """两份清单**不是**同一件事：免会话 ≠ 免 CSRF（如 invitation-claims）。"""
        assert public_paths.PUBLIC_PREFIXES is not public_paths.CSRF_EXEMPT


class TestMountedMiddleware:
    """`main.py` 挂的必须是 `AuthGuardMiddleware`。"""

    def test_main_registers_auth_guard(self) -> None:
        src = (APP_DIR / "main.py").read_text(encoding="utf-8")
        assert "app.add_middleware(AuthGuardMiddleware)" in src, (
            "挂载的中间件变了——白名单要加到**生效的那一份**上"
        )

    def test_auth_middleware_removed(self) -> None:
        """旧 `AuthMiddleware`（BaseHTTPMiddleware 版）已删除，不要再复活。"""
        src = (APP_DIR / "main.py").read_text(encoding="utf-8")
        assert "AuthMiddleware" not in src.replace("AuthGuardMiddleware", "")
        assert not hasattr(legacy_mod, "AuthMiddleware")
        # 仍被引用的符号保留
        assert inspect.isclass(legacy_mod.AuthState)
        assert callable(legacy_mod.load_auth_state)


class TestPublicVerdicts:
    """行为冻结：关键路径的放行/拦截结论不能变。"""

    def test_invitation_claims_is_public(self) -> None:
        """AC-17：新用户没有会话，必须放行。"""
        assert _is_public("/api/v1/account/invitation-claims") is True

    def test_account_context_not_public(self) -> None:
        assert _is_public("/api/v1/account/context") is False

    def test_admin_api_not_public(self) -> None:
        """console realm 有独立鉴权（`/admin-api/*` 早返回），不在客户白名单里。"""
        assert _is_public("/admin-api/v1/account/tenants") is False

    def test_legacy_invitation_preview_removed(self) -> None:
        """`/api/v1/account/auth/invitation` 无对应路由，属遗留，已不合并。"""
        assert "/api/v1/account/auth/invitation" not in public_paths.PUBLIC_PREFIXES

    def test_internal_metrics_is_public_exact(self) -> None:
        """`31` §17/§22：监控网只读指标无客户会话，靠私网 mTLS + 用途 header。

        只精确放行这一条路径（不前缀放行）：端点自身做三件校验，缺一即 403/404；
        这里只保证守卫**不因缺会话**在中间件层拦掉它。
        """
        assert _is_public("/internal/metrics") is True
        assert _is_public("/internal/metrics/other") is False


class TestGuardInternals:
    """守卫内部两条**顺序/依赖**约束——都由别处的经验教训换来。"""

    def test_console_early_return_precedes_public_check(self) -> None:
        """`/admin-api/*` 早返回必须**早于**任何 `_is_public` 判定。

        console realm 的隔离靠的是「提前返回、不把客户会话引进来」。
        若有人把这段挪到 `_is_public` 之后，`/admin-api/*` 会先命中客户白名单
        分支——虽然 `state["auth"]` 也被写成 `None`，但走的是「公开路径」语义：
        不做 realm 隔离、不早返回，出了问题极难查。
        """
        src = inspect.getsource(auth_guard.AuthGuardMiddleware.__call__)
        i_console = src.index('path.startswith("/admin-api/")')
        i_public = src.index("_is_public(path)")
        assert i_console < i_public, (
            "/admin-api/* 早返回被挪到了 _is_public 之后——console realm 隔离失效"
        )
        # 早返回分支必须把客户会话摘掉，不能只是放行
        assert 'scope["state"]["auth"] = None' in src

    def test_load_auth_state_still_importable(self) -> None:
        """`auth_guard.py` 惰性 import `auth.load_auth_state`——它必须还活着。

        里面是 `credential_version` 比对（AC-18「改口令后旧会话必须失效」的底座）。
        若将来精简 `auth.py`（删死类 `AuthMiddleware`）时把它一起删掉，
        只有**带 Cookie 的真实请求**才会炸，单测全绿发现不了。
        """
        from sparkrise.app.middleware.auth import load_auth_state

        assert callable(load_auth_state)

        guard_src = (APP_DIR / "middleware" / "auth_guard.py").read_text(encoding="utf-8")
        assert "from sparkrise.app.middleware.auth import load_auth_state" in guard_src

        cred_src = inspect.getsource(load_auth_state)
        assert "credential_version" in cred_src, (
            "load_auth_state 的 credential_version 比对是 AC-18 的安全底座，不能丢"
        )


class TestWhitelistEntriesHaveRoutes:
    """白名单里每一项都必须有对应路由（或明确是外部前缀）。

    防的是「白名单里堆着不存在的路径」这类遗留——它们的唯一效果是
    给未来的同名路径悄悄开后门。
    """

    def test_every_prefix_has_a_route_or_is_external(self) -> None:
        from sparkrise.app.routers import build_router

        routes = {getattr(r, "path", "") for r in build_router().routes}
        orphans = [
            p
            for p in public_paths.PUBLIC_PREFIXES
            if p not in EXTERNAL_PREFIXES
            and not any(r == p or r.startswith(p) for r in routes)
        ]
        assert not orphans, f"白名单里有不存在的路径：{orphans}"

    def test_every_csrf_exempt_has_a_route_or_is_external(self) -> None:
        from sparkrise.app.routers import build_router

        routes = {getattr(r, "path", "") for r in build_router().routes}
        orphans = [
            p
            for p in public_paths.CSRF_EXEMPT
            if p not in EXTERNAL_PREFIXES
            and not any(r == p or r.startswith(p) for r in routes)
        ]
        assert not orphans, f"CSRF 豁免里有不存在的路径：{orphans}"
