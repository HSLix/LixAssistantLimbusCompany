@echo off
setlocal
pushd "%~dp0" || exit /b 1
uv run --locked python -m scripts.prepare_resource_snapshot
set "prepare_exit=%errorlevel%"
popd
exit /b %prepare_exit%
