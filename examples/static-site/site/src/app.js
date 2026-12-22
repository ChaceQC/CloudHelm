import { edition, tip, help } from "./edition.js";

const isHelp = location.pathname === "/help";
document.querySelector("main h2").textContent = isHelp ? "使用帮助" : "观星提示";
document.querySelector("main p").textContent = isHelp ? help : tip;
document.querySelector("main small").textContent = edition;
