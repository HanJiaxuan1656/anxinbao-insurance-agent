"""Use the real deployment catalogue, plans and adapters in the offline checkout API."""

import json
import re
import unittest
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text

import test_order_checkout_api as checkout


SEED = Path(__file__).resolve().parents[2] / 'deploy/postgres/init/01-init-biz-schema.sql'


def load_catalogue(engine):
    sql = SEED.read_text(encoding='utf-8')
    with engine.begin() as conn:
        for table in ('products', 'rate_plans', 'rate_table_items', 'insurer_api_adapters',
                      'product_pricing_schemas', 'product_pricing_bindings'):
            # Reuse the deployment rows. Adapt only the PostgreSQL casts/array and UUID storage.
            statement = re.search(r'INSERT INTO ' + table + r'\s*\(.*?\)\s*VALUES\s*.*?(?=\nON CONFLICT)', sql, re.S)[0]
            if table == 'products':
                statement = statement.replace('target_group, highlights)', 'target_group, status)')
                statement = re.sub(r'ARRAY\[.*?\]', "'active'", statement)
                statement += (' ON CONFLICT(id) DO UPDATE SET name=excluded.name,clause_name=excluded.clause_name,'
                              'min_premium=excluded.min_premium,target_group=excluded.target_group')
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
                payload = self.app._checkout_payload(q['id'], q['answers']['insured.age'])
                if pid == 14:
                    payload['holder'] = self.app._checkout_payload(q['id'], 35)['holder']
                    payload['insured']['relation_to_holder'] = 'child'
                order = self.client.post('/api/v1/orders', json=payload)
                self.assertEqual(order.status_code, 201, order.text[:300])
                paid = self.client.post('/api/v1/orders/' + order.json()['id'] + '/pay')
                self.assertEqual(paid.status_code, 200, paid.text[:300])
                self.assertEqual(Decimal(paid.json()['policy']['coverage_amount']), q['answers']['coverage.coverage_amount'])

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
