# frontend

React + TypeScript + Ant Design 保险商城和智能顾问前端。

## 本地运行

```powershell
npm install
npm run dev
```

访问：

```text
http://localhost:5173
```

## 常用脚本

```powershell
node --experimental-strip-types --test tests/*.test.ts  # 运行前端单元测试
npm run lint   # ESLint 代码检查
npm run build  # TypeScript 类型检查 + Vite 生产构建
```

## 登录与鉴权

前端通过 `AuthModal` 对接后端 `/api/v1/auth/register` 与 `/api/v1/auth/login`，将 `accessToken` 与用户信息保存在 `localStorage`（键 `insurance-mall-auth-v3`），所有受保护业务请求与 SSE 对话均携带 `Authorization: Bearer <token>`，并在启动时通过 `/api/v1/auth/me` 校验登录态有效性。

## 后端地址配置

本地开发默认代理到 `http://127.0.0.1:8001`。如需覆盖，复制 `.env.example` 为 `.env.local` 后修改 `VITE_BACKEND_HOST` 和 `VITE_BACKEND_PORT`。

容器运行时通过 `BACKEND_HOST` 和 `BACKEND_PORT` 配置 Nginx 代理目标，默认值为 `backend:8001`。
