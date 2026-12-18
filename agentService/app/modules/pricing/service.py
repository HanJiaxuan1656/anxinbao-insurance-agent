from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import db_transaction
from app.modules.pricing.engine import (
    build_schema_read,
    default_period_combination,
    QuoteCalculationOutcome,
    calculate_demo_formula,
    try_calculate_from_binding,
    try_calculate_from_rate_table,
    validate_and_normalize_answers,
)
from app.modules.pricing.exceptions import (
    ProductNotQuotableError,
    InvalidPricingParamsError,
    QuoteNotFoundError,
)
from app.modules.pricing.models import PremiumQuote
from app.modules.pricing.repository import PricingRepository
from app.modules.pricing.schemas import (
    PremiumQuoteRead,
    PricingSchemaRead,
    QuoteBreakdownItem,
    QuoteCreate,
)
from app.modules.pricing.terms import ProductTerms
from app.modules.product.models import Product

QUOTE_TTL_HOURS = 24


def _normalize_dt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class PricingService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = PricingRepository(session)

    async def get_pricing_schema(
        self,
        product_id: int,
        scenario: str = "premium_by_coverage",
    ) -> PricingSchemaRead:
        product = await self.repository.get_active_product(product_id)
        if product is None:
            raise ProductNotQuotableError
        schema_orm = await self.repository.get_active_pricing_schema(
            product_id, scenario=scenario
        )
        terms = await self.repository.get_underwriting_rule(product_id)
        return build_schema_read(product, schema_orm, scenario=scenario, terms=terms)

    async def filter_age_eligible_ids(
        self, products: Sequence[Product], age: int
    ) -> set[int]:
        """按产品年龄限制与已配置试算模板筛选符合投保年龄的产品 ID 集合。"""
        return await self.repository.age_eligible_ids(list(products), age)

    async def get_product_terms(self, product_id: int) -> ProductTerms:
        return await self.repository.get_underwriting_rule(product_id)

    async def get_owned_quote_with_product(
        self, user_id: int, quote_id: UUID, *, for_update: bool = False
    ) -> tuple[PremiumQuote, Product] | None:
        return await self.repository.find_owned_quote(
            user_id, quote_id, for_update=for_update
        )

    async def validate_quote_answers_against_schema(
        self,
        product: Product,
        scenario: str,
        quote_answers: dict[str, Any],
    ) -> dict[str, Any]:
        schema_orm = await self.repository.get_active_pricing_schema(
            product.id, scenario=scenario
        )
        terms = await self.repository.get_underwriting_rule(product.id)
        schema = build_schema_read(product, schema_orm, scenario=scenario, terms=terms)
        return validate_and_normalize_answers(schema, quote_answers)

    async def _calculate(self, requests: list[tuple[Product, PricingSchemaRead, dict]]) -> dict[int, QuoteCalculationOutcome]:
        codes = {p.id: str(a.get("plan_code") or "standard") for p, _, a in requests}
        schema_ids = {s.schema_id for _, s, _ in requests if s.schema_id is not None}
        plans, items, bindings = await self.repository.load_rates(codes, schema_ids)
        results = {}
        for product, schema, answers in requests:
            pid = product.id
            outcome = try_calculate_from_rate_table(plans[pid], items[pid], answers)
            binding = bindings.get((pid, schema.schema_id))
            if outcome is None and binding:
                outcome = try_calculate_from_binding(*binding, answers)
            results[pid] = outcome or calculate_demo_formula(product, schema, answers)
        return results

    async def preview_candidates(
        self, products: list[Product], profile: dict,
    ) -> list[tuple[Product, dict, QuoteCalculationOutcome]]:
        """按画像更新默认答案，筛选前试算，不生成或占用用户报价单。"""
        product_ids = {p.id for p in products}
        configured = await self.repository.active_schemas(product_ids)
        rules = await self.repository.load_underwriting_rules(product_ids)
        requests = []
        for product in products:
            try:
                schema = build_schema_read(
                    product, configured.get(product.id), terms=rules.get(product.id)
                )
                answers = dict(schema.default_answers)
                answers.update({k: v for k, v in profile.items() if k in answers and v is not None})
                # 高龄被保人可能已超过默认保障期，依次尝试有效的保障、缴费组合。
                answers = default_period_combination(schema, answers)
                requests.append((product, schema, answers))
            except InvalidPricingParamsError:
                continue
        outcomes = await self._calculate(requests) if requests else {}
        return [(p, a, outcomes[p.id]) for p, _, a in requests]

    async def create_quote(
        self,
        user_id: int,
        data: QuoteCreate,
    ) -> PremiumQuoteRead:
        product = await self.repository.get_active_product(data.product_id)
        if product is None:
            raise ProductNotQuotableError

        schema_orm = await self.repository.get_active_pricing_schema(
            data.product_id, scenario=data.scenario
        )
        terms = await self.repository.get_underwriting_rule(data.product_id)
        schema_read = build_schema_read(
            product, schema_orm, scenario=data.scenario, terms=terms
        )
        normalized_answers = validate_and_normalize_answers(schema_read, data.answers)

        outcome = (await self._calculate([(product, schema_read, normalized_answers)]))[product.id]

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=QUOTE_TTL_HOURS)
        breakdown_dicts = [item.model_dump(mode="json") for item in outcome.breakdown]
        result_payload = {
            "total_premium": str(outcome.total_premium),
            "currency": "CNY",
            "pricing_mode": outcome.pricing_mode,
            "breakdown": breakdown_dicts,
            "mode_description": outcome.mode_description,
            "notes": outcome.notes,
        }

        quote = PremiumQuote(
            id=uuid4(),
            user_id=user_id,
            product_id=product.id,
            request_params={"scenario": data.scenario, "answers": normalized_answers},
            result=result_payload,
            total_premium=outcome.total_premium,
            pricing_mode=outcome.pricing_mode,
            expires_at=expires_at,
            created_at=now,
            pricing_schema_id=schema_orm.id if schema_orm else None,
            schema_version=schema_read.schema_version,
            adapter_id=outcome.adapter_id,
            answers=normalized_answers,
            external_request=outcome.external_request,
            external_response=outcome.external_response,
        )
        async with db_transaction(self.session):
            await self.repository.create_quote(quote)

        return self._to_quote_read(quote, product, terms=terms, now=now)

    async def get_quote(self, user_id: int, quote_id: UUID) -> PremiumQuoteRead:
        found = await self.repository.find_owned_quote(user_id, quote_id)
        if found is None:
            raise QuoteNotFoundError
        quote, product = found
        terms = await self.repository.get_underwriting_rule(product.id)
        return self._to_quote_read(quote, product, terms=terms)

    @staticmethod
    def _to_quote_read(
        quote: PremiumQuote,
        product: Product,
        *,
        terms: ProductTerms | None = None,
        now: datetime | None = None,
    ) -> PremiumQuoteRead:
        current = now or datetime.now(timezone.utc)
        resolved_terms = terms or ProductTerms()
        result = dict(quote.result or {})
        raw_breakdown = result.get("breakdown") or []
        breakdown = [
            QuoteBreakdownItem.model_validate(item)
            for item in raw_breakdown
            if isinstance(item, dict)
        ]
        expires_at = _normalize_dt(quote.expires_at)
        created_at = _normalize_dt(quote.created_at)
        return PremiumQuoteRead(
            id=quote.id,
            product_id=product.id,
            product_name=product.name,
            category=product.category,
            health_disclosure_required=resolved_terms.health_required,
            guardian_required=resolved_terms.guardian_required,
            insurer=product.insurer,
            pricing_mode=quote.pricing_mode,  # type: ignore[arg-type]
            schema_version=quote.schema_version,
            total_premium=quote.total_premium,
            currency=str(result.get("currency") or "CNY"),
            answers=dict(quote.answers or (quote.request_params or {}).get("answers") or {}),
            breakdown=breakdown,
            mode_description=str(result.get("mode_description") or ""),
            notes=list(result.get("notes") or []),
            expires_at=expires_at,
            created_at=created_at,
            expired=current >= expires_at,
        )
