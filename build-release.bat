@echo off
setlocal
cd /d "%~dp0"
if exist "novablock\_keys.py" (
    echo Release build refused: remove the private credentials file from the worktree.
    exit /b 1
)
if not exist build mkdir build
pushd recovery_v134
go build -trimpath -ldflags="-s -w -H=windowsgui" -o ../build/relay.exe ./cmd/relay
if errorlevel 1 (popd & exit /b 1)
go build -trimpath -ldflags="-s -w" -o ../build/update.exe ./cmd/recovery
if errorlevel 1 (popd & exit /b 1)
popd
python -m PyInstaller novablock.spec --noconfirm --distpath dist-release
exit /b %errorlevel%
