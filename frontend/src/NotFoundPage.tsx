import { Button, Result } from 'antd';

interface NotFoundPageProps {
  onBackHome: () => void;
}

export function NotFoundPage({ onBackHome }: NotFoundPageProps) {
  return (
    <div className="not-found-page">
      <Result
        status="404"
        title="404"
        subTitle="抱歉，您访问的页面不存在或链接已失效。"
        extra={
          <Button type="primary" onClick={onBackHome}>
            返回保险商城首页
          </Button>
        }
      />
    </div>
  );
}
