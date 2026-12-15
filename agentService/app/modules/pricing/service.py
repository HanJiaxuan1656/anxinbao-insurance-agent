from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.pricing.engine import (
    build_schema_read,
    calculate_demo_formula,
    try_calculate_from_binding,
    try_calculate_from_rate_table,
    validate_and_normalize_answers,
)
from app.modules.pricing.exceptions import (
    ProductNotQuotableError,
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
from app.modules.pricing.terms import product_terms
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
        return build_schema_read(product, schema_orm, scenario=scenario)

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
        schema_read = build_schema_read(product, schema_orm, scenario=data.scenario)
        normalized_answers = validate_and_normalize_answers(schema_read, data.answers)

        plan_code = str(normalized_answers.get("plan_code") or "standard")
        rate_plans = await self.repository.list_active_rate_plans(product.id)
        rate_items = (
            await self.repository.list_active_rate_items(product.id, plan_code)
            if rate_plans
            else []
        )

        outcome = try_calculate_from_rate_table(rate_plans, rate_items, normalized_answers)
        if outcome is None and schema_orm is not None:
            binding_pair = await self.repository.get_active_binding_with_adapter(
                product.id, schema_orm.id
            )
            if binding_pair is not None:
                outcome = try_calculate_from_binding(
                    binding_pair[0], binding_pair[1], normalized_answers
                )
        if outcome is None:
            outcome = calculate_demo_formula(product, schema_read, normalized_answers)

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
        try:
            await self.repository.create_quote(quote)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return self._to_quote_read(quote, product, now=now)

    async def get_quote(self, user_id: int, quote_id: UUID) -> PremiumQuoteRead:
        found = await self.repository.find_owned_quote(user_id, quote_id)
        if found is None:
            raise QuoteNotFoundError
        quote, product = found
        return self._to_quote_read(quote, product)

    @staticmethod
    def _to_quote_read(
        quote: PremiumQuote,
        product: Product,
        *,
        now: datetime | None = None,
    ) -> PremiumQuoteRead:
        current = now or datetime.now(timezone.utc)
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
            health_disclosure_required=product_terms(product).health_required,
            guardian_required=product_terms(product).guardian_required,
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
