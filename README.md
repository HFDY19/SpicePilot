# SpicePilot — 嘉立创 EDA 专业版 AI 辅助电路仿真与根因诊断插件

> **#嘉立创EDA AI生态热身赛**

**SpicePilot** 是一款原生接入 **嘉立创 EDA 专业版 (EasyEDA Pro)** 的 AI 辅助电路仿真、极限边界搜索、SOA 降额审查与闭环调参工具（提供标准 **`.eext` 嘉立创扩展插件** + **21 工具 MCP Server** + **16 工具 AI Agent** + **Agent Skill** + **CLI**），原生直连本机嘉立创 EDA 自带的 `ngspice.dll` 常驻物理仿真引擎，并支持 **DeepSeek (DS) / OpenAI (GPT) / Google Gemini** 三大模型一键切换与同台对比。

---

## 一、为什么做 SpicePilot（痛点与挑战目标）

硬件工程师在嘉立创 EDA 完成原理图设计后，手动导出网表、寻找缺失的 SPICE 器件模型、配置激励源与仿真指令、反复扫描温度/负载/容差边界并定位越界器件十分耗时；而纯大模型问答缺少真实物理仿真闭环，容易产生参数幻觉。

SpicePilot 直接在 **嘉立创 EDA 专业版原理图界面内部** 打通完整物理闭环：
1. **原理图与 PCB 拓扑直读 + 局部子电路智能切片**：通过官方 `eda.sch_PrimitiveComponent.getAll()`、`getAllPinsByPrimitiveId()` 与 `eda.sch_SelectControl` 直读整板或框选局部子电路（支持按目标网络 BFS 自动截断 MCU/数字芯片，并离线解析 `.epro` 内原生 `SHEET/*/*.esch` + `SYMBOL/*.esym`）；同时支持 `eda.pcb_PrimitiveLine` 读取实际 PCB 走线寄生参数；
2. **SPICE 模型自动补全、5 脚轨感知运放与 Datasheet 宏模型合成**：内置 30+ 经过 `ngspice` 实测校验的 5 脚轨感知运放（`LM358_5P`/`LMV358_5P`/`TL072_5P`/`NE5532_5P`，可真实仿真单/双电源输出削波与失调电压）、二极管（`SS34`/`1N5819`/`1N4148`）、BJT、MOSFET 与 LDO 模型库，并支持根据数据手册关键参数一键合成并自动测试台校验 SPICE 宏模型；
3. **一句话目标 → 多工况仿真与 SOA 硬件降额审查**：自动构建 AC（低通/高通/带通/陷波/开环相位裕度）、瞬态（含 FFT/THD）、直流扫描、噪声、参数扫描与蒙特卡洛容差良率分析，并内置 **SOA 电热应力降额审查**（电容耐压与 MLCC 直流偏压衰减、电阻稳态功耗、电感磁饱和电流 `Isat`、二极管/LDO 导通与压差热耗）；
4. **极限边界搜索、3 轴按实例 RCA 根因定位与 PCB 寄生前后仿对比**：对 **温度（-40°C~125°C）**、**负载（Rload）**、**供电波动（±10%）** 与 **双边最坏角/按实例有源扰动** 执行多翻转点边界搜索与独立归因，将越界根因定位到**具体器件位号、嘉立创 `primitiveId` 与敏感网络节点**，并支持一键对比理想原理图 vs PCB 走线寄生（Pre/Post-Layout）波形；
5. **嘉立创 SMT 基础库联合寻优、画布双向联动与工程交付**：
   - **嘉立创 SMT 基础库（0 元换料费）+ SOA/RCA 联动选型**：闭环寻优自动优先匹配立创基础库 `Cxxxx` 料号；当温漂 RCA 指向某电容或 SOA 检出耐压/功耗越限时，自动升级推荐基础库 `C0G` 电容或更高耐压/功率封装；
   - 点击 **「🎯 在原理图高亮」**：调用 `eda.sch_SelectControl.doCrossProbeSelect()` 直接在嘉立创原理图画布高亮根因或 SOA 风险器件与网络；
   - 点击 **「✍️ 一键回写参数到原理图」**：调用 `eda.sch_PrimitiveComponent.modify()` 合并保留原有 `otherProperty`，同步回写闭环验证通过的 E24/E96 参数与立创 `Supplier Part` 编号；
   - 一键打包交付 **可复现仿真工程 `.zip`**（含 `initial.cir`、`final.cir`、`models.lib`、`topology.json`、对比波形 PNG、边界/根因图 PNG、`bom_eco.csv`、`report.md`、`reproduce.py`）。

---

## 二、目标验收表（对照官方挑战目标逐项核验）

| 挑战目标条目 | 实现模块与机制 | 复现验证命令 / 入口 | 实测验收结果 | 状态 |
|---|---|---|---|---|
| **1. 原生接入嘉立创 EDA 专业版** | [lceda-extension/](lceda-extension/) 原生 `.eext` 插件（`headerMenus` + `eda.sys_IFrame` + `sch_PrimitiveComponent` + `sch_SelectControl` + `pcb_PrimitiveLine`）+ `spicepilot bridge` 本地桥接（含随机启动 Token + Origin 白名单防 CSRF） | 导入 `lceda-extension/dist/spicepilot-lceda.eext` 并双击 `start_lceda_bridge.bat` | `extension.json` / `dist/index.js` / `iframe/panel.html` 打包通过，零 JS 报错，支持直读/切片/高亮/合并属性与 `Supplier Part` 回写 | ✅ 已完成 |
| **2. 自动解析嘉立创原理图拓扑与切片** | [lceda_topology.py](spicepilot/spice/lceda_topology.py) 支持插件实时 JSON、导出网表 JSON、离线 `.epro`（含原生 `SHEET/*/*.esch` + `SYMBOL/*.esym` 仿射几何解析）及局部子电路切片，兼容 `±12V` 双电源、`10F` vs `10f`、`1MΩ→1meg` / `4K7` / `100nF 50V` | `spicepilot lceda case1_rc_filter_sch` | 3 套嘉立创原理图与原生 `.epro`/`.esch` 100% 自动转为可运行 SPICE 网表并保留图元 ID | ✅ 已完成 |
| **3. 自动补全校验与 Datasheet 合成模型** | [model_library.py](spicepilot/spice/model_library.py) 内置 5 脚轨感知运放（`LM358_5P` 等，支持单/双电源削顶与多单元拆分）、二极管/开关/BJT/MOSFET/LDO 及 Datasheet 参数化合成自检 | `spicepilot lceda case2_lm358_amp_sch` / `case3_buck_filter_sch` | `LM358DR → LM358_5P`（实测 5V 单电源 `3.46V/0.05V` 削波）、`SW_BUCK`、`SS34` 自动补全校验 | ✅ 已完成 |
| **4. 多工况仿真、SOA 审查与 PCB 寄生** | [backend.py](spicepilot/spice/backend.py)（常驻 `ngspice.dll` 进程池提速 8x+）+ [metrics.py](spicepilot/spice/metrics.py)（全滤波类型/FFT THD/开环 PM）+ [soa_stress.py](spicepilot/spice/soa_stress.py) + [pcb_parasitics.py](spicepilot/spice/pcb_parasitics.py) | `spicepilot sim` / `mc` / `sweep` / `soa` | 实测捕获 Buck 电感 `5.64A` 磁饱和、肖特基 `192mW` 导通功耗、负载过功率及 Pre/Post-Layout 寄生对比 | ✅ 已完成 |
| **5. 极限边界搜索与 3 轴按实例根因定位** | [boundary_rca.py](spicepilot/spice/boundary_rca.py) 含多翻转点温度/负载/供电波动边界、多指标最坏角、按实例克隆有源扰动与器件/节点贡献排名 | `spicepilot lceda case1_rc_filter_sch` | RC 滤波精准搜出 **76.9°C** 温度越界阈值，温漂/容差归因定位至 `C1`/`R1` 与节点 `vout` 并联动升级 `C0G` | ✅ 已完成 |
| **6. 参数修正闭环、基础库选型与多模型** | [models/](spicepilot/models/) + [loop.py](spicepilot/agent/loop.py) + [lcsc_basic_lib.py](spicepilot/spice/lcsc_basic_lib.py)（支持 **DeepSeek / GPT / Gemini** + 立创 SMT 基础库联合寻优） | `spicepilot agent` / `benchmark` / `optimize` | 支持 DS/GPT/Gemini 16 工具闭环调参与免 Key SciPy+E24/立创基础库物理闭环 | ✅ 已完成 |
| **7. 交付可复现仿真工程与关键波形** | `export_reproducible_project()` 自动导出独立目录与 `.zip`（含修正前后指标表、边界对比表、对比波形图、根因图、含立创编号与基础库覆盖率的纯物理 BOM ECO、`reproduce.py`） | `spicepilot lceda <case>` 或插件内「📦 导出可复现工程」 | 自动产出 10 份完整可复现文件并通过独立脚本复测 | ✅ 已完成 |
| **8. 生态交付（21 工具 MCP + Skill + 自动化测试）** | 21 工具 [mcp_server.py](spicepilot/mcp_server.py) + [SKILL.md](skills/spicepilot/SKILL.md) + `tests/` | `pytest -v` / `spicepilot mcp` | 全部单元测试与真实 `ngspice.dll` 集成测试通过 | ✅ 已完成 |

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
  * 原理图含 `U1 = LM358DR`（`VCC=+5V`、`GND=GND`），工具自动识别单电源供电并补全校验 **5 脚轨感知 `LM358_5P` 宏模型**（GBW ≈ 1 MHz，真实仿真单电源输出上限 `Vcc-1.5V ≈ 3.46V` 削波与 `Vos=2mV` 失调）；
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

### 1. 标准 MCP Server（21 个确定性工具）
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
包含 **21 个工具**：`spice_engine_status`、`spice_validate_netlist`、`spice_simulate`、`spice_update_components`、`spice_match_e_series`、`spice_list_examples`、`spice_load_example`、`spice_monte_carlo`、`spice_parameter_sweep`、`spice_optimize`、`spice_sanitize_eda_netlist`、`spice_bom_diff`、`spice_complete_models`、`spice_parse_lceda_topology`、`spice_boundary_rca`、`spice_export_reproducible`、`spice_soa_check`、`spice_lcsc_match`、`spice_slice_topology`、`spice_synthesize_model`、`spice_pcb_parasitics`。

### 2. SOA 降额审查、多模型同台评测与全量自动化测试
```powershell
# 一键执行器件电热应力与安全工作区 (SOA) 降额审查
spicepilot soa examples/buck_converter.cir

# DeepSeek / GPT / Gemini 三大模型同台对比评测
spicepilot benchmark --providers deepseek,openai,gemini

# 运行全量自动化测试（全部基于真实 ngspice.dll 物理引擎）
pytest -v
```

### 3. 现有局限与后续计划
* `.epro` 离线文件已支持内嵌 JSON 拓扑及原生明文 JSON-Lines（`SHEET/*/*.esch` + `SYMBOL/*.esym` 仿射几何坐标）解析；对于多页超大型工程或需双向画布交互场景，推荐直接使用本项目的 **嘉立创 EDA 专业版 `.eext` 插件**（支持框选局部子电路切片、画布高亮、PCB 走线采集与 `Value + Supplier Part` 回写）。
* 内置 SPICE 模型库已覆盖 30+ 高频常用器件（含 5 脚轨感知运放与 Datasheet 参数化合成器）；复杂专有数字/混合信号 IC（如带内部寄存器配置的电源管理芯片）仍建议结合厂商加密/解密 `.lib` 文件外挂仿真。

---

**#嘉立创EDA AI生态热身赛**
