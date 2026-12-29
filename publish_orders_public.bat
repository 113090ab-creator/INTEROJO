@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
echo C관 오더, 거래처, 수량, 재작업 LOT 목록을 공개 GitHub와 Streamlit에 게시합니다.
echo 누구나 열람하고 다운로드할 수 있습니다. 원본 DB와 엑셀 파일은 올리지 않습니다.
choice /C YN /M "최신 수집 자료를 전체 공개할까요?"
if errorlevel 2 exit /b 0
if not errorlevel 1 exit /b 1
python -X utf8 scripts\publish_orders.py --publish
if errorlevel 1 (
    echo 게시에 실패했습니다. 수집 자료와 GitHub 로그인 상태를 확인하세요.
) else (
    echo 공개 자료가 최신 상태입니다. 사이트 반영에는 몇 분 정도 걸릴 수 있습니다.
)
pause
