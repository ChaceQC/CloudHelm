import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules")) {
            if (id.includes("react-dom") || id.includes("react")) return "vendor-react";
            if (id.includes("@tauri-apps")) return "vendor-tauri";
            return "vendor";
          }
          if (id.includes("/src/Agent") || id.includes("\\src\\Agent")
              || id.includes("/components/Agent") || id.includes("\\components\\Agent")
              || id.includes("WorkspaceControlDrawer") || id.includes("HumanWorkspaceEditor")
              || id.includes("WorkPlanPanel") || id.includes("CompositionPanel")) {
            return "feature-agent";
          }
          if (id.includes("Incident") || id.includes("EnvironmentProbes") || id.includes("NotificationPolicy")) {
            return "feature-operations";
          }
          if (id.includes("Plan") || id.includes("Delivery") || id.includes("Remote") || id.includes("DeployHub")) {
            return "feature-delivery";
          }
          if (id.includes("ModelConfig") || id.includes("ModelItemEditor")) {
            return "feature-models";
          }
          return undefined;
        },
      },
    },
  },
});
