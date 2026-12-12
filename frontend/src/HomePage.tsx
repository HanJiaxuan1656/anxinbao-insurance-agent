import {
  AuditOutlined,
  CalculatorOutlined,
  CustomerServiceOutlined,
  LoginOutlined,
  SafetyCertificateOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { Alert, Button, Empty, Modal, Pagination, Segmented, Skeleton } from 'antd';
import { useEffect, useState } from 'react';

import { listProductsPage } from './api';
import { AuthModal } from './AuthModal';
import { CATEGORY_LABELS } from './categoryLabels';
import {
  DEFAULT_PAGE,
  PRODUCT_PAGE_SIZE,
  PRODUCT_PAGE_SIZE_OPTIONS,
  clampPage,
} from './paginationState';
import { ProductCard } from './ProductCard';
import type { AuthSession, InsuranceCategory, Product } from './types';

type CategoryFilter = InsuranceCategory | 'all';

const CATEGORY_OPTIONS: Array<{ label: string; value: CategoryFilter }> = [
  { label: '全部', value: 'all' },
  { label: '医疗险', value: 'medical' },
  { label: '重疾险', value: 'critical_illness' },
  { label: '寿险', value: 'life' },
  { label: '意外险', value: 'accident' },
];

interface HomePageProps {
  session: AuthSession | null;
  initialAuthTarget?: string | null;
  onAuthenticated: (session: AuthSession) => void;
  onLogout: () => void;
  onConsult: () => void;
  onProfile: () => void;
  onNavigate?: (path: string) => void;
}

export function HomePage({
  session,
  initialAuthTarget = null,
  onAuthenticated,
  onLogout,
  onConsult,
  onProfile,
  onNavigate,
}: HomePageProps) {
  const [category, setCategory] = useState<CategoryFilter>('all');
  const [products, setProducts] = useState<Product[]>([]);
  const [page, setPage] = useState(DEFAULT_PAGE);
  const [pageSize, setPageSize] = useState(PRODUCT_PAGE_SIZE);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [authOpen, setAuthOpen] = useState(initialAuthTarget !== null);
  const [redirectAfterLogin, setRedirectAfterLogin] = useState<string | null>(
    initialAuthTarget,
  );
  const [selectedProduct, setSelectedProduct] = useState<Product | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    listProductsPage(category, { page, page_size: pageSize }, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setProducts(result.items);
        setTotal(result.total);
        // 筛选后总数变小导致当前页越界时，回退到最后一页并重新加载。
        const clamped = clampPage(result.page, result.total, result.page_size);
        if (clamped !== page) setPage(clamped);
      })
      .catch((reason) => {
        if (reason instanceof DOMException && reason.name === 'AbortError') return;
        if (controller.signal.aborted) return;
        setError(reason instanceof Error ? reason.message : '产品加载失败');
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [category, page, pageSize, reloadKey]);

  function changeCategory(nextCategory: CategoryFilter) {
    setCategory(nextCategory);
    setPage(DEFAULT_PAGE);
  }

  function changePage(nextPage: number, nextSize?: number) {
    // antd 在切换每页条数时同样触发 onChange；此时重置到第 1 页，避免页码越界。
    if (nextSize !== undefined && nextSize !== pageSize) {
      setPageSize(nextSize);
      setPage(DEFAULT_PAGE);
      return;
    }
    setPage(nextPage);
  }

  function openAuth(target: string | null = null) {
    setRedirectAfterLogin(target);
    setAuthOpen(true);
  }

  function consult() {
    if (session) {
      onConsult();
      return;
    }
    openAuth('/advisor');
  }

  function quoteProduct(product: Product) {
    const target = `/apply?product_id=${encodeURIComponent(String(product.id))}&from=home`;
    setSelectedProduct(null);
    if (session) {
      onNavigate?.(target);
      return;
    }
    openAuth(target);
  }

  function openProfile() {
    if (session) {
      onProfile();
      return;
    }
    openAuth('/profile');
  }

  function authenticated(nextSession: AuthSession) {
    onAuthenticated(nextSession);
    setAuthOpen(false);
    if (redirectAfterLogin === '/advisor') onConsult();
    else if (redirectAfterLogin === '/profile') onProfile();
    else if (redirectAfterLogin) onNavigate?.(redirectAfterLogin);
    setRedirectAfterLogin(null);
  }

  return (
    <div className="page-shell">
      <header className="site-header">
        <div className="site-header__inner">
          <a className="brand" href="/" aria-label="安心保首页">
            <span className="brand__mark"><SafetyCertificateOutlined /></span>
            <span><strong>安心保</strong><small>保险优选平台</small></span>
          </a>
          <nav className="site-nav" aria-label="主导航">
            <a className="is-active" href="#products">保险产品</a>
            <a href="#service">服务保障</a>
          </nav>
          <div className="site-actions">
            <Button
              className="site-workbench-btn"
              type="text"
              icon={<AuditOutlined />}
              onClick={() => onNavigate?.('/agent/tickets')}
            >
              客服工作台
            </Button>
            {session ? (
              <>
                <span className="user-name">{session.user.displayName || session.user.username}</span>
                <Button
                  className="site-profile-btn"
                  icon={<UserOutlined />}
                  onClick={openProfile}
                >
                  个人中心
                </Button>
                <Button type="text" onClick={onLogout}>退出</Button>
              </>
            ) : (
              <>
                <Button
                  className="site-profile-btn"
                  type="text"
                  icon={<UserOutlined />}
                  onClick={openProfile}
                >
                  个人中心
                </Button>
                <Button type="text" icon={<LoginOutlined />} onClick={() => openAuth()}>
                  登录
                </Button>
              </>
            )}
          </div>
        </div>
      </header>

      <main>
        <section className="intro-band">
          <div>
            <h1>选对保障，更从容地面对生活</h1>
            <p>汇集多家保险公司产品，按需求清晰比较，保费以实际试算结果为准。</p>
          </div>
          <Button type="primary" ghost icon={<CustomerServiceOutlined />} onClick={consult}>
            让顾问帮我选
          </Button>
        </section>

        <section className="products-section" id="products">
          <div className="products-heading">
            <div>
              <h2>保险产品</h2>
              <p>根据保障需求选择合适的产品类型</p>
            </div>
            <span>{loading ? '正在加载' : `共 ${total} 款产品`}</span>
          </div>
          <div className="category-filter" aria-label="按保险类型筛选">
            <Segmented<CategoryFilter>
              value={category}
              options={CATEGORY_OPTIONS}
              onChange={changeCategory}
            />
          </div>

          {error ? (
            <Alert
              className="products-alert"
              type="error"
              showIcon
              message="产品加载失败"
              description={error}
              action={<Button onClick={() => setReloadKey((value) => value + 1)}>重新加载</Button>}
            />
          ) : null}

          {loading ? (
            <div className="product-grid" aria-label="产品加载中">
              {Array.from({ length: 6 }, (_, index) => (
                <div className="product-skeleton" key={index}><Skeleton active /></div>
              ))}
            </div>
          ) : products.length ? (
            <div className="product-grid">
              {products.map((product) => (
                <ProductCard key={product.id} product={product} onView={setSelectedProduct} />
              ))}
            </div>
          ) : (
            <Empty description="该类型暂时没有可展示的产品" />
          )}
          <div className="products-pagination">
            <Pagination
              current={page}
              pageSize={pageSize}
              total={total}
              showSizeChanger
              pageSizeOptions={PRODUCT_PAGE_SIZE_OPTIONS}
              showTotal={(count) => `共 ${count} 款产品`}
              onChange={changePage}
            />
          </div>
        </section>

        <section className="service-strip" id="service">
          <div><strong>多家产品</strong><span>覆盖常见保障需求</span></div>
          <div><strong>信息清晰</strong><span>条款重点集中展示</span></div>
          <div><strong>顾问协助</strong><span>按预算和需求组合建议</span></div>
        </section>
      </main>

      <footer className="site-footer">
        保险产品信息仅供参考，具体保障责任以保险合同和实际投保页面为准。
        <a
          href="/agent/tickets"
          onClick={(event) => {
            event.preventDefault();
            onNavigate?.('/agent/tickets');
          }}
        >
          进入客服与理赔工作台
        </a>
      </footer>

      <AuthModal
        open={authOpen}
        onCancel={() => {
          setAuthOpen(false);
          setRedirectAfterLogin(null);
        }}
        onSuccess={authenticated}
      />

      <Modal
        open={selectedProduct !== null}
        title={selectedProduct?.name}
        footer={[
          <Button key="close" onClick={() => setSelectedProduct(null)}>关闭</Button>,
          selectedProduct ? (
            <Button
              key="quote"
              icon={<CalculatorOutlined />}
              onClick={() => quoteProduct(selectedProduct)}
            >
              保费试算
            </Button>
          ) : null,
          <Button key="consult" type="primary" onClick={consult}>咨询顾问</Button>,
        ]}
        onCancel={() => setSelectedProduct(null)}
        width={620}
      >
        {selectedProduct ? (
          <div className="product-detail">
            {selectedProduct.description ? <p>{selectedProduct.description}</p> : null}
            <dl>
              <div><dt>承保公司</dt><dd>{selectedProduct.insurer}</dd></div>
              <div><dt>保险类型</dt><dd>{CATEGORY_LABELS[selectedProduct.category]}</dd></div>
              <div>
                <dt>适合人群</dt>
                <dd>{selectedProduct.target_group ?? '以保险条款及投保须知为准'}</dd>
              </div>
              <div>
                <dt>保费参考</dt>
                <dd>
                  {selectedProduct.min_premium !== null && selectedProduct.min_premium !== undefined
                    ? `¥${selectedProduct.min_premium.toLocaleString('zh-CN')} 起/年`
                    : '以实际试算结果为准'}
                </dd>
              </div>
            </dl>
            {selectedProduct.highlights && selectedProduct.highlights.length > 0 ? (
              <>
                <h4>产品亮点</h4>
                <ul>{selectedProduct.highlights.map((item) => <li key={item}>{item}</li>)}</ul>
              </>
            ) : null}
          </div>
        ) : null}
      </Modal>
    </div>
  );
}
