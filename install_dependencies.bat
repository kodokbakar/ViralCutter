@echo off
echo ==========================================
echo Instalando uv (Gerenciador de pacotes rapido Python)...
echo ==========================================
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

echo.
echo ==========================================
echo Criando ambiente virtual (.venv)...
echo ==========================================
:: Tenta usar o uv do PATH. Se falhar, pode ser necessario reiniciar o terminal.
uv venv --python 3.11
if errorlevel 1 (
    echo [ERRO] Falha ao criar ambiente virtual .venv com Python 3.11.
    pause
    exit /b 1
)

echo.
echo ==========================================
echo CONFIGURACAO DE PLACA DE VIDEO
echo ==========================================
echo Qual e a sua Placa de Video?
echo [1] NVIDIA (Instala com aceleracao CUDA - Mais rapido)
echo [2] AMD / Nenhuma (Ou se nao souber - Instala versao normal)
set /p gpu_choice="Escolha (1/2): "

if "%gpu_choice%"=="1" (
    echo.
    echo Instalando PyTorch e ONNX para NVIDIA...
    uv pip install torch==2.5.1 torchvision==0.20.1 torchaudio==2.5.1 --index-url https://download.pytorch.org/whl/cu124
    if errorlevel 1 (
        echo [ERRO] Falha ao instalar PyTorch CUDA.
        pause
        exit /b 1
    )
    uv pip install "onnxruntime-gpu>=1.19.0,<1.22"
    if errorlevel 1 (
        echo [ERRO] Falha ao instalar onnxruntime-gpu.
        pause
        exit /b 1
    )
) else (
    echo.
    echo Instalando PyTorch e ONNX para AMD/CPU...
    uv pip install torch==2.5.1 torchvision==0.20.1 torchaudio==2.5.1 --index-url https://download.pytorch.org/whl/cpu
    if errorlevel 1 (
        echo [ERRO] Falha ao instalar PyTorch CPU.
        pause
        exit /b 1
    )
    uv pip install "onnxruntime>=1.19.0,<1.22"
    if errorlevel 1 (
        echo [ERRO] Falha ao instalar onnxruntime.
        pause
        exit /b 1
    )
)

echo.
echo ==========================================
echo Instalando dependencias essenciais do requirements.txt...
echo (IAs em Nuvem / Sem Modelos Locais)
echo ==========================================
:: Ativa o venv temporariamente para o install (uv gerencia isso automaticamente se detectar o venv, mas vamos garantir)
:: Se o uv venv criou a pasta .venv, o uv pip install vai usar ela por padrao se estiver na raiz.
powershell -NoProfile -Command "Set-Content -Encoding Ascii -Path (Join-Path $env:TEMP 'viralcutter_uv_overrides.txt') -Value @('av>=11.0.0,<13','ctranslate2==4.6.0')"
if errorlevel 1 (
    del /f /q "%TEMP%\viralcutter_uv_overrides.txt" 2>nul
    echo [ERRO] Falha ao gerar arquivo de overrides do uv.
    pause
    exit /b 1
)
uv pip install --only-binary av --override "%TEMP%\viralcutter_uv_overrides.txt" -r requirements.txt
set "INSTALL_ERR=0"
if errorlevel 1 set "INSTALL_ERR=1"
del /f /q "%TEMP%\viralcutter_uv_overrides.txt" 2>nul
if not "%INSTALL_ERR%"=="0" (
    echo [ERRO] Falha ao instalar dependencias do requirements.txt.
    pause
    exit /b 1
)
uv pip check
if errorlevel 1 (
    echo [ERRO] Conflito de dependencias detectado pelo uv pip check.
    pause
    exit /b 1
)

echo.
echo ==========================================
echo Concluido!
echo ==========================================
pause
