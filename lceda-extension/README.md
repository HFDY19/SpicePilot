# SpicePilot 嘉立创 EDA 专业版扩展插件 (`.eext`)

本目录包含可直接安装进 **嘉立创 EDA 专业版 (EasyEDA Pro ≥ 2.2.0)** 的原生扩展插件，让硬件工程师无需切换外部网页，直接在嘉立创原理图编辑器内部完成：

1. **原理图拓扑直读**：通过 `eda.sch_PrimitiveComponent.getAll()` 与 `getAllPinsByPrimitiveId()` 直接采集当前原理图全部器件、图元 ID、型号与引脚网络；
2. **缺失 SPICE 模型自动补全校验**：自动识别 `LM358DR`、`SS34-E3`、`TL072`、`2N7002` 等器件并补全内置 ngspice 模型；
3. **一句话目标 → 多工况仿真 + 极限边界搜索**：自动构建 AC/瞬态/蒙特卡洛/参数扫描，精准搜寻极限温度（-40~125°C）、负载与容差边界；
4. **画布双向联动**：
   - 点击 **「🎯 在原理图高亮」**：调用 `eda.sch_SelectControl.doCrossProbeSelect()` 直接在嘉立创原理图画布中定位并高亮根因器件与敏感网络；
   - 点击 **「✍️ 一键回写参数到原理图」**：调用 `eda.sch_PrimitiveComponent.modify()` 将闭环验证通过的 E24/E96 器件参数直接写回当前打开的原理图；
5. **多模型支持**：原生接入 **DeepSeek / GPT / Gemini** 三大模型（及免 API Key 的 SciPy+ngspice 物理自动寻优）。

## 安装与使用步骤

1. **启动本地仿真与 AI 桥接服务**（类似嘉立创官方 `lceda-pro-sim` 本地服务）：
   在项目根目录双击 `start_lceda_bridge.bat`，或命令行执行：
   ```powershell
   spicepilot bridge --port 18765
   ```
2. **导入 `.eext` 插件到嘉立创 EDA 专业版**：
   - 打开 **嘉立创 EDA 专业版** → 顶部菜单 **「设置」→「扩展」→「扩展管理器」** → 点击 **「导入扩展」**；
   - 选择 `lceda-extension/dist/spicepilot-lceda.eext` 完成安装。
3. **在原理图中使用**：
   - 打开任意原理图 → 点击顶部菜单 **「SpicePilot AI仿真」→「打开 AI 闭环仿真与根因诊断面板」**；
   - 点击 **「📥 读取当前原理图拓扑」** → 输入一句话验证目标 → 运行全流程诊断、高亮定位根因、回写参数并导出可复现仿真工程 `.zip`！

## 重新打包 `.eext`

```powershell
python lceda-extension/scripts/build_eext.py
```
