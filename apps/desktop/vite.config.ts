import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const APP_CORE_PATHS = [
  "/src/api.ts",
  "/src/useHub.ts",
  "/src/hub/",
  "/src/lib/",
  "/src/components/Icons.tsx",
  "/src/components/Primitives.tsx",
  "/src/components/ModalShell.tsx",
  "/src/components/ConfirmDialog.tsx",
  "/src/components/MarkdownView.tsx",
  "/src/components/DiffViewer.tsx",
  "/src/components/ResizablePane.tsx",
  "/src/components/ErrorBoundary.tsx",
];

export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          const normalized = id.replace(/\\/g, "/");
          if (normalized.includes("node_modules")) {
            if (normalized.includes("react-dom") || normalized.includes("react")) return "vendor-react";
            if (normalized.includes("@tauri-apps")) return "vendor-tauri";
            return "vendor";
          }
          // 仅将纯底层无业务依赖的公共模块抽入 app-core，其余业务页面沿 React.lazy 边界自然分包，
          // 既避免单 chunk 超过 500 kB，又杜绝跨业务复用的循环分包告警。
          if (APP_CORE_PATHS.some(segment => normalized.includes(segment))) {
            return "app-core";
          }
          return undefined;
        },
      },
    },
  },
});
