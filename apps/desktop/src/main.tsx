import ReactDOM from "react-dom/client";
import App from "./App";
import { installDesktopChromeGuards } from "./lib/desktopChrome";

installDesktopChromeGuards();

ReactDOM.createRoot(document.getElementById("root")!).render(<App/>);
