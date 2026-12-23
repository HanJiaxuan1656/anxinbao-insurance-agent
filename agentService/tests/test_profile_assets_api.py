"""Offline router and persistence tests for policies, orders, claims, and insured linkage."""

from contextlib import asynccontextmanager
import asyncio
import unittest
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.exceptions import ApplicationError
from app.modules.auth.dependencies import get_current_user_id
from app.modules.claim.router import get_claim_service, router as claim_router
from app.modules.claim.schemas import ClaimCreate
from app.modules.claim.service import PolicyNotClaimableError
from app.modules.human_ticket.models import HumanHandoffTicket
from app.modules.insurance_plan.router import (
    get_insurance_plan_service,
    router as plan_router,
)
from app.modules.order.router import get_order_service, router as order_router
from app.modules.policy.router import get_policy_service, router as policy_router
from app.usecases.factories import (
    build_claim_service,
    build_insurance_plan_service,
    build_policy_service,
)
from app.usecases.order_checkout import OrderCheckoutUseCase
from app.usecases.profile_assets import ProfileAssetsUseCase
from app.modules.profile_router import (
    get_profile_assets_usecase,
    router as profile_router,
)
from tests.helpers.sqlite_schema import create_sqlite_tables


class AsyncSessionFacade:
    """Run real SQLAlchemy queries against an in-memory SQLite transaction."""

    def __init__(self, session: Session):
        self.session = session
        self.rollback_calls = 0

    async def execute(self, statement):
        return self.session.execute(statement)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    def add(self, instance):
        self.session.add(instance)

    def add_all(self, instances):
        self.session.add_all(instances)

    async def flush(self):
        self.session.flush()

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.rollback_calls += 1
        self.session.rollback()

    @asynccontextmanager
    async def begin(self):
        try:
            yield self
            await self.commit()
        except BaseException:
            await self.rollback()
            raise


class ProfileAssetsApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_fk(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        self.owner = 11
        self.other_user = 22
        self.plan_id = uuid4()
        self.item_id = uuid4()
        self.expired_policy_id = uuid4()
        self.other_policy_id = uuid4()
        self.other_order_id = uuid4()
        self.other_claim_id = uuid4()

        with self.engine.begin() as connection:
            create_sqlite_tables(
                connection,
                tables=(
                    "users",
                    "products",
                    "product_underwriting_rules",
                    "premium_quotes",
                    "insurance_plans",
                    "insurance_plan_items",
                    "orders",
                    "policies",
                    "claims",
                ),
            )
            connection.execute(text("""
                INSERT INTO users (id, username, email) VALUES (:owner, 'owner', 'owner@example.com'), (:other, 'other', 'other@example.com')
            """), {"owner": self.owner, "other": self.other_user})

            connection.execute(text("""
                INSERT INTO products (id, name, clause_name, category, insurer, min_premium, status)
                VALUES
                    (1, '尊享医疗险', 'med.pdf', 'medical', '安康保险', 350.00, 'active'),
                    (2, '全能意外险', 'acc.pdf', 'accident', '平安财险', 136.00, 'active')
            """))
            connection.execute(text("""
                INSERT INTO insurance_plans
                    (id, user_id, plan_name, summary, insured_profile, annual_premium_budget, status)
                VALUES
                    (:plan_id, :owner, '个人医疗计划', '基础住院保障', '{"name": "林小安"}', 350.00, 'uninsured')
            """), {"plan_id": self.plan_id.hex, "owner": self.owner})
            connection.execute(text("""
                INSERT INTO insurance_plan_items
                    (id, plan_id, product_id, priority, recommendation_reason, annual_premium_budget, status)
                VALUES
                    (:item_id, :plan_id, 1, 1, '覆盖大额住院支出', 350.00, 'uninsured')
            """), {"item_id": self.item_id.hex, "plan_id": self.plan_id.hex})

            connection.execute(text("""
                INSERT INTO policies
                    (id, user_id, product_id, policy_number, status, effective_at, expires_at, premium_amount)
                VALUES
                    (:expired_pid, :owner, 2, 'POL-OLD-001', 'expired', '2024-01-01 00:00:00', '2025-01-01 00:00:00', 136.00),
                    (:other_pid, :other, 1, 'POL-OTHER-001', 'active', datetime('now','-1 year'), datetime('now','+1 year'), 350.00)
            """), {
                "expired_pid": self.expired_policy_id.hex,
                "other_pid": self.other_policy_id.hex,
                "owner": self.owner,
                "other": self.other_user,
            })
            connection.execute(text("""
                INSERT INTO orders
                    (id, user_id, order_number, items, quote_ids, total_premium, status)
                VALUES
                    (:other_oid, :other, 'ORD-OTHER-001', '[]', '[]', 350.00, 'completed')
            """), {"other_oid": self.other_order_id.hex, "other": self.other_user})
            connection.execute(text("""
                INSERT INTO claims
                    (id, user_id, policy_id, product_id, claim_number, claim_type, requested_amount, description, status)
                VALUES
                    (:other_cid, :other, :other_pid, 1, 'CLM-OTHER-001', 'medical', 500.00, '他人案件', 'reviewing')
            """), {
                "other_cid": self.other_claim_id.hex,
                "other": self.other_user,
                "other_pid": self.other_policy_id.hex,
            })

        self.session = AsyncSessionFacade(Session(self.engine, expire_on_commit=False))
        app = FastAPI()
        app.include_router(plan_router)
        app.include_router(policy_router)
        app.include_router(order_router)
        app.include_router(claim_router)
        app.include_router(profile_router)

        @app.exception_handler(ApplicationError)
        async def handle_application_error(request, exc):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        app.dependency_overrides[get_insurance_plan_service] = (
            lambda: build_insurance_plan_service(self.session)
        )
        app.dependency_overrides[get_policy_service] = lambda: build_policy_service(self.session)
        app.dependency_overrides[get_order_service] = lambda: OrderCheckoutUseCase(self.session)
        app.dependency_overrides[get_claim_service] = lambda: build_claim_service(self.session)
        app.dependency_overrides[get_profile_assets_usecase] = (
            lambda: ProfileAssetsUseCase(self.session)
        )
        app.dependency_overrides[get_current_user_id] = lambda: self.owner
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.session.close)

    def _seed_existing_assets(self):
        # 个人中心只读取已入库的资产。试算、下单、支付在订单接口测试中覆盖。
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO orders
                    (id, user_id, order_number, items, quote_ids, total_premium, status)
                VALUES
                    (:id, :owner, 'ORD-EXIST-002', '[{"product_name": "尊享医疗险"}]', '[]', 350, 'completed')
            """), {"id": uuid4().hex, "owner": self.owner})
            connection.execute(text("""
                INSERT INTO policies
                    (id, user_id, product_id, policy_number, status, effective_at, insured_name, premium_amount)
                VALUES
                    (:id, :owner, 1, 'POL-EXIST-002', 'active', '2026-01-01 00:00:00', '林小安', 350)
            """), {"id": uuid4().hex, "owner": self.owner})

    def test_existing_order_and_policy_list_and_detail(self):
        self._seed_existing_assets()
        orders = self.client.get("/api/v1/orders").json()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["status"], "completed")
        self.assertEqual(orders[0]["items"][0]["product_name"], "尊享医疗险")

        policies = self.client.get("/api/v1/policies").json()
        self.assertEqual(len(policies), 2)
        active_policy = next(p for p in policies if p["status"] == "active")
        self.assertEqual(active_policy["product_name"], "尊享医疗险")
        self.assertEqual(active_policy["insured_name"], "林小安")

        order_detail = self.client.get(f"/api/v1/orders/{orders[0]['id']}")
        self.assertEqual(order_detail.status_code, 200)

        policy_detail = self.client.get(f"/api/v1/policies/{active_policy['id']}")
        self.assertEqual(policy_detail.status_code, 200)
        self.assertEqual(policy_detail.json()["policy_number"], active_policy["policy_number"])

    def test_policies_orders_claims_enforce_user_isolation(self):
        for path, code in (
            (f"/api/v1/policies/{self.other_policy_id}", "POLICY_NOT_FOUND"),
            (f"/api/v1/policies/{uuid4()}", "POLICY_NOT_FOUND"),
            (f"/api/v1/orders/{self.other_order_id}", "ORDER_NOT_FOUND"),
            (f"/api/v1/orders/{uuid4()}", "ORDER_NOT_FOUND"),
            (f"/api/v1/claims/{self.other_claim_id}", "CLAIM_NOT_FOUND"),
            (f"/api/v1/claims/{uuid4()}", "CLAIM_NOT_FOUND"),
        ):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 404)
            self.assertEqual(res.json()["code"], code)

        self.assertEqual(self.client.get("/api/v1/orders").json(), [])
        self.assertEqual(self.client.get("/api/v1/claims").json(), [])

    def test_policy_dates_override_stale_active_status_in_lists_drafts_and_submission(self):
        service = build_claim_service(self.session)
        url = f'/api/v1/policies/{self.expired_policy_id}'
        for start, end, status in [('2020-01-01', '2021-01-01', 'expired'), ('2099-01-01', None, 'pending')]:
            with self.subTest(status=status):
                with self.engine.begin() as c:
                    c.execute(text("UPDATE policies SET status='active', effective_at=:start, expires_at=:end WHERE id=:id"),
                              {'start': start, 'end': end, 'id': self.expired_policy_id.hex})
                self.assertEqual(self.client.get(url).json()['status'], status)
                self.assertEqual(self.client.get('/api/v1/policies').json()[0]['status'], status)
                self.assertEqual(self.client.get('/api/v1/policies/page').json()['items'][0]['status'], status)
                data = ClaimCreate(policy_id=self.expired_policy_id, description='出险测试')
                with self.assertRaises(PolicyNotClaimableError):
                    asyncio.run(service.validate_claim_draft(self.owner, data))
                with self.assertRaises(PolicyNotClaimableError):
                    asyncio.run(service.create_or_get_claim_from_draft(user_id=self.owner, thread_id=uuid4(),
                                                                       draft_id=uuid4(), data=data))
                self.assertEqual(self.client.post('/api/v1/claims', json={**data.model_dump(mode='json'), 'client_request_id': str(uuid4())}).status_code, 409)

    def test_direct_claim_requires_request_id_and_replays_normalized_request(self):
        url = "/api/v1/claims"
        data = dict(policy_id=str(self.expired_policy_id), description="补报住院",
                    incident_at="2024-01-01T08:00:00+08:00", amount="100.00")
        self.assertEqual(self.client.post(url, json=data).status_code, 422)
        data["client_request_id"] = str(uuid4())
        first = self.client.post(url, json=data)
        self.assertEqual(first.status_code, 201, first.text)
        retry = self.client.post(url, json=dict(data, amount=100, incident_at="2024-01-01T00:00:00Z"))
        self.assertEqual(retry.json()["id"], first.json()["id"])
        conflict = self.client.post(url, json=dict(data, description="另一次住院"))
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(len(self.client.get(url).json()), 1)
        other = self.client.post(url, json=dict(data, client_request_id=str(uuid4())))
        self.assertNotEqual(other.json()["id"], first.json()["id"])

    def test_late_report_only_accepts_incidents_in_coverage_window(self):
        data = {'client_request_id': str(uuid4()), 'policy_id': str(self.expired_policy_id), 'description': '住院补报'}
        for incident in ['2024-01-01T07:59:59+08:00', '2025-01-01T08:00:00+08:00', '2099-01-01T00:00:00Z']:
            response = self.client.post('/api/v1/claims', json={**data, 'incident_at': incident})
            self.assertEqual(response.status_code, 409, response.text)
        incident = '2024-01-01T08:00:00+08:00'
        response = self.client.post('/api/v1/claims', json={**data, 'incident_at': incident})
        self.assertEqual(response.status_code, 201, response.text)
        result = self.client.get('/api/v1/claims/' + response.json()['id']).json()
        self.assertEqual(result['incident_at'], '2024-01-01T00:00:00Z')
        service = build_claim_service(self.session)
        draft = asyncio.run(service.validate_claim_draft(self.owner, ClaimCreate(**data, incident_at=incident)))
        self.assertIsNotNone(draft.incident_at)
        params = dict(user_id=self.owner, thread_id=uuid4(), draft_id=uuid4(), data=draft)
        created = asyncio.run(service.create_or_get_claim_from_draft(**params))
        self.assertEqual(created.incident_at, draft.incident_at)
        self.assertEqual(asyncio.run(service.create_or_get_claim_from_draft(**params)).id, created.id)

    def test_closed_policy_and_ambiguous_incident_time_are_not_accepted(self):
        data = {'client_request_id': str(uuid4()), 'policy_id': str(self.expired_policy_id), 'description': '理赔测试'}
        naive = self.client.post('/api/v1/claims', json={**data, 'incident_at': '2024-05-01T09:00:00'})
        self.assertEqual(naive.status_code, 422)
        with self.engine.begin() as c:
            c.execute(text("UPDATE policies SET status='terminated' WHERE id=:id"), {'id': self.expired_policy_id.hex})
        closed = self.client.post('/api/v1/claims', json={**data, 'incident_at': '2024-05-01T09:00:00Z'})
        self.assertEqual(closed.status_code, 409)
        self.assertEqual(self.client.get('/api/v1/claims').json(), [])

    def test_active_policy_rejects_incidents_before_start_and_in_the_future(self):
        self._seed_existing_assets()
        with self.engine.begin() as c:
            c.exec_driver_sql("UPDATE policies SET effective_at='2022-01-01' WHERE policy_number='POL-EXIST-002'")
        pid = next(p['id'] for p in self.client.get('/api/v1/policies').json() if p['policy_number']=='POL-EXIST-002')
        for instant in ('2021-12-31T23:59:59Z', '2099-01-01T00:00:00Z'):
            response = self.client.post('/api/v1/claims', json={'client_request_id': str(uuid4()), 'policy_id': pid, 'incident_at': instant, 'description': '住院'})
            self.assertEqual(response.status_code, 409, response.text)

    def test_create_claim_validates_active_policy_ownership_and_persists(self):
        # 1. 到期保单禁止报案
        expired_res = self.client.post(
            "/api/v1/claims",
            json={
                "client_request_id": str(uuid4()),
                "policy_id": str(self.expired_policy_id),
                "amount": 500,
                "description": "过期保单测试理赔",
            },
        )
        self.assertEqual(expired_res.status_code, 409)
        self.assertEqual(expired_res.json()["code"], "POLICY_NOT_CLAIMABLE")

        # 2. 他人保单禁止报案
        foreign_res = self.client.post(
            "/api/v1/claims",
            json={
                "client_request_id": str(uuid4()),
                "policy_id": str(self.other_policy_id),
                "description": "跨用户保单测试理赔",
            },
        )
        self.assertEqual(foreign_res.status_code, 404)
        self.assertEqual(foreign_res.json()["code"], "POLICY_NOT_FOUND")

        # 3. 投保生成有效保单后，可以成功发起理赔并查询
        self._seed_existing_assets()
        policies = self.client.get("/api/v1/policies").json()
        active_policy = next(p for p in policies if p["status"] == "active")

        created = self.client.post(
            "/api/v1/claims",
            json={
                "client_request_id": str(uuid4()),
                "policy_id": active_policy["id"],
                "amount": "1880.50",
                "description": "住院治疗医疗费用申请理赔",
            },
        )
        self.assertEqual(created.status_code, 201)
        body = created.json()
        self.assertEqual(body["status"], "submitted")
        self.assertEqual(body["claim_type"], "medical")
        self.assertEqual(body["policy_number"], active_policy["policy_number"])
        self.assertEqual(body["product_name"], "尊享医疗险")
        self.assertTrue(body["claim_number"].startswith("CLM-"))

        claims_list = self.client.get("/api/v1/claims").json()
        self.assertEqual(len(claims_list), 1)
        self.assertEqual(claims_list[0]["id"], body["id"])

        claim_detail = self.client.get(f"/api/v1/claims/{body['id']}")
        self.assertEqual(claim_detail.status_code, 200)
        self.assertEqual(claim_detail.json()["description"], "住院治疗医疗费用申请理赔")

    def test_reading_legacy_insured_plan_never_creates_orders_or_policies(self):
        # 模拟改动前就已经标为 insured 但未写 orders/policies 的历史方案项
        legacy_plan_id = uuid4()
        legacy_item_id = uuid4()
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO insurance_plans
                    (id, user_id, plan_name, summary, insured_profile, annual_premium_budget, status)
                VALUES
                    (:plan_id, :owner, '历史已投保方案', '重构前投保', '{"insured_name": "陈旧档"}', 136.00, 'insured')
            """), {"plan_id": legacy_plan_id.hex, "owner": self.owner})
            connection.execute(text("""
                INSERT INTO insurance_plan_items
                    (id, plan_id, product_id, priority, recommendation_reason, annual_premium_budget, status)
                VALUES
                    (:item_id, :plan_id, 2, 1, '历史意外险保障', 136.00, 'insured')
            """), {"item_id": legacy_item_id.hex, "plan_id": legacy_plan_id.hex})

        for resource, expected in (("policies", 1), ("orders", 0)):
            with self.subTest(resource=resource):
                url = f"/api/v1/{resource}"
                self.assertEqual(self.client.get(url + "/page").json()["total"], expected)
                self.assertEqual(len(self.client.get(url).json()), expected)
        self.assertEqual(self.session.session.scalar(text("SELECT count(*) FROM orders WHERE user_id=11")), 0)
        self.assertEqual(self.session.session.scalar(text("SELECT count(*) FROM policies WHERE user_id=11")), 1)

    def test_existing_legacy_policy_displays_chinese_relation_without_writing(self):
        # 模拟已有保单和订单记录，但早期入库时未识别到中文「关系」字段导致 insured_name 为 NULL
        rel_plan_id = uuid4()
        rel_item_id = uuid4()
        existing_policy_id = uuid4()
        app_no = f"APP-{rel_item_id.hex[:16].upper()}"
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO insurance_plans
                    (id, user_id, plan_name, summary, insured_profile, annual_premium_budget, status)
                VALUES
                    (:plan_id, :owner, '女朋友保障方案', '女性重疾医疗', '{"关系": "用户女朋友", "年龄": "23岁", "性别": "女"}', 985.00, 'insured')
            """), {"plan_id": rel_plan_id.hex, "owner": self.owner})
            connection.execute(text("""
                INSERT INTO insurance_plan_items
                    (id, plan_id, product_id, priority, recommendation_reason, annual_premium_budget, status)
                VALUES
                    (:item_id, :plan_id, 1, 1, '覆盖住院医疗', 255.00, 'insured')
            """), {"item_id": rel_item_id.hex, "plan_id": rel_plan_id.hex})
            connection.execute(text("""
                INSERT INTO orders
                    (id, user_id, order_number, idempotency_key, items, quote_ids, total_premium, status)
                VALUES
                    (:oid, :owner, 'ORD-EXIST-001', :idem_key, '[]', '[]', 255.00, 'completed')
            """), {
                "oid": uuid4().hex,
                "owner": self.owner,
                "idem_key": f"plan-item:{rel_plan_id}:{rel_item_id}",
            })
            connection.execute(text("""
                INSERT INTO policies
                    (id, user_id, product_id, policy_number, application_no, status, effective_at, holder_name, insured_name, premium_amount)
                VALUES
                    (:pid, :owner, 1, 'POL-EXIST-001', :app_no, 'active', '2026-12-11 00:00:00', NULL, NULL, 255.00)
            """), {
                "pid": existing_policy_id.hex,
                "owner": self.owner,
                "app_no": app_no,
            })

        policies = self.client.get("/api/v1/policies").json()
        target = next(p for p in policies if p["id"] == str(existing_policy_id))
        self.assertEqual(target["insured_name"], "用户女朋友")
        self.assertIsNone(target["holder_name"])
        self.assertEqual(target["policy_snapshot"]["insured_profile"]["年龄"], "23岁")
        detail = self.client.get(f"/api/v1/policies/{existing_policy_id}").json()
        self.assertEqual(detail, target)
        persisted = self.session.session.execute(text(
            "SELECT insured_name, policy_snapshot FROM policies WHERE id=:id"
        ), {"id": existing_policy_id.hex}).one()
        self.assertEqual(tuple(persisted), (None, None))

    def test_paged_endpoints_return_page_result_and_isolate_users(self):
        # 加入已有的第二份保单，使当前用户有 2 份（1 active + 1 expired），他人保单不计入。
        self._seed_existing_assets()
        first = self.client.get("/api/v1/policies/page?page=1&page_size=1")
        self.assertEqual(first.status_code, 200)
        body = first.json()
        self.assertEqual(set(body), {"items", "page", "page_size", "total"})
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 1)
        self.assertEqual(body["total"], 2)
        self.assertEqual(len(body["items"]), 1)

        second = self.client.get("/api/v1/policies/page?page=2&page_size=1").json()
        self.assertEqual(second["page"], 2)
        self.assertEqual(second["total"], 2)
        self.assertEqual(len(second["items"]), 1)
        self.assertNotEqual(body["items"][0]["id"], second["items"][0]["id"])

        # 第三页越界：total 不变、items 为空。
        third = self.client.get("/api/v1/policies/page?page=3&page_size=1").json()
        self.assertEqual(third["total"], 2)
        self.assertEqual(third["items"], [])

        # 订单分页：已有 1 单，他人的订单隔离。
        orders = self.client.get("/api/v1/orders/page?page=1&page_size=10").json()
        self.assertEqual(orders["total"], 1)
        self.assertEqual(len(orders["items"]), 1)

        # 方案分页：当前用户 1 个方案。
        plans = self.client.get("/api/v1/insurance-plans/page?page=1&page_size=10").json()
        self.assertEqual(plans["total"], 1)

    def test_paged_endpoints_reject_invalid_pagination(self):
        for query in ("page=0", "page=-1", "page=abc", "page=1&page_size=0", "page=1&page_size=101"):
            res = self.client.get(f"/api/v1/policies/page?{query}")
            self.assertEqual(res.status_code, 422, msg=query)

    def test_profile_summary_counts_all_user_assets_and_open_tickets(self):
        self._seed_existing_assets()
        HumanHandoffTicket.__table__.create(self.engine, checkfirst=True)
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO human_handoff_tickets
                    (id, user_id, thread_id, draft_id, category, reason, contact_name, contact_phone, status)
                VALUES
                    (:t1, :owner, :th1, :d1, '理赔咨询', '咨询理赔材料', '林小安', '13800138001', 'pending'),
                    (:t2, :owner, :th2, :d2, '保单变更', '补充信息', '林小安', '13800138001', 'in_progress'),
                    (:t3, :owner, :th3, :d3, '已完成', '历史工单', '林小安', '13800138001', 'resolved'),
                    (:t4, :other, :th4, :d4, '他人', '他人待办', '陈大山', '13800138002', 'pending')
            """), {
                "t1": uuid4().hex, "th1": uuid4().hex, "d1": uuid4().hex,
                "t2": uuid4().hex, "th2": uuid4().hex, "d2": uuid4().hex,
                "t3": uuid4().hex, "th3": uuid4().hex, "d3": uuid4().hex,
                "t4": uuid4().hex, "th4": uuid4().hex, "d4": uuid4().hex,
                "owner": self.owner, "other": self.other_user,
            })

        res = self.client.get("/api/v1/profile/summary")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json(), {
            "policies_total": 2,
            "active_policies_count": 1,
            "orders_total": 1,
            "plans_total": 1,
            "claims_total": 0,
            "tickets_total": 3,
            "open_tickets_count": 2,
        })


if __name__ == "__main__":
    unittest.main()
