"""Agent 工具、中间件与工作流节点的显式依赖注入容器与作用域。

消除模块级 `_DEFAULT_*` / `_BUILTIN_*` 测试桩分支：生产默认惰性绑定数据库会话工厂与
`app.usecases.factories`；测试通过 `agent_deps_scope(...)` 注入替身，并支持协程并发隔离。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

from app.infra.database import AsyncSessionFactory
from app.usecases.factories import (
    build_candidate_recommendation_service,
    build_claim_service,
    build_human_ticket_service,
    build_insurance_plan_service,
    build_policy_service,
    build_pricing_service,
    build_product_service,
)

SessionFactory = Callable[[], AbstractAsyncContextManager[Any]]
ServiceBuilder = Callable[[Any], Any]


@dataclass(frozen=True, slots=True)
class AgentDependencies:
    """Agent 运行期所需的短生命期会话工厂与业务服务构造器集合。"""

    session_factory: SessionFactory = AsyncSessionFactory
    product_service_builder: ServiceBuilder = build_product_service
    pricing_service_builder: ServiceBuilder = build_pricing_service
    recommendation_service_builder: ServiceBuilder = build_candidate_recommendation_service
    insurance_plan_service_builder: ServiceBuilder = build_insurance_plan_service
    policy_service_builder: ServiceBuilder = build_policy_service
    claim_service_builder: ServiceBuilder = build_claim_service
    human_ticket_service_builder: ServiceBuilder = build_human_ticket_service
    use_product_name_cache: bool = True


_DEFAULT_DEPS = AgentDependencies()
_current_deps: ContextVar[AgentDependencies | None] = ContextVar(
    "hm_agent_dependencies",
    default=None,
)


def get_agent_deps() -> AgentDependencies:
    """获取当前协程作用域下的 Agent 依赖；未覆盖时返回生产默认实例。"""
    return _current_deps.get() or _DEFAULT_DEPS


@contextmanager
def agent_deps_scope(
    deps: AgentDependencies | None = None,
    *,
    session_factory: SessionFactory | None = None,
    product_service_builder: ServiceBuilder | None = None,
    pricing_service_builder: ServiceBuilder | None = None,
    recommendation_service_builder: ServiceBuilder | None = None,
    insurance_plan_service_builder: ServiceBuilder | None = None,
    policy_service_builder: ServiceBuilder | None = None,
    claim_service_builder: ServiceBuilder | None = None,
    human_ticket_service_builder: ServiceBuilder | None = None,
    use_product_name_cache: bool | None = None,
) -> Iterator[AgentDependencies]:
    """在当前异步上下文中显式替换部分或全部 Agent 依赖，退出时自动恢复。"""
    base = deps or get_agent_deps()
    overrides: dict[str, Any] = {}
    if session_factory is not None:
        overrides["session_factory"] = session_factory
    if product_service_builder is not None:
        overrides["product_service_builder"] = product_service_builder
    if pricing_service_builder is not None:
        overrides["pricing_service_builder"] = pricing_service_builder
    if recommendation_service_builder is not None:
        overrides["recommendation_service_builder"] = recommendation_service_builder
    if insurance_plan_service_builder is not None:
        overrides["insurance_plan_service_builder"] = insurance_plan_service_builder
    if policy_service_builder is not None:
        overrides["policy_service_builder"] = policy_service_builder
    if claim_service_builder is not None:
        overrides["claim_service_builder"] = claim_service_builder
    if human_ticket_service_builder is not None:
        overrides["human_ticket_service_builder"] = human_ticket_service_builder
    if use_product_name_cache is not None:
        overrides["use_product_name_cache"] = use_product_name_cache
    elif session_factory is not None or product_service_builder is not None:
        # 覆盖会话工厂或产品服务构造器时默认禁用进程内产品名缓存，避免测试间串数据。
        overrides["use_product_name_cache"] = False

    resolved = replace(base, **overrides) if overrides else base
    token = _current_deps.set(resolved)
    try:
        yield resolved
    finally:
        _current_deps.reset(token)
