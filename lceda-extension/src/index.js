/**
 * SpicePilot 嘉立创 EDA 专业版 (EasyEDA Pro) 原生扩展入口
 * registerFn 函数名与 extension.json 中 headerMenus 严格一一对应
 */

const PANEL_ID = "spicepilot-ai-sim-panel";
const PANEL_PATH = "/iframe/panel.html";

function getEda() {
  return typeof eda !== "undefined" ? eda : globalThis.eda;
}

function toast(msg, type = 2) {
  const api = getEda();
  try {
    if (api && api.sys_ToastMessage && typeof api.sys_ToastMessage.showMessage === "function") {
      api.sys_ToastMessage.showMessage(msg, type);
      return;
    }
  } catch (_err) {
    // ignore
  }
  console.log("[SpicePilot]", msg);
}

function activate() {
  console.log("[SpicePilot] Extension activated inside LCEDA Pro.");
}

async function openSpicePilotPanel() {
  const api = getEda();
  if (!api || !api.sys_IFrame) {
    toast("未检测到嘉立创 EDA 专业版运行时环境（eda.sys_IFrame）。");
    return;
  }
  toast("正在打开 SpicePilot AI 闭环仿真与根因诊断面板...");
  await api.sys_IFrame.openIFrame(PANEL_PATH, 1120, 760, PANEL_ID);
}

async function quickCaptureAndSim() {
  const api = getEda();
  if (!api || !api.sys_IFrame) {
    toast("未检测到嘉立创 EDA 专业版运行时环境。");
    return;
  }
  toast("打开 SpicePilot 并自动读取当前原理图拓扑...");
  await api.sys_IFrame.openIFrame(`${PANEL_PATH}?autocapture=1`, 1120, 760, PANEL_ID);
}

async function aboutSpicePilot() {
  const api = getEda();
  const content = [
    "SpicePilot v1.0.0 — 嘉立创 EDA 专业版 AI 辅助电路仿真扩展",
    "",
    "核心能力：",
    "1. 直接读取当前原理图拓扑，自动补全并校验缺失 SPICE 器件模型；",
    "2. 支持 DeepSeek / GPT / Gemini 三大模型闭环调参与 SciPy 物理自动寻优；",
    "3. 极限温度(-40~125°C)/负载/容差边界搜索与根因器件/网络节点定位；",
    "4. 支持在原理图画布一键高亮根因器件、一键回写优化参数并导出可复现工程包。",
    "",
    "使用前请在本机双击 start_lceda_bridge.bat（或运行 spicepilot bridge）启动本地 ngspice 桥接服务（默认 http://127.0.0.1:18765）。"
  ].join("\n");

  try {
    if (api && api.sys_Dialog && typeof api.sys_Dialog.showInformationMessage === "function") {
      await api.sys_Dialog.showInformationMessage(content, "关于 SpicePilot AI 辅助电路仿真");
      return;
    }
  } catch (_err) {
    // fallback to toast
  }
  toast(content);
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    activate,
    openSpicePilotPanel,
    quickCaptureAndSim,
    aboutSpicePilot,
  };
}
if (typeof globalThis !== "undefined") {
  globalThis.activate = activate;
  globalThis.openSpicePilotPanel = openSpicePilotPanel;
  globalThis.quickCaptureAndSim = quickCaptureAndSim;
  globalThis.aboutSpicePilot = aboutSpicePilot;
}
