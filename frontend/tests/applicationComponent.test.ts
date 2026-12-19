import assert from 'node:assert/strict';
import test from 'node:test';
import { componentHarness, jsonResponse } from './componentHarness.ts';

test('投保表单要求其它证件主动选择性别，身份证显示自动识别并清除之前的声明', async () => {
  const orders = [];
  const answers = { 'insured.age': 30, 'insured.gender': 'female' };
  const schema = {
    product_id: 1, product_name: '测试寿险', category: 'life', insurer: '演示公司', scenario: 'premium_by_coverage',
    schema_id: null, schema_version: 'v1', source: 'configured', title: '测试报价', health_disclosure_required: false,
    fields: [
      { key: 'insured.age', label: '年龄', type: 'integer', required: true, min: 18, max: 60 },
      { key: 'insured.gender', label: '性别', type: 'select', required: true, options: [{ value: 'male', label: '男' }, { value: 'female', label: '女' }] },
    ], plan_options: [], rules: [], default_answers: answers,
  };
  const quote = {
    id: 'quote1', product_id: 1, product_name: '测试寿险', category: 'life', insurer: '演示公司', pricing_mode: 'demo_formula', schema_version: 'v1',
    total_premium: '100', currency: 'CNY', answers, breakdown: [], mode_description: '演示报价', notes: [],
    expires_at: '2099-12-17T00:00:00Z', created_at: '2026-12-17T00:00:00Z', expired: false, health_disclosure_required: false,
  };
  const app = componentHarness({
    window: { location: { pathname: '/apply', search: '?product_id=1&from=home' } },
    fetch: async (url, init = {}) => {
      if (url === '/api/v1/products/1') return jsonResponse({ id: 1, name: '测试寿险', category: 'life' });
      if (url.includes('/pricing-schema')) return jsonResponse(schema);
      if (url === '/api/v1/quotes') return jsonResponse(quote);
      if (url === '/api/v1/orders') { orders.push(JSON.parse(init.body)); return jsonResponse({ message: 'test finished' }, 422); }
      throw new Error('Unexpected request: ' + url);
    },
  });
  const { ApplicationPage } = app.load('ApplicationPage.tsx');
  let view;
  await app.renderer.act(async () => {
    view = app.renderer.create(app.React.createElement(ApplicationPage, {
      session: { accessToken: 'synthetic', user: { id: 1, username: 'test', email: 'test@example.test', displayName: '林小安' } },
      onBack() {}, onManualReview() {}, onSessionExpired() {},
    }));
  });
  const text = (node) => node.children.map((child) => typeof child === 'string' ? child : text(child)).join('');
  const click = (label) => app.renderer.act(async () => { view.root.findAllByType('Button').find((node) => text(node) === label).props.onClick(); });
  const changeInput = (placeholder, value) => app.renderer.act(async () => {
    view.root.findAllByType('Input').find((node) => node.props.placeholder === placeholder).props.onChange({ target: { value } });
  });
  const genderField = () => view.root.findAllByType('Select').find((node) => node.props['aria-label'] === '被保人性别');
  try {
    await click('计算保费');
    await click('下一步');
    await app.renderer.act(async () => { view.root.findByType('Checkbox').props.onChange({ target: { checked: true } }); });
    await click('下一步');
    await changeInput('18位身份证号或6-24位证件号', 'PASS123456');
    await changeInput('请输入11位手机号', '13800138000');
    const year = Number(new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Shanghai', year: 'numeric' }).format(new Date()));
    await app.renderer.act(async () => { view.root.findAllByType('Input').find((node) => node.props.type === 'date').props.onChange({ target: { value: (year - 30) + '-01-01' } }); });
    assert.equal(genderField().props.value, undefined);
    await click('提交核保并生成订单');
    assert.equal(orders.length, 0);
    assert.equal(view.root.findAllByType('Alert').some((node) => /填写被保人性别/.test(node.props.message)), true);
    await app.renderer.act(async () => { genderField().props.onChange('female'); });
    await click('提交核保并生成订单');
    assert.equal(orders[0].insured.gender, 'female');
    await changeInput('18位身份证号或6-24位证件号', '110101' + (year - 30) + '01011234');
    assert.equal(genderField(), undefined);
    assert.match(text(view.root), /男（根据居民身份证识别）/);
    await click('提交核保并生成订单');
    assert.equal(orders.length, 1);
    await changeInput('18位身份证号或6-24位证件号', 'PASS654321');
    assert.equal(genderField().props.value, undefined);
  } finally { app.renderer.act(() => view.unmount()); }
});
