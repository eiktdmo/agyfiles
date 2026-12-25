"""Static regression checks for the unified AgyFiles Windows installers."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_install_agyfiles_bat_invariants():
    text = (ROOT / "install-agyfiles.bat").read_text(encoding="utf-8")
    assert "setlocal enabledelayedexpansion" in text
    assert "%errorlevel%" not in text.lower()
    assert 'exist "%~dp0Cargo.toml"' in text
    assert "agyfiles/archive/refs/heads/main.zip" in text
    assert 'cd /d "%~dp0"' in text
    assert "winget install -e --id Rustlang.Rustup" in text
    assert "winget install -e --id astral-sh.uv" in text
    assert "ExecutionPolicy Bypass -File" in text
    assert "vc_redist.x64.exe" in text
    assert 'if "%NO_PAUSE%"=="0" pause' in text


def test_windows_installer_bat_delegates():
    text = (ROOT / "windows-installer.bat").read_text(encoding="utf-8")
    assert 'call "%~dp0install-agyfiles.bat" %*' in text


def test_install_ps1_invariants():
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert 'GetFolderPath("Programs")' in text
    assert 'GetFolderPath("Desktop")' in text
    assert "Rustlang.Rustup" in text
    assert "PyQt6" in text
    assert "-WithEgui" in text or "[switch]$WithEgui" in text
    assert "--features egui-ui" in text


def test_inno_setup_invariants():
    text = (ROOT / "packaging" / "windows" / "agyfiles.iss").read_text(encoding="utf-8")
    assert r'Source: "..\..\qt_ui\*.py"; Excludes: "test_*.py"' in text
    assert "(egui Fallback)" not in text


if __name__ == "__main__":
    test_install_agyfiles_bat_invariants()
    test_windows_installer_bat_delegates()
    test_install_ps1_invariants()
    test_inno_setup_invariants()
    print("OK: AgyFiles Windows installer checks passed.")
