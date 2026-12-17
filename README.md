# SpicePilot — 嘉立创 EDA 专业版 AI 辅助电路仿真与根因诊断插件

> **#嘉立创EDA AI生态热身赛**

**SpicePilot** 是一款原生接入 **嘉立创 EDA 专业版 (EasyEDA Pro)** 的 AI 辅助电路仿真、极限边界搜索与闭环调参工具（提供标准 **`.eext` 嘉立创扩展插件** + **16 工具 MCP Server** + **Agent Skill** + **CLI**），原生直连本机嘉立创 EDA 自带的 `ngspice.dll` 物理仿真引擎，并支持 **DeepSeek (DS) / OpenAI (GPT) / Google Gemini** 三大模型一键切换与同台对比。

---

## 一、为什么做 SpicePilot（痛点与挑战目标）

硬件工程师在嘉立创 EDA 完成原理图设计后，手动导出网表、寻找缺失的 SPICE 器件模型、配置激励源与仿真指令、反复扫描温度/负载/容差边界并定位越界器件十分耗时；而纯大模型问答缺少真实物理仿真闭环，容易产生参数幻觉。

SpicePilot 直接在 **嘉立创 EDA 专业版原理图界面内部** 打通完整物理闭环：
1. **原理图拓扑直读**：通过官方 `eda.sch_PrimitiveComponent.getAll()` 与 `getAllPinsByPrimitiveId()` 直接抓取当前打开原理图的器件、图元 ID (`primitiveId`)、器件型号与引脚网络；
2. **SPICE 器件模型自动补全校验**：内置 28+ 经过 `ngspice` 实测校验的运放（`LM358`/`TL072`/`NE5532`/`OPA2134`）、二极管（`SS34`/`1N5819`/`1N4148`）、BJT、MOSFET 与 LDO 模型库，自动识别 `LM358DR → LM358`、`SS34-E3 → SS34` 等封装后缀并补全校验；
3. **一句话目标 → 多工况仿真**：自动构建 AC、瞬态、参数扫描、蒙特卡洛容差良率（Yield / Cpk）分析；
4. **极限边界搜索与根因定位**：对 **温度（-40°C~125°C，含真实阻容温漂）**、**负载（Rload）** 与 **容差最坏角** 执行二分边界搜索与 OAT 灵敏度归因，将越界根因精准定位到**具体器件位号、嘉立创 `primitiveId` 与敏感网络节点**；
5. **嘉立创画布双向联动与工程交付**：
   - 点击 **「🎯 在原理图高亮」**：调用 `eda.sch_SelectControl.doCrossProbeSelect()` 直接在嘉立创原理图画布高亮根因器件与网络；
   - 点击 **「✍️ 一键回写参数到原理图」**：调用 `eda.sch_PrimitiveComponent.modify()` 将闭环验证通过的 E24/E96 标准器件参数写回原理图；
   - 一键打包交付 **可复现仿真工程 `.zip`**（含 `initial.cir`、`final.cir`、`models.lib`、`topology.json`、对比波形 PNG、边界/根因图 PNG、`bom_eco.csv`、`report.md`、`reproduce.py`）。

---

## 二、目标验收表（对照官方挑战目标逐项核验）

| 挑战目标条目 | 实现模块与机制 | 复现验证命令 / 入口 | 实测验收结果 | 状态 |
|---|---|---|---|---|
| **1. 原生接入嘉立创 EDA 专业版** | [lceda-extension/](lceda-extension/) 原生 `.eext` 插件（`headerMenus` + `eda.sys_IFrame` + `sch_PrimitiveComponent` + `sch_SelectControl`）+ `spicepilot bridge` 本地桥接（含随机启动 Token + Origin 白名单防 CSRF） | 导入 `lceda-extension/dist/spicepilot-lceda.eext` 并双击 `start_lceda_bridge.bat` | `extension.json` / `dist/index.js` / `iframe/panel.html` 打包通过，零 JS 报错，支持直读/高亮/合并属性回写 | ✅ 已完成 |
| **2. 自动解析嘉立创原理图拓扑** | [lceda_topology.py](spicepilot/spice/lceda_topology.py) 支持插件实时 JSON、导出网表 JSON 与 `.epro` 解析，兼容 `1MΩ→1meg` / `4K7` / `100nF 50V`、引脚名映射及电源轨自动供电 | `spicepilot lceda case1_rc_filter_sch` | 3 套嘉立创原理图拓扑 100% 自动转为可运行 SPICE 网表并保留图元 ID | ✅ 已完成 |
| **3. 自动补全并校验 SPICE 器件模型** | [model_library.py](spicepilot/spice/model_library.py) 内置运放/二极管/开关/BJT/MOSFET/LDO 模型库，未知 IC 显式列为未解析并提供忽略/外挂 `.lib`/宏模型三选一 | `spicepilot lceda case2_lm358_amp_sch` / `case3_buck_filter_sch` | `LM358DR → LM358`、`SW_BUCK`、`SS34-E3 → SS34` 自动补全并通过真实 `ngspice.dll` 仿真 | ✅ 已完成 |
| **4. 自动构建 AC/瞬态/扫描/蒙特卡洛工况** | [backend.py](spicepilot/spice/backend.py)（常驻 `ngspice.dll` Worker 池提速 5x+）+ [analysis.py](spicepilot/spice/analysis.py) + [metrics.py](spicepilot/spice/metrics.py)（瞬态梯形积分与启动后下冲） | `spicepilot sim` / `mc` / `sweep` | 实测 AC 波特、瞬态纹波、1D 灵敏度 (`-0.998`)、蒙特卡洛良率 (`100%`, `Cpk=1.74`) | ✅ 已完成 |
| **5. 极限温度/负载/容差边界搜索与根因定位** | [boundary_rca.py](spicepilot/spice/boundary_rca.py) 含温度/负载/容差三类独立归因、双边最坏角、有源器件扰动与器件/节点贡献排名 | `spicepilot lceda case1_rc_filter_sch` | RC 滤波精准搜出 **76.9°C** 温度越界阈值，温漂/容差分别归因定位至 `C1`/`R1` 与节点 `vout` | ✅ 已完成 |
| **6. 参数修正闭环验证与多模型接入** | [models/](spicepilot/models/) + [loop.py](spicepilot/agent/loop.py) + 离散 E24/E96 邻域组合寻优（支持 **DeepSeek / GPT / Gemini**） | `spicepilot agent` / `spicepilot benchmark` / `spicepilot optimize` | 支持 DS/GPT/Gemini 闭环调参与同台评测，且提供免 Key 的 SciPy+离散 E24 物理闭环 | ✅ 已完成 |
| **7. 交付可复现仿真工程与关键波形** | `export_reproducible_project()` 自动导出独立目录与 `.zip`（含修正前后指标表、边界对比表、对比波形图、根因图、纯物理器件 BOM ECO、独立 `reproduce.py`） | `spicepilot lceda <case>` 或插件内「📦 导出可复现工程」 | 自动产出 10 份完整可复现文件并通过独立脚本复测 | ✅ 已完成 |
| **8. 生态交付（MCP + Agent Skill + 自动化测试）** | 16 工具 [mcp_server.py](spicepilot/mcp_server.py) + [SKILL.md](skills/spicepilot/SKILL.md) + `tests/` | `pytest -v` / `spicepilot mcp` | 全部单元测试与真实 `ngspice.dll` 集成测试通过 | ✅ 已完成 |

---

## 三、系统架构

```mermaid
flowchart LR
    subgraph LCEDA["嘉立创 EDA 专业版 (EasyEDA Pro)"]
        SCH["当前打开原理图<br/>器件 / 引脚 / 网络 / primitiveId"]
        EXT["SpicePilot 原生扩展插件 (.eext)<br/>eda.sys_IFrame 嵌入式面板"]
        SCH -- "getAll() + getAllPinsByPrimitiveId()" --> EXT
        EXT -- "doCrossProbeSelect() 高亮根因<br/>modify() 回写 E24/E96 参数" --> SCH
    end

    subgraph BRIDGE["SpicePilot 本地引擎与桥接服务 (127.0.0.1:18765)"]
        TOPO["拓扑解析 + SPICE 模型自动补全校验<br/>(LM358 / SS34 / TL072 / 2N7002...)"]
        NG["ngspice 双后端隔离引擎<br/>优先直连嘉立创 lceda-pro-sim/ngspice.dll"]
        RCA["极限边界搜索 (温度/负载/容差)<br/>+ 器件/节点级根因定位"]
        OPT["闭环参数修正<br/>DeepSeek / GPT / Gemini Agent + SciPy"]
        PKG["可复现工程打包 (.zip)<br/>波形 PNG + BOM ECO + reproduce.py"]
    end

    EXT <-- "HTTP / SSE (本地桥接)" --> TOPO
    TOPO --> NG --> RCA --> OPT --> NG
    OPT --> PKG --> EXT
```

---

## 四、安装步骤

### 1. 环境准备
* **Python ≥ 3.10**（推荐 Python 3.13）
* **仿真引擎**：若已安装 **嘉立创 EDA 专业版仿真插件**（默认路径 `C:\Program Files\lceda-pro-sim\ngspice.dll`），SpicePilot **零配置自动直连**；也支持系统 `ngspice` CLI。

```powershell
# 1. 创建并激活虚拟环境
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装依赖与 spicepilot 命令
pip install -e .

# 3. 环境与引擎自检（验证自动识别嘉立创 ngspice.dll）
spicepilot doctor
```

### 2. 配置 DeepSeek / GPT / Gemini 模型（任选其一或多个）
复制 `.env.example` 为 `.env` 填入 API Key（也可直接在嘉立创插件面板右上角 **「⚙ 模型配置」** 中填写并保存）：

```ini
DEEPSEEK_API_KEY=sk-...
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat

OPENAI_API_KEY=sk-...
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-4.1

GEMINI_API_KEY=AIza...
GEMINI_MODEL=gemini-4-hydrogen
```

### 3. 接入嘉立创 EDA 专业版（推荐核心使用方式）
1. **启动本地仿真桥接服务**：双击根目录 `start_lceda_bridge.bat`，或命令行运行：
   ```powershell
   spicepilot bridge --port 18765
   ```
2. **导入 `.eext` 原生插件**：
   * 打开 **嘉立创 EDA 专业版** → **设置 → 扩展 → 扩展管理器 → 导入扩展**；
   * 选择仓库内已构建好的 **`lceda-extension/dist/spicepilot-lceda.eext`**（亦可随时用 `python lceda-extension/scripts/build_eext.py` 重新打包）。
3. **在原理图中使用**：
   * 打开原理图 → 点击顶部菜单 **「SpicePilot AI仿真」→「打开 AI 闭环仿真与根因诊断面板」**；
   * 点击 **「📥 读取当前嘉立创原理图」**，输入一句话目标即可执行模型补全、边界搜索、画布根因高亮、一键闭环调参回写与工程包导出！

---

## 五、3 个可一键复现的嘉立创原理图测试案例（及预期结果）

仓库在 `examples/lceda/` 内置了 3 套完整嘉立创 EDA 原理图拓扑测试案例（含真实 `primitiveId`、封装型号与网络拓扑），**无需配置 API Key 即可用 `--mode scipy` 立刻复现，配置 Key 后可用 `--mode ai --provider deepseek|openai|gemini` 跑大模型闭环**：

### 案例 1：一阶 RC 低通滤波器（`case1_rc_filter_sch.json` — 频率闭环 + 温漂极限边界与根因定位）
```powershell
spicepilot lceda case1_rc_filter_sch
# 或使用 AI 模型闭环（支持 deepseek / openai / gemini）：
spicepilot lceda case1_rc_filter_sch --mode ai --provider deepseek
```
* **预期结果**：
  * 自动解析 `VIN / VOUT / GND` 拓扑并注入交流激励，基线实测 $f_{-3\text{dB}} \approx 174.6\text{ Hz}$（未达 920~1080 Hz 目标）；
  * 闭环修正后自动对齐 E24 标准阻容值（如 `R1` 调整至 `1.6k` 或 `4.7k` + `C1=33n`），实测 $f_{-3\text{dB}} \approx 990\sim 1035\text{ Hz}$ 达标；
  * 极限温度扫描精准搜索到 X7R 电容温漂导致越界的温度阈值（约 `76~95°C`），根因精准定位至 **`C1`（~68% 贡献）**、**`R1`（~32% 贡献）** 及敏感网络节点 **`vout`**；
  * 在 `runs/` 生成可复现仿真工程目录与 `.zip`（含 `waveform_comparison.png`、`boundary_rca_chart.png`、`bom_eco.csv`、`reproduce.py`）。

### 案例 2：LM358DR 同相放大器（`case2_lm358_amp_sch.json` — 缺失 SPICE 模型自动补全 + 20dB 增益闭环）
```powershell
spicepilot lceda case2_lm358_amp_sch
```
* **预期结果**：
  * 原理图仅含 `U1 = LM358DR`（无 SPICE 模型），工具自动识别封装后缀并补全校验 **`LM358` 子电路宏模型**（GBW ≈ 1 MHz）；
  * 基线直流增益实测 `6.02 dB`（2 倍），闭环调优 `Rf / Rg` 至 E24 标准值后增益收敛至 **`20.0 ± 0.4 dB`**，带宽验证接近 `100 kHz`；
  * 根因定位精准指向反馈网络电阻 **`Rf` / `Rg`** 与反馈敏感节点 **`fb` / `vout`**，返回对应嘉立创图元 ID（`e_amp_rf`、`e_amp_rg`）。

### 案例 3：12V→5V 异步 Buck 开关电源（`case3_buck_filter_sch.json` — `Vin + SW_BUCK + SS34` 真实续流导通 + 纹波/负载边界排查）
```powershell
spicepilot lceda case3_buck_filter_sch
```
* **预期结果**：
  * 自动补全高侧功率开关 **`SW_BUCK`** 与肖特基续流二极管 **`SS34-E3 → SS34`** 实测模型；关断期间开关节点实测压降 `V(sw) ≈ -0.54 V`，确认 `SS34` 真实正向导通续流；
  * 基线瞬态仿真稳态电压 `~5.11 V`，输出纹波高达 **`~93.8 mV`**（远超 `< 30 mV` 指标）；
  * 闭环优化 `L1 / C1` 后，稳态电压保持在 `4.75~5.25 V` 且纹波压低至 **`< 25 mV`**，并输出极限负载 `Rload` 安全边界与根因定位表。

---

## 六、更多生态形态（MCP Server / CLI / 多模型评测 / 自动化测试）

### 1. 标准 MCP Server（16 个确定性工具）
支持在任意 MCP 客户端（Antigravity / Cursor / Claude Desktop）中直接挂载（将 `<project-root>` 替换为本仓库实际路径）：
```json
{
  "mcpServers": {
    "spicepilot": {
      "command": "<project-root>/.venv/Scripts/python.exe",
      "args": ["-m", "spicepilot.mcp_server"]
    }
  }
}
```
包含 16 个工具：`spice_engine_status`、`spice_validate_netlist`、`spice_simulate`、`spice_update_components`、`spice_match_e_series`、`spice_list_examples`、`spice_load_example`、`spice_monte_carlo`、`spice_parameter_sweep`、`spice_optimize`、`spice_sanitize_eda_netlist`、`spice_bom_diff`、`spice_complete_models`、`spice_parse_lceda_topology`、`spice_boundary_rca`、`spice_export_reproducible`。

### 2. 多模型同台评测与全量自动化测试
```powershell
# DeepSeek / GPT / Gemini 三大模型同台对比评测
spicepilot benchmark --providers deepseek,openai,gemini

# 运行全量自动化测试（全部基于真实 ngspice.dll 物理引擎）
pytest -v
```

### 3. 现有局限与后续计划
* 当前 `.epro` 离线文件支持内嵌 JSON 拓扑解析；若需直接解析加密/二进制 `.esch` 原生格式，推荐直接通过本项目的 **嘉立创 EDA 专业版 `.eext` 插件**在软件内实时读取（100% 准确且支持画布高亮与回写）。
* 内置 SPICE 模型库已覆盖 28+ 高频常用器件；复杂电源控制器（如完整内部开关管芯片）当前采用行为级平均/开关宏模型，后续可扩展对接厂商 `.lib` 文件自动拉取。

---

**#嘉立创EDA AI生态热身赛**
