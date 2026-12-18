"""Use the real deployment catalogue, plans and adapters in the offline checkout API."""

import asyncio
import json
import re
import unittest
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text

from app.modules.insurance_plan.exceptions import InvalidPlanProductsError
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.usecases.factories import build_insurance_plan_service
from app.usecases.recommendation import CandidateRecommendationService

import test_order_checkout_api as checkout


SEED = Path(__file__).resolve().parents[2] / 'deploy/postgres/init/01-init-biz-schema.sql'


def load_catalogue(engine):
    sql = SEED.read_text(encoding='utf-8')
    with engine.begin() as conn:
        for table in ('products', 'product_underwriting_rules', 'rate_table_files', 'rate_plans',
                      'rate_table_items', 'insurer_api_adapters', 'product_pricing_schemas',
                      'product_pricing_bindings'):
            # Reuse the deployment rows. Adapt only the PostgreSQL casts/array and UUID storage.
            statement = re.search(r'INSERT INTO ' + table + r'\s*\(.*?\)\s*VALUES\s*.*?(?=\nON CONFLICT)', sql, re.S)[0]
            if table == 'products':
                statement = statement.replace('target_group, highlights)', 'target_group, status)')
                statement = re.sub(r'ARRAY\[.*?\]', "'active'", statement)
                statement += (' ON CONFLICT(id) DO UPDATE SET name=excluded.name,clause_name=excluded.clause_name,'
                              'min_premium=excluded.min_premium,max_premium=excluded.max_premium,target_group=excluded.target_group')
            elif table == 'product_underwriting_rules':
                statement += (
                    ' ON CONFLICT(product_id) DO UPDATE SET '
                    'age_min=excluded.age_min,age_max=excluded.age_max,'
                    'min_days=excluded.min_days,min_months=excluded.min_months,'
                    'amounts=excluded.amounts,periods=excluded.periods,'
                    'payments=excluded.payments,occupation_options=excluded.occupation_options,'
                    'deductible=excluded.deductible,'
                    'match_payment=excluded.match_payment,health_required=excluded.health_required,'
                    'guardian_required=excluded.guardian_required,amount_label=excluded.amount_label'
                )
            statement = re.sub(r"'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}'",
                               lambda m: m[0].replace('-', ''), statement)
            conn.exec_driver_sql(statement.replace('::jsonb', ''))


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.app = checkout.OrderCheckoutApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        load_catalogue(self.app.engine)
        self.client = self.app.client

    def schema(self, pid):
        response = self.client.get(f'/api/v1/products/{pid}/pricing-schema')
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def quote(self, pid, changes=None, expected=201):
        answers = {**self.schema(pid)['default_answers'], **(changes or {})}
        response = self.client.post('/api/v1/quotes', json={'product_id': pid, 'answers': answers})
        self.assertEqual(response.status_code, expected, response.text[:320])
        return response.json()

    def test_every_seed_product_has_a_usable_default_quote_and_checkout(self):
        for pid in range(1, 49):
            with self.subTest(pid=pid):
                q = self.quote(pid)
                low, high = self.app.db_session.execute(text(
                    "SELECT min_premium,max_premium FROM products WHERE id=:pid"
                ), {"pid": pid}).one()
                self.assertGreaterEqual(Decimal(q["total_premium"]), Decimal(str(low)))
                if high is not None:
                    self.assertLessEqual(Decimal(q["total_premium"]), Decimal(str(high)))
                payload = self.app._checkout_payload(q['id'], q['answers']['insured.age'])
                if pid == 14:
                    payload['holder'] = self.app._checkout_payload(q['id'], 35)['holder']
                    payload['insured']['relation_to_holder'] = 'child'
                order = self.client.post('/api/v1/orders', json=payload)
                self.assertEqual(order.status_code, 201, order.text[:300])
                paid = self.client.post('/api/v1/orders/' + order.json()['id'] + '/pay')
                self.assertEqual(paid.status_code, 200, paid.text[:300])
                self.assertEqual(Decimal(paid.json()['policy']['coverage_amount']), q['answers']['coverage.coverage_amount'])

    def test_budget_uses_quote_engine_before_limit_without_writing_quotes(self):
        service = CandidateRecommendationService(self.app.facade)
        before = self.app.db_session.scalar(text("SELECT count(*) FROM premium_quotes"))
        rows = asyncio.run(service.list_candidates(["accident"], Decimal("100"), 10, insured_age=30))
        self.assertIn(36, [row.id for row in rows])
        self.assertEqual(self.app.db_session.scalar(text("SELECT count(*) FROM premium_quotes")), before)
        for row in rows:
            quote = self.quote(row.id, row.estimate_answers)
            self.assertEqual(Decimal(quote["total_premium"]), row.estimated_premium)
            self.assertLessEqual(row.estimated_premium, 100)
        cheapest = asyncio.run(service.list_candidates(["accident"], rows[0].estimated_premium, 1, insured_age=30))
        self.assertEqual(cheapest[0].id, rows[0].id)
        seniors = asyncio.run(service.list_candidates(["critical_illness"], Decimal("10000"), 5, insured_age=75))
        self.assertEqual([r.id for r in seniors], [45])
        self.assertEqual(seniors[0].estimate_answers["coverage.coverage_period"], "lifetime")

    def test_product_limits_apply_before_creating_a_quote(self):
        for pid, changes in [
            (14, {'coverage.coverage_amount': 1000000}), (14, {'coverage.payment_period': '30y'}),
            (14, {'insured.age': 17, 'coverage.payment_period': '20y'}),
            (19, {'coverage.payment_period': '20y'}), (20, {'coverage.coverage_amount': 2000000}),
            (20, {'coverage.coverage_period': '30y', 'coverage.payment_period': '20y'}),
            (22, {'insured.occupation_class': '4'}), (23, {'coverage.coverage_amount': 500000}),
            (10, {'insured.occupation_class': '5-6'}), (37, {'insured.occupation_class': '3'}),
            (47, {'coverage.coverage_amount': 2000000}), (17, {'coverage.deductible': 10000}),
        ]:
            with self.subTest(pid=pid, changes=changes):
                self.quote(pid, changes, 422)
        self.assertEqual(self.schema(23)['default_answers']['coverage.coverage_amount'], 200000)
        self.assertEqual(self.schema(17)['default_answers']['coverage.coverage_amount'], 8000000)
        self.quote(14, {'insured.age': 17, 'coverage.payment_period': '10y', 'coverage.coverage_amount': 800000})

    def test_child_contract_requires_a_distinct_guardian_at_checkout_and_payment(self):
        q = self.quote(14)
        payload = self.app._checkout_payload(q['id'], 5)
        self.assertEqual(self.client.post('/api/v1/orders', json=payload).status_code, 422)
        payload['insured']['relation_to_holder'] = 'child'
        self.assertEqual(self.client.post('/api/v1/orders', json=payload).status_code, 422)
        payload['holder'] = self.app._checkout_payload(q['id'], 35)['holder']
        order = self.client.post('/api/v1/orders', json=payload)
        self.assertEqual(order.status_code, 201)
        self.app.db_session.execute(text("""UPDATE orders SET recommendation_snapshot=
            json_set(recommendation_snapshot, '$.insured.relation_to_holder', 'self')"""))
        self.app.db_session.commit()
        self.app.db_session.expire_all()
        path = '/api/v1/orders/' + order.json()['id']
        self.assertEqual(self.client.post(path + '/pay').status_code, 422)
        self.assertEqual(self.client.post(path + '/cancel').status_code, 200)

    def test_age_and_fixed_terms_of_equal_length_have_one_price(self):
        amounts = []
        for period in ('30y', 'to_70'):
            q = self.quote(20, {'insured.age': 40, 'coverage.coverage_period': period, 'coverage.payment_period': period})
            amounts.append(q['total_premium'])
        self.assertEqual(*amounts)
        self.quote(20, {'insured.age': 40, 'coverage.coverage_period': 'to_70', 'coverage.payment_period': '30y'})

    def test_recommendation_filters_age_before_limit_and_honours_template(self):
        service = CandidateRecommendationService(self.app.facade)

        def candidates(category, age, limit=5):
            rows = asyncio.run(service.list_candidates([category], None, limit, insured_age=age))
            return [row.id for row in rows]

        self.assertEqual(candidates("medical", 75), [29, 33])
        self.assertEqual(candidates("medical", 75, 1), [29])
        self.assertEqual(candidates("critical_illness", 65), [45])
        self.assertIn(14, candidates("critical_illness", 0))
        self.assertNotIn(14, candidates("critical_illness", 18))
        self.assertEqual(candidates("life", 75), [])
        self.assertIn(2, candidates("critical_illness", 30))
        self.app.db_session.execute(text("""UPDATE product_pricing_schemas SET schema_json =
            json_set(schema_json, '$.fields[1].max', 28) WHERE product_id = 2"""))
        self.app.db_session.commit()
        self.assertNotIn(2, candidates("critical_illness", 30))
        self.assertIn(2, candidates("critical_illness", 28))
        self.assertIn(2, candidates("critical_illness", None))

    def test_age_mismatch_prevents_confirmation_and_save(self):
        service = build_insurance_plan_service(self.app.facade)
        product = self.schema(14)
        for profile in ({"age": 35}, {"被保人年龄": "18 周岁"}, {"年龄": "35岁"}, {"insured_age": 19}):
            with self.subTest(profile=profile):
                plan = InsurancePlanCreate(plan_name="个人方案", insured_profile=profile, items=[{
                    "product_id": 14, "product_name": product["product_name"], "category": product["category"],
                }])
                with self.assertRaisesRegex(InvalidPlanProductsError, "年龄"):
                    asyncio.run(service.validate_plan_products(plan))
                with self.assertRaisesRegex(InvalidPlanProductsError, "年龄"):
                    asyncio.run(service.create_plan(self.app.owner, plan))
        with self.assertRaisesRegex(InvalidPlanProductsError, "年龄"):
            asyncio.run(service.validate_plan_products(plan.model_copy(update={"insured_profile": {"年龄": 3, "age": 35}})))
        for profile in ({"age": 0}, {"年龄": "17周岁"}, {}, {"年龄": "学龄前"}, {"age": "28天"}):
            asyncio.run(service.validate_plan_products(plan.model_copy(update={"insured_profile": profile})))

    def test_deployed_rate_plans_are_reachable(self):
        for pid, changes, total in [
            (2, {'insured.age': 30, 'insured.gender': 'female', 'coverage.coverage_amount': 500000}, '3900.00'),
            (6, {'insured.age': 30, 'insured.social_security': 'yes', 'coverage.coverage_amount': 1000000}, '350.00'),
            (10, {'insured.occupation_class': '1', 'coverage.coverage_amount': 500000}, '136.00'),
        ]:
            with self.subTest(pid=pid):
                q = self.quote(pid, {'plan_code': 'standard', **changes})
                self.assertEqual((q['pricing_mode'], q['total_premium']), ('table', total))
        self.assertEqual(self.quote(10, {'plan_code': 'standard', 'insured.occupation_class': '2'})['pricing_mode'], 'mock_adapter')

    def test_missing_adapter_plan_does_not_copy_the_price_of_a_different_plan(self):
        session = self.app.db_session
        session.execute(text("UPDATE product_pricing_bindings SET mock_config=:cfg WHERE product_id=10"),
                        {'cfg': json.dumps({'base_premium_by_plan': {'classic': 999}})})
        session.commit()
        q = self.quote(10, {'plan_code': 'standard', 'insured.occupation_class': '2'})
        self.assertEqual(q['pricing_mode'], 'demo_formula')

    def test_no_alternate_scenario_can_silently_drop_configured_product_limits(self):
        data = self.schema(2)['default_answers']
        data.update({'plan_code': 'classic', 'coverage.coverage_period': 'to_70'})
        result = self.client.post('/api/v1/quotes', json={'product_id': 2, 'scenario': 'unknown', 'answers': data})
        self.assertEqual(result.status_code, 422, result.text[:200])

    def test_exempt_health_products_do_not_trigger_manual_underwriting(self):
        for pid in (23, 25, 35, 20):
            with self.subTest(pid=pid):
                q = self.quote(pid)
                self.assertEqual(q.get('health_disclosure_required'), pid == 20)
                payload = self.app._checkout_payload(q['id'], q['answers']['insured.age'], health_disclosure={'has_abnormal': True})
                response = self.client.post('/api/v1/orders', json=payload)
                self.assertEqual(response.status_code, 422 if pid == 20 else 201, response.text)

    def test_health_answer_must_be_explicit_unless_product_exempts_it(self):
        q = self.quote(20)
        for answer in (None, {}, {"has_abnormal": None}, {"has_abnormal": "false"}):
            with self.subTest(answer=answer):
                payload = self.app._checkout_payload(q["id"])
                if answer is None:
                    del payload["health_disclosure"]
                else:
                    payload["health_disclosure"] = answer
                response = self.client.post("/api/v1/orders", json=payload)
                self.assertEqual(response.status_code, 422, response.text[:150])
        exempt = self.quote(25)
        payload = self.app._checkout_payload(exempt["id"], exempt["answers"]["insured.age"])
        del payload["health_disclosure"]
        order = self.client.post("/api/v1/orders", json=payload)
        self.assertEqual(order.status_code, 201, order.text[:150])
        self.assertEqual(self.client.post(f"/api/v1/orders/{order.json()['id']}/pay").status_code, 200)

    def test_missing_explicit_answer_blocks_issuance_but_allows_cancellation(self):
        q = self.quote(20)
        order = self.client.post("/api/v1/orders", json=self.app._checkout_payload(q["id"])).json()
        self.assertIs(order["recommendation_snapshot"].get("health_abnormal"), False)
        self.app.db_session.execute(text("""UPDATE orders SET recommendation_snapshot =
            json_remove(recommendation_snapshot, '$.health_abnormal')"""))
        self.app.db_session.commit()
        self.app.db_session.expire_all()
        self.app._assert_rejected_payment(order)
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)

    def test_holder_and_insured_must_match_the_declared_relationship(self):
        q = self.quote(13)
        for field, value in (("id_no", "DOCUMENT123"), ("name", "另一人")):
            with self.subTest(field=field):
                payload = self.app._checkout_payload(q["id"])
                payload["holder"][field] = value
                self.assertEqual(self.client.post("/api/v1/orders", json=payload).status_code, 422)
        payload = self.app._checkout_payload(q["id"])
        payload["insured"]["relation_to_holder"] = "spouse"
        self.assertEqual(self.client.post("/api/v1/orders", json=payload).status_code, 422)

    def test_guardian_must_be_an_adult_and_provide_age_evidence(self):
        q = self.quote(14, {"insured.age": 12, "coverage.payment_period": "10y"})
        for age in (9, 17, None, 18):
            with self.subTest(age=age):
                payload = self.app._checkout_payload(q["id"], 12)
                payload["insured"]["relation_to_holder"] = "child"
                payload["holder"] = self.app._checkout_payload(q["id"], age or 30)["holder"]
                if age is None:
                    payload["holder"]["id_no"] = "PASS123456"
                response = self.client.post("/api/v1/orders", json=payload)
                self.assertEqual(response.status_code, 201 if age == 18 else 422, response.text[:150])
                if age is None:
                    self.assertEqual(response.json()["code"], "UNDERWRITING_MANUAL_REVIEW_REQUIRED")
                if age == 18:
                    order = response.json()
                    self.assertEqual(order["recommendation_snapshot"]["holder"]["id_age"], 18)
                    self.app.db_session.execute(text("""UPDATE orders SET recommendation_snapshot =
                        json_set(recommendation_snapshot, '$.holder.id_age', 17)"""))
                    self.app.db_session.commit()
                    self.app.db_session.expire_all()
                    self.app._assert_rejected_payment(order)

    def test_legacy_out_of_bounds_quote_and_pending_order_cannot_issue(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                q = self.quote(20)
                payload = self.app._checkout_payload(q['id'])
                if pending:
                    order = self.client.post('/api/v1/orders', json=payload).json()
                session = self.app.db_session
                session.execute(text('''UPDATE premium_quotes SET
                    answers=json_set(answers, '$."coverage.coverage_amount"', 2000000),
                    request_params=json_set(request_params, '$.answers."coverage.coverage_amount"', 2000000)'''))
                if pending:
                    session.execute(text('''UPDATE orders SET items=json_set(items,'$[0].coverage_amount',2000000),
                        recommendation_snapshot=json_set(recommendation_snapshot, '$.quote_answers."coverage.coverage_amount"', 2000000)'''))
                session.commit()
                session.expire_all()
                if pending:
                    response = self.client.post('/api/v1/orders/' + order['id'] + '/pay')
                else:
                    response = self.client.post('/api/v1/orders', json=payload)
                self.assertEqual(response.status_code, 422, response.text[:240])
        self.assertEqual(self.client.get('/api/v1/policies').json(), [])
