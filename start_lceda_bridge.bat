@echo off
chcp 65001 >nul
echo ============================================================
echo   SpicePilot 本地桥接服务 (嘉立创 EDA 专业版原生插件后端)
echo   地址: http://127.0.0.1:18765
echo   引擎: 自动直连嘉立创 EDA 自带 ngspice.dll / ngspice CLI
echo   模型: DeepSeek / OpenAI GPT / Google Gemini
echo ============================================================
echo.
echo [提示] 保持本窗口运行，然后在「嘉立创 EDA 专业版」原理图界面顶部菜单
echo        点击「SpicePilot AI仿真」即可直接读取原理图、高亮根因并回写参数！
echo.
"%~dp0.venv\Scripts\spicepilot.exe" bridge --host 127.0.0.1 --port 18765
pause
