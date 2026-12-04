/// <reference types="vite/client" />
declare module "*.vue" {
  import type { DefineComponent } from "vue";
  const component: DefineComponent<object, object, unknown>;
  export default component;
}
interface ImportMetaEnv {
  /** Client base URL, e.g. https://chat.eng.corp.example/chat */
  readonly VITE_HOMESERVER_URL: string;
}
