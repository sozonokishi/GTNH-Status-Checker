/// <reference types="vite/client" />

interface ImportMetaEnv {
  // Optional override of the API origin (e.g. a local backend). Default: the Render URL in src/dashboard/api.ts.
  readonly VITE_API_BASE?: string
}
interface ImportMeta {
  readonly env: ImportMetaEnv
}
