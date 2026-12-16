# SpicePilot — AI 辅助电路仿真与闭环调参 Agent

> **用真实 `ngspice` 物理仿真引擎驱动大模型形成「假设 → 仿真 → 测量 → 标准件对齐 → 再验证」的工程闭环，拒绝纯 Prompt 纸上谈兵。**

---

## 一、项目简介与核心痛点

硬件与模拟/电源工程师在日常电路设计中，经常需要围绕截止频率、通带纹波、环路增益、负载阶跃过冲等目标反复修改网表参数、跑仿真、查 E24/E96 标准阻容表并核对波形。  
直接把电路网表扔给通用大语言模型存在三个致命痛点：

1. **只算不验（幻觉风险）**：纯 Prompt 回答容易在非理想运放 GBW、寄生 ESR/DCR、高阶耦合极点等非线性条件下算错或编造仿真结果。
2. **脱离标准工程器件**：理论算出的 `1.5915 kΩ`、`31.83 nF` 无法直接贴片采购，手工换算为 E24/E96 标准件后又会引入频偏与阻尼漂移。
3. **工具链割裂**：传统 SPICE 仿真器、脚本绘图、模型 API 与 AI 编码助手彼此孤立，难以复现调参轨迹，也缺乏横向评测不同大模型硬件能力的统一基准。

**SpicePilot** 将确定性的 `ngspice` 物理仿真引擎、静态网表检查、定量指标提取、E12/E24/E96 标准件对齐与多模型 Tool-Calling Agent 深度融合，让每一次参数修改都经过真实物理仿真闭环验证，并自动沉淀完整工程报告、优化后网表与前后对比波形图。

---

## 二、核心亮点

- **原生双后端 `ngspice` 物理仿真引擎**：
  - 自动探测本地 **嘉立创 EDA Pro 仿真插件自带 `ngspice.dll`**（以及 KiCad 7/8/9 `ngspice.dll`），并通过独立隔离的 ctypes Worker 进程执行仿真，避免崩溃污染主进程；同时无缝兼容系统 `ngspice` CLI。
  - 自动解析 AC / Transient / OP 仿真向量，定量提取 `-3 dB` 截止频率、直流增益、通带谐振峰、衰减斜率、稳态电压、输出纹波（mV / %）、过冲/下冲与上升/建立时间。
- **一键接入 DeepSeek / GPT / Gemini 三大模型，支持同台对比**：
  - 统一抽象 `UnifiedLLMClient`，原生适配 **DeepSeek**（`deepseek-chat` / `deepseek-reasoner`，完整保留多轮 `reasoning_content`）、**OpenAI GPT**（`gpt-4.1` / `gpt-4.1-mini` / `gpt-4o` / `o4-mini`）与 **Google Gemini**（基于官方 `google-genai` SDK Interactions API，完整保留 `thought` 签名与 `function_result` 协议，亦支持 `/v1` 中转自动路由）。
  - 内置 Web 多模型并行对比与 CLI 自动化 Benchmark 评测套件，输出通过率、平均仿真次数、Token 消耗与耗时对比表。
- **一套内核覆盖四大工程形态**：
  - **Web 可视化工作台**（FastAPI + SSE 实时流式推送 + 交互式波特图/瞬态波形对比 + 蒙特卡洛包络/参数扫描/BOM ECO 变更单标签页 + 嘉立创/KiCad/LTspice 网表一键清洗导入 + 多模型配置与并行对比）
  - **CLI 命令行工具**（`spicepilot doctor / sim / agent / benchmark / mc / sweep / optimize / import-eda / bom / web / mcp / examples`）
  - **标准 MCP Server**（stdio 协议，**12 个确定性 SPICE 与工程分析工具**直接接入 Cursor / Claude Desktop / Windsurf / Antigravity 等宿主）
  - **Agent Skill 规范**（`skills/spicepilot/SKILL.md`，为外部 Coding Agent 注入标准硬件闭环工作流）
- **高级工程分析与数值优化引擎（`ngspice` + SciPy）**：
  - **蒙特卡洛容差良率 & Cpk 分析**：对无源 R/C/L 器件执行高斯/均匀分布批量随机扰动仿真，自动统计均值、标准差、P5/P95 分位、量产良率（Yield %）、过程能力指数 `Cpk` 及 Min/Mean/Max 波形包络带。
  - **参数扫描与归一化灵敏度 / 温度角分析**：支持对任意器件或 `.param` 进行对数/线性一维扫描并计算归一化灵敏度 $(\Delta Y / Y) / (\Delta X / X)$，同时支持 `-40°C / 25°C / 85°C / 125°C` 温度角（`.temp`）验证。
  - **SciPy + `ngspice` 数值电路寻优**：采用对数空间 Nelder-Mead 协同真实 `ngspice` 仿真求解多目标连续最优解，并自动对齐至工业 E12/E24/E96 标准件后执行最终物理复仿验收。
- **国产/主流 EDA 无缝桥接与 BOM 工程变更单（ECO）**：
  - **EDA 网表一键清洗**：自动兼容 **嘉立创 EDA Pro / KiCad / LTspice** 导出的非标准网表（统一映射 `GND/AGND/DGND → 0`，替换 `µ/μ → u` 与 `Ω`，注释 `.backanno`/`.savebias`，自动补全首行标题、`.end` 及缺失的仿真指令）。
  - **BOM ECO Diff 导出**：对比初始与优化后网表，自动标出 `MODIFIED / ADDED / REMOVED` 位号、变化百分比、推荐 E 系列标准件与贴片封装采购建议，一键输出 Markdown 表格与可直接导入嘉立创/Excel 的 UTF-8 CSV。
- **E12 / E24 / E96 标准工程器件自动对齐**：
  - 修改网表时可一键开启 `snap_e_series="E24"` 或 `"E96"`，自动将 R/C/L 对齐至最接近的工业标准阻容感值并报告相对误差，同时支持 `.param` 参数更新并严格保护 `.subckt` 内部子电路不被误改。

---

## 三、系统架构

```mermaid
flowchart TB
    subgraph Surfaces["四大交互形态"]
        WEB["Web 可视化工作台<br/>FastAPI + SSE + 交互波形 / MC / Sweep / BOM"]
        CLI["CLI 命令行 (12 Commands)<br/>Typer + Rich"]
        MCP["MCP Server (stdio)<br/>FastMCP 12 Tools"]
        SKILL["Agent Skill<br/>skills/spicepilot/SKILL.md"]
    end

    subgraph Orchestration["多模型闭环 Agent 与评测层"]
        AGENT["SpicePilotAgent 闭环控制器<br/>验证 → 基线仿真 → 理论/数值寻优 → 改参 → 复仿 & 良率验收"]
        BENCH["Multi-Model Benchmark Runner<br/>5 类电路定量验收 & 报表生成"]
        subgraph LLM["UnifiedLLMClient 统一适配层"]
            DS["DeepSeek<br/>deepseek-chat / reasoner"]
            GPT["OpenAI GPT<br/>gpt-4.1 / gpt-4o / o4-mini"]
            GEM["Google Gemini<br/>google-genai Interactions API"]
        end
    end

    subgraph Deterministic["确定性电路仿真、高级分析与 EDA 桥接内核"]
        REG["SpiceToolRuntime 状态沙箱<br/>迭代历史 / 变更日志 / 产物落盘"]
        PARSER["SPICE 解析与验证器<br/>静态体检 / .param & 器件更新 / E12·E24·E96 对齐"]
        ADV["高级工程分析引擎 (analysis.py)<br/>蒙特卡洛良率 & Cpk / 参数&温度扫描 / SciPy 寻优"]
        EDA["EDA 桥接器 (eda_bridge.py)<br/>嘉立创·KiCad·LTspice 网表清洗 / BOM ECO 导出"]
        METRICS["物理指标提取器<br/>AC 频域指标 & Tran 时域指标"]
        PLOT["绘图引擎<br/>Matplotlib PNG 叠加图 + JSON 序列"]
    end

    subgraph Engine["物理仿真后端 (自动探测)"]
        DLL["ngspice.dll 隔离 Worker<br/>嘉立创 EDA Pro / KiCad"]
        NGCLI["ngspice CLI<br/>ASCII Raw 解析"]
    end

    WEB --> AGENT
    WEB --> ADV
    WEB --> EDA
    CLI --> AGENT
    CLI --> BENCH
    CLI --> ADV
    CLI --> EDA
    BENCH --> AGENT
    AGENT --> LLM
    AGENT --> REG
    MCP --> PARSER
    MCP --> METRICS
    MCP --> ADV
    MCP --> EDA
    MCP --> PLOT
    SKILL -.引导调用.-> MCP
    SKILL -.引导调用.-> CLI

    REG --> PARSER
    REG --> ADV
    REG --> EDA
    REG --> METRICS
    REG --> PLOT
    ADV --> METRICS
    METRICS --> DLL
    METRICS --> NGCLI
```

---

## 四、快速开始

### 1. 环境准备与安装

要求 **Python >= 3.10**，建议在虚拟环境中以可编辑模式安装：

```bash
# 1. 创建并激活虚拟环境（Windows PowerShell 示例）
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装项目及依赖（含测试依赖）
pip install -e ".[dev]"
```

> **SPICE 仿真后端**：Windows 用户若已安装 **嘉立创 EDA Pro 仿真插件**（默认路径 `C:\Program Files\lceda-pro-sim\ngspice.dll`）或 **KiCad 7/8/9**，SpicePilot 将自动零配置识别；也可安装系统 `ngspice` CLI 或在 `.env` 中通过 `NGSPICE_DLL_PATH` / `NGSPICE_BIN_PATH` 手动指定。

### 2. 配置模型 API Key（`.env`）

复制配置模板并填入你准备使用的至少一个模型 Key（支持 DeepSeek、OpenAI GPT、Google Gemini 任意组合）：

```bash
cp .env.example .env
```

`.env` 核心配置示例：

```env
# 默认提供方: deepseek | openai | gemini
SPICEPILOT_DEFAULT_PROVIDER=deepseek

# --- DeepSeek (别名: ds) ---
DEEPSEEK_API_KEY=sk-xxxxxxxx
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat

# --- OpenAI GPT (别名: gpt) ---
OPENAI_API_KEY=sk-xxxxxxxx
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-4.1

# --- Google Gemini (官方 google-genai Interactions API) ---
GEMINI_API_KEY=AIzaSyxxxxxxxx
GEMINI_MODEL=gemini-4-hydrogen
# 若使用 OpenAI 兼容中转（以 /v1 结尾），将自动切换兼容客户端
GEMINI_BASE_URL=

# --- 仿真引擎（留空自动探测）---
NGSPICE_DLL_PATH=
NGSPICE_BIN_PATH=

# --- 输出与迭代限制 ---
SPICEPILOT_OUTPUT_DIR=runs
SPICEPILOT_MAX_STEPS=10
```

### 3. 一键环境自检

```bash
# 检查 Python、ngspice 引擎探测结果与各模型配置状态
spicepilot doctor

# 附加 --ping 向已配置的模型 API 发送真实连通性探针
spicepilot doctor --ping
```

---

## 五、使用方式

### 1. Web 可视化工作台（推荐演示）

```bash
spicepilot web --host 127.0.0.1 --port 8765
```

浏览器打开 `http://127.0.0.1:8765`，即可在统一工程工作台中体验：
- **网表编辑与 EDA 一键清洗导入**：一键加载 5 类内置典型电路，或直接粘贴/导入来自 **嘉立创 EDA Pro / KiCad / LTspice** 的原始网表并一键清洗标准化（`POST /api/eda/sanitize`）；
- **多模型在线配置与单次物理仿真**：在线配置/测试 DeepSeek、GPT、Gemini 的 API Key 与模型（可选持久化写入 `.env`），一键运行确定性 `ngspice` 仿真并查看交互式波特图/瞬态波形；
- **6 大工程标签页视图**（底部工作区 Tab 切换）：
  - **AI 闭环执行轨迹**：SSE 实时流式推送模型推理、工具调用、每轮指标变化与基线 vs 调优曲线叠加；
  - **工程诊断报告**：结构化中文分析报告，支持一键复制、写回编辑器或下载最终 `.cir` 网表；
  - **多模型对比**：同一电路与设计目标下并行对比 DeepSeek / GPT / Gemini 的收敛速度、Token 消耗与实测波形；
  - **蒙特卡洛良率**（`POST /api/monte-carlo`）：配置 R/C/L 容差与规格上下限，实时绘制良率 Yield %、Cpk 指标、统计分布与 Min/Mean/Max 波形包络带；
  - **参数扫描**（`POST /api/sweep`）：指定目标器件/参数做一维对数或线性扫描，展示曲线族与归一化灵敏度；
  - **BOM 变更单 (ECO)**（`POST /api/bom-diff`）：直观高亮初始 vs 优化网表变更位号、变化幅度与推荐采购规格，支持一键导出 Markdown 与 CSV；
- **SciPy + `ngspice` 一键数值寻优**（`POST /api/optimize`）：不消耗 LLM Token 即可执行 Nelder-Mead 自动调参与 E24/E96 标准件对齐。

### 2. CLI 仿真、AI 闭环调参与高级工程分析

```bash
# 查看所有内置示例电路及默认基准目标
spicepilot examples

# 单次确定性仿真并保存波特图/瞬态图
spicepilot sim rc_lowpass --node out --plot rc_baseline.png
spicepilot sim examples/buck_converter.cir --node out --plot buck_baseline.png

# AI 闭环调参（支持 --provider deepseek|ds|openai|gpt|gemini 与 --model 覆盖）
spicepilot agent rc_lowpass \
  --goal "将一阶 RC 低通滤波器的 -3dB 截止频率调至 1 kHz（允许误差 ±5%），使用 E24 标准件" \
  --provider deepseek --e-series E24

spicepilot agent opamp_noninv \
  --goal "将直流增益调至 20 dB（10x）并验证 -3dB 带宽" \
  --provider gpt --model gpt-4.1

spicepilot agent buck_converter \
  --goal "将输出稳态纹波压低至 30 mV 以下，过冲低于 15%" \
  --provider gemini

# --- 高级工程分析与 EDA 桥接命令 ---

# 1. 蒙特卡洛容差良率与 Cpk 分析（支持重复指定 --spec metric:min:max）
spicepilot mc rc_lowpass --trials 24 --r-tol 1 --c-tol 5 --spec f_3db_hz:145:175

# 2. 参数扫描与归一化灵敏度分析（支持 --values 或 --start/--stop/--steps）
spicepilot sweep rc_lowpass --target R1 --values "1k,2.2k,4.7k,10k"
spicepilot sweep opamp_noninv --target Rf --start 10k --stop 200k --steps 6 --scale log --input in

# 3. SciPy Nelder-Mead + ngspice 数值寻优并自动对齐 E24/E96 标准件
spicepilot optimize rc_lowpass \
  --param R1:500:100k --target f_3db_hz=1000 --e-series E24 --out runs/rc_1k.cir

spicepilot optimize opamp_noninv \
  --param Rf:10k:200k --target dc_gain_db=20 --input in --e-series E24 --out runs/opamp_20db.cir

# 4. 嘉立创 EDA Pro / KiCad / LTspice 网表一键清洗
spicepilot import-eda raw_lceda_export.cir --inject-ac --out cleaned_for_ngspice.cir

# 5. 生成 BOM 工程变更单（ECO）并导出 UTF-8 CSV（可直接导入嘉立创/Excel）
spicepilot bom examples/rc_lowpass.cir runs/rc_1k.cir --series E24 --csv runs/rc_eco.csv
```

每次运行后，系统会自动在 `runs/<run_id>/` 下生成完整可复现产物：
- `initial.cir` / `final.cir`：初始网表与最终优化网表
- `iter_01_baseline.png`, `iter_02_*.png`：各轮仿真波形及基线叠加对比图
- `report.md`：结构化中文工程调参报告
- `trace.json`：完整 LLM 推理与工具调用追踪日志

### 3. 多模型横向评测（Benchmark）

```bash
# 在全部 5 类基准电路上对 DeepSeek / GPT / Gemini 进行自动化定量验收
spicepilot benchmark --providers deepseek,openai,gemini --max-steps 8

# 指定部分电路与自定义模型版本
spicepilot benchmark \
  --providers ds,gpt,gemini \
  --cases rc_lowpass,sallen_key_lpf,buck_converter \
  --models deepseek=deepseek-reasoner,openai=gpt-4.1-mini
```

Benchmark 会对每个模型最终产出的 `final.cir` 重新执行一次确定性 `ngspice` 验收，并在 `runs/benchmark_<timestamp>/` 生成 `benchmark_report.md` 与 `benchmark_results.json`。

### 4. MCP Server 接入（Cursor / Claude Desktop / Antigravity 等）

SpicePilot 提供标准 stdio MCP Server（启动命令 `spicepilot mcp` 或 `python -m spicepilot.mcp_server`），共暴露 **12 个确定性 SPICE 与工程分析工具**：

| 分类 | MCP 工具名 | 核心能力 |
| :--- | :--- | :--- |
| **基础仿真与校验** | `spice_engine_status` | 探测本地 `ngspice.dll`（嘉立创 EDA Pro / KiCad）或 `ngspice` CLI 引擎 |
| | `spice_validate_netlist` | 静态网表体检（地节点、悬空节点、重复位号、可调器件与 `.param` 提取） |
| | `spice_simulate` | 执行真实 `ngspice` AC/Tran/DC/OP 仿真，提取定量指标并可选输出波形 PNG |
| | `spice_update_components` | 安全修改器件或 `.param` 值，支持对齐 E12/E24/E96 并保护 `.subckt` |
| | `spice_match_e_series` | 将理论阻容感值匹配至最近 E12/E24/E96 标准件并计算相对误差 |
| **内置示例电路** | `spice_list_examples` | 列出内置 5 类基准电路元数据 |
| | `spice_load_example` | 加载指定内置示例电路网表 |
| **高级工程分析** | `spice_monte_carlo` | 执行 R/C/L 容差蒙特卡洛仿真，输出良率 Yield %、分位统计与 `Cpk` |
| | `spice_parameter_sweep` | 对指定器件或 `.param` 执行一维扫描并计算归一化灵敏度 |
| | `spice_optimize` | 基于 SciPy Nelder-Mead + `ngspice` 执行多目标数值寻优与 E 系列对齐 |
| **EDA 桥接与 ECO** | `spice_sanitize_eda_netlist` | 清洗嘉立创 EDA Pro / KiCad / LTspice 导出网表（地名/单位/非标指令/补全 `.end`） |
| | `spice_bom_diff` | 对比前后网表生成 BOM 工程变更单（JSON + Markdown + CSV） |

MCP 客户端配置 JSON 示例：

```json
{
  "mcpServers": {
    "spicepilot": {
      "command": "d:\\antigravity work\\.venv\\Scripts\\python.exe",
      "args": ["-m", "spicepilot.mcp_server"],
      "cwd": "d:\\antigravity work"
    }
  }
}
```

### 5. Agent Skill 使用说明

项目内置标准 Agent Skill 文件 [`skills/spicepilot/SKILL.md`](skills/spicepilot/SKILL.md)，向外部 AI 编程助手规范定义了严格的硬件仿真闭环 SOP：

1. **先校验（Validate First）**：调用 `spice_validate_netlist` 检查地节点、悬空节点与重复位号；
2. **先基线（Baseline Simulation）**：未经 `spice_simulate` 实测基线前严禁猜测电路指标；
3. **理论计算 + 标准件对齐**：结合电路公式推算参数并通过 `spice_match_e_series` 对齐 E24/E96；
4. **精准改参 + 复仿验收**：调用 `spice_update_components` 后必须重新 `spice_simulate` 验证达标并保存对比波形。

---

## 六、内置 5 类典型基准电路

所有内置示例均位于 [`examples/`](examples/)，涵盖无源滤波、有源运放、二阶有源滤波与开关/线性电源瞬态五大高频工程场景：

| 名称 | 网表文件 | 仿真类型 | 实测基线特性（`ngspice`） | 典型闭环调参目标 | 核心可调器件 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| **一阶 RC 低通滤波器** | `examples/rc_lowpass.cir` | AC 频域 | `f_-3dB ≈ 160.3 Hz`，DC 增益 `-0.09 dB`，`-20 dB/dec` | 调至 `f_-3dB = 1 kHz`（±5%），E24 标准阻容 | `R1`, `C1` |
| **同相运放放大器（10 MHz GBW）** | `examples/opamp_noninv.cir` | AC 频域 | DC 增益 `6.02 dB`（2x），`f_-3dB ≈ 4.95 MHz` | 调至 `20 dB`（10x，±0.5 dB）并验证带宽约 1 MHz | `Rf`, `Rg` |
| **二阶 Sallen-Key 有源低通** | `examples/sallen_key_lpf.cir` | AC 频域 | 欠阻尼谐振峰 `peaking ≈ 1.72 dB`，`f_-3dB ≈ 2.05 kHz` | 调至 `10 kHz` 巴特沃斯平坦响应（`peaking < 0.5 dB`） | `R1`, `R2`, `C1`, `C2` |
| **12V→5V Buck 输出滤波级** | `examples/buck_converter.cir` | Tran 瞬态 | 稳态 `4.98 V`，纹波 `≈ 105.6 mV`，启动过冲 `64.4%` | 纹波 `< 30 mV`，稳态 `4.75~5.15 V`，过冲 `< 15%` | `L1`, `C1`, `Resr` |
| **5V→3.3V LDO 负载阶跃瞬态** | `examples/ldo_regulator.cir` | Tran 瞬态 | 稳态 `3.30 V`，50→500 mA 阶跃下冲 `33.8%` / 过冲 `32.0%` | 稳态 `3.2~3.4 V`，过冲与下冲均 `< 12%` | `Cout`, `Resr`, `Ccomp` |

---

## 七、运行自动化测试

```bash
# 运行全部自动化测试
pytest -v

# 单独运行高级工程分析与 EDA 桥接实机仿真测试
pytest -v tests/test_advanced_analysis.py
```

测试套件覆盖真实 `ngspice` 引擎探测、全部 5 类基准电路物理仿真验收、AC/Transient 及基线叠加 PNG 绘图、异常网表容错、工程单位与 E12/E24/E96 标准件换算、静态网表验证与子电路保护、蒙特卡洛容差良率/Cpk/包络分析、参数扫描灵敏度与温度角验证、SciPy+`ngspice` 数值寻优、嘉立创/LTspice 网表清洗与 BOM ECO 变更单生成、三模型协议转换，以及完整的端到端闭环 Agent 流程验证。
