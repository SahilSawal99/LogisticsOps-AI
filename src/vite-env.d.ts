/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Where the backend lives. Empty means same origin. */
  readonly VITE_API_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
