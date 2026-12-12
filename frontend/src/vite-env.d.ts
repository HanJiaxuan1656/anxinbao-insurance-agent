/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_DEMO_ACCOUNT?: string;
  readonly VITE_DEMO_PASSWORD?: string;
  readonly VITE_AGENT_TICKET_KEY?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
