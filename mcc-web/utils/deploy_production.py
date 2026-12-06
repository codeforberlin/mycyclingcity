# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    deploy_production.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
"""
Production deployment script for MCC-Web application.

This script handles:
- Docker infrastructure (PostgreSQL / Redis) and app containers (web / asgi)
- Database backup (before migration)
- Database initialization or migration
- Static files collection
- Translation compilation
- Luanti mod sync and game server restart
- Safety checks and validations
"""

# Total numbered steps printed by deploy() (keep in sync with print_step calls).
DEPLOY_STEP_COUNT = 13

import os
import sys
import shutil
import subprocess
import argparse
from pathlib import Path
from datetime import datetime
from typing import Optional, Tuple


class Colors:
    """ANSI color codes for terminal output."""
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    BLUE = '\033[94m'
    BOLD = '\033[1m'
    RESET = '\033[0m'


def print_success(message: str) -> None:
    """Print a success message."""
    print(f"{Colors.GREEN}✓{Colors.RESET} {message}")


def print_warning(message: str) -> None:
    """Print a warning message."""
    print(f"{Colors.YELLOW}⚠{Colors.RESET} {message}")


def print_error(message: str) -> None:
    """Print an error message."""
    print(f"{Colors.RED}✗{Colors.RESET} {message}")


def print_info(message: str) -> None:
    """Print an info message."""
    print(f"{Colors.BLUE}ℹ{Colors.RESET} {message}")


def print_step(step: int, total: int, message: str) -> None:
    """Print a step message."""
    print(f"\n{Colors.BOLD}[{step}/{total}]{Colors.RESET} {message}")


# Stale checkout paths that must not shadow the active project on sys.path.
_LEGACY_DJANGO_PATH_PREFIXES = ("/data/games/mcc/mcc-web",)


def _quote_for_python_single_quoted(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")


def django_subprocess_sys_path_snippet(project_dir: Path) -> str:
    """
    Python source for ``python -c`` helpers: pin project_dir, drop legacy trees only.

    Do not filter paths containing ``project_dir`` — that removes venv site-packages
    under ``<project_dir>/venv/``.
    """
    proj = _quote_for_python_single_quoted(str(project_dir.resolve()))
    legacy_repr = ", ".join(repr(p) for p in _LEGACY_DJANGO_PATH_PREFIXES)
    return f"""
project_dir = Path('{proj}').resolve()
_legacy = ({legacy_repr},)

def _is_legacy_sys_path(entry):
    if not entry:
        return False
    return any(entry == leg or entry.startswith(leg + os.sep) for leg in _legacy)

sys.path[:] = [p for p in sys.path if not _is_legacy_sys_path(p)]
_pd = str(project_dir)
if _pd not in sys.path:
    sys.path.insert(0, _pd)
"""


def find_python_executable(project_dir: Path, verbose: bool = False) -> Optional[str]:
    """
    Find the Python executable from virtual environment.
    
    Checks for virtual environment in:
    1. /data/appl/mcc/venv/bin/python (Produktion)
    2. project_dir/venv/bin/python (Entwicklung)
    3. ~/venv_mcc/bin/python (Entwicklung)
    4. Falls back to system 'python' if no venv found
    
    Args:
        project_dir: Project root directory
        verbose: If True, print debug information
    
    Returns:
        Path to Python executable, or None if not found
    """
    invoked = Path(sys.executable)
    if invoked.is_file() and (invoked.parent.parent / "pyvenv.cfg").is_file():
        if verbose:
            print_info(f"Using interpreter that started deploy_production.py: {invoked}")
        return str(invoked)

    # Prüfe ob wir in Produktion sind
    if '/data/appl/mcc' in str(project_dir) or os.environ.get('MCC_ENV') == 'production':
        venv_dir = Path('/data/appl/mcc/venv')
        if venv_dir.exists() and venv_dir.is_dir():
            venv_python = venv_dir / 'bin' / 'python'
            if venv_python.exists():
                if verbose:
                    print_info(f"Found production venv Python: {venv_python}")
                return str(venv_python)
            venv_python3 = venv_dir / 'bin' / 'python3'
            if venv_python3.exists():
                if verbose:
                    print_info(f"Found production venv Python3: {venv_python3}")
                return str(venv_python3)
    
    # Check for venv in project directory
    venv_dir = project_dir / 'venv'
    if venv_dir.exists() and venv_dir.is_dir():
        venv_python = venv_dir / 'bin' / 'python'
        if venv_python.exists():
            if verbose:
                print_info(f"Found venv Python: {venv_python}")
            return str(venv_python)
        
        # Check for venv in project directory (alternative name)
        venv_python3 = venv_dir / 'bin' / 'python3'
        if venv_python3.exists():
            if verbose:
                print_info(f"Found venv Python3: {venv_python3}")
            return str(venv_python3)
        
        # Venv directory exists but no Python executable found
        if verbose:
            print_warning(f"Virtual environment directory found at {venv_dir}, but Python executable not found")
            print_warning(f"  Checked: {venv_python} and {venv_python3}")
    
    # Check for development venv in home directory
    home_venv = Path.home() / 'venv_mcc' / 'bin' / 'python'
    if home_venv.exists():
        if verbose:
            print_info(f"Found home venv Python: {home_venv}")
        return str(home_venv)
    
    home_venv3 = Path.home() / 'venv_mcc' / 'bin' / 'python3'
    if home_venv3.exists():
        if verbose:
            print_info(f"Found home venv Python3: {home_venv3}")
        return str(home_venv3)
    
    # Check if VIRTUAL_ENV is set (already activated)
    if 'VIRTUAL_ENV' in os.environ:
        venv_path = Path(os.environ['VIRTUAL_ENV'])
        venv_python = venv_path / 'bin' / 'python'
        if venv_python.exists():
            if verbose:
                print_info(f"Found VIRTUAL_ENV Python: {venv_python}")
            return str(venv_python)
        venv_python3 = venv_path / 'bin' / 'python3'
        if venv_python3.exists():
            if verbose:
                print_info(f"Found VIRTUAL_ENV Python3: {venv_python3}")
            return str(venv_python3)
    
    # Fallback to system python
    if verbose:
        print_warning("No virtual environment found, will use system Python")
    return None


def get_python_executable(project_dir: Path, verbose: bool = False) -> str:
    """
    Get Python executable, preferring virtual environment.
    
    Args:
        project_dir: Project root directory
        verbose: If True, print debug information
    
    Returns:
        Path to Python executable
    
    Raises:
        RuntimeError: If no Python executable can be found
    """
    if verbose:
        print_info(f"Searching for Python executable in: {project_dir}")
    
    python_exe = find_python_executable(project_dir, verbose=verbose)
    
    if python_exe:
        if verbose:
            print_success(f"Found Python in virtual environment: {python_exe}")
        return python_exe
    
    # Try to find system python
    if verbose:
        print_warning("No virtual environment found, trying system Python...")
    for python_cmd in ['python3', 'python']:
        try:
            result = subprocess.run(
                [python_cmd, '--version'],
                capture_output=True,
                text=True,
                check=True
            )
            if verbose:
                print_warning(f"Using system Python: {python_cmd} ({result.stdout.strip()})")
                print_warning("⚠ WARNING: System Python may not have Django installed!")
                print_warning("   Consider creating a virtual environment:")
                print_warning(f"     cd {project_dir}")
                print_warning(f"     python3 -m venv venv")
                print_warning(f"     source venv/bin/activate")
                print_warning(f"     pip install -r requirements.txt")
            return python_cmd
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
    
    raise RuntimeError(
        f"No Python executable found. Please ensure:\n"
        f"  1. Virtual environment is activated, OR\n"
        f"  2. Virtual environment exists at: {project_dir}/venv/, OR\n"
        f"  3. System Python (python3 or python) is available\n"
        f"\nChecked paths:\n"
        f"  - {project_dir / 'venv' / 'bin' / 'python'}\n"
        f"  - {project_dir / 'venv' / 'bin' / 'python3'}\n"
        f"  - {Path.home() / 'venv_mcc' / 'bin' / 'python'}\n"
        f"  - {Path.home() / 'venv_mcc' / 'bin' / 'python3'}"
    )


def run_command(
    command: list[str],
    cwd: Optional[Path] = None,
    check: bool = True,
    capture_output: bool = False,
    python_exe: Optional[str] = None,
    timeout: Optional[float] = None,
) -> Tuple[int, str, str]:
    """
    Run a shell command and return the result.
    
    Args:
        command: Command and arguments as list
        cwd: Working directory
        check: If True, raise exception on non-zero exit code
        capture_output: If True, capture stdout and stderr
        python_exe: Python executable to use (if command starts with 'python')
    
    Returns:
        Tuple of (exit_code, stdout, stderr)
    """
    # Replace 'python' with actual python executable if provided
    if python_exe and len(command) > 0 and command[0] == 'python':
        command = [python_exe] + command[1:]
    
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            capture_output=capture_output,
            text=True,
            check=check,
            timeout=timeout,
        )
        stdout = result.stdout if capture_output else ""
        stderr = result.stderr if capture_output else ""
        return result.returncode, stdout, stderr
    except subprocess.CalledProcessError as e:
        if capture_output:
            return e.returncode, e.stdout or "", e.stderr or ""
        raise


def install_python_dependencies(project_dir: Path, python_exe: str) -> bool:
    """Sync venv packages from requirements.txt (psycopg, channels-redis, …)."""
    requirements = project_dir / "requirements.txt"
    if not requirements.is_file():
        print_warning(f"requirements.txt not found: {requirements}")
        return True

    print_info("Installing Python dependencies from requirements.txt...")
    try:
        exit_code, stdout, stderr = run_command(
            [python_exe, "-m", "pip", "install", "-r", str(requirements)],
            cwd=project_dir,
            check=False,
            capture_output=True,
            timeout=600,
        )
        if exit_code == 0:
            print_success("Python dependencies installed")
            return True
        combined = (stderr or stdout or "").strip()
        print_error(f"pip install failed: {combined[-2000:]}")
        return False
    except Exception as exc:
        print_error(f"pip install failed: {exc}")
        return False


def check_django_environment(project_dir: Path, python_exe: Optional[str] = None) -> bool:
    """
    Check if Django environment is properly set up.
    
    Args:
        project_dir: Project root directory
        python_exe: Python executable to use
    
    Returns:
        True if environment is valid, False otherwise
    """
    print_info("Checking Django environment...")
    
    # Check if manage.py exists
    manage_py = project_dir / 'manage.py'
    if not manage_py.exists():
        print_error(f"manage.py not found in {project_dir}")
        return False
    
    # Try to find Python executable if not provided
    if python_exe is None:
        try:
            python_exe = get_python_executable(project_dir)
        except RuntimeError as e:
            print_error(str(e))
            return False
    
    # Verify Python executable exists and is executable
    python_path = Path(python_exe)
    if not python_path.exists():
        print_error(f"Python executable not found: {python_exe}")
        return False
    
    if not os.access(python_path, os.X_OK):
        print_error(f"Python executable is not executable: {python_exe}")
        return False
    
    print_info(f"Using Python: {python_exe}")
    
    # Check Python version first
    try:
        exit_code, stdout, stderr = run_command(
            [python_exe, '--version'],
            cwd=project_dir,
            check=False,
            capture_output=True
        )
        if exit_code == 0:
            print_info(f"Python version: {stdout.strip()}")
        else:
            print_warning(f"Could not get Python version: {stderr.strip()}")
    except Exception as e:
        print_warning(f"Could not check Python version: {e}")
    
    # Check if Django is available by running a simple check command
    try:
        exit_code, stdout, stderr = run_command(
            [python_exe, '-c', 'import django; print(django.__version__)'],
            cwd=project_dir,
            check=False,
            capture_output=True
        )
        
        if exit_code == 0:
            django_version = stdout.strip()
            print_success(f"Django environment is valid (Django {django_version})")
            return True
        else:
            error_msg = stderr.strip() if stderr else stdout.strip()
            print_error(f"Django not found in Python environment: {error_msg}")
            print_info(f"Python executable used: {python_exe}")
            print_info("Hint: Make sure virtual environment is activated or exists at project_dir/venv/")
            print_info("      Try: source project_dir/venv/bin/activate")
            return False
    except Exception as e:
        print_error(f"Django environment check failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def backup_database(project_dir: Path, python_exe: Optional[str] = None) -> Optional[Path]:
    """
    Create a database backup before migration (SQLite copy or PostgreSQL pg_dump).
    """
    if python_exe is None:
        python_exe = get_python_executable(project_dir)
    backup_script = project_dir / "utils" / "backup_database.py"
    if not backup_script.is_file():
        print_error(f"Backup script not found: {backup_script}")
        return None
    try:
        print_info("Creating database backup (engine-specific)...")
        exit_code, stdout, stderr = run_command(
            [
                python_exe,
                str(backup_script),
                "--project-dir",
                str(project_dir),
                "--keep-days",
                "0",
                "--print-path",
            ],
            cwd=project_dir,
            check=False,
            capture_output=True,
        )
        if exit_code != 0:
            print_error(f"Failed to create database backup: {stderr or stdout}")
            return None
        backup_path = Path(stdout.strip().splitlines()[-1])
        print_success(f"Database backed up to {backup_path}")
        return backup_path
    except Exception as e:
        print_error(f"Failed to create database backup: {e}")
        return None


def check_database_exists(project_dir: Path, python_exe: Optional[str] = None) -> bool:
    """True when SQLite file exists or PostgreSQL is reachable."""
    try:
        if python_exe is None:
            python_exe = get_python_executable(project_dir)
        check_script = f"""
import os
import sys
from pathlib import Path
{django_subprocess_sys_path_snippet(project_dir)}
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()
from utils.backup_database import database_is_ready
print('EXISTS' if database_is_ready(project_dir) else 'NOT_EXISTS')
"""
        exit_code, stdout, stderr = run_command(
            [python_exe, "-c", check_script],
            cwd=project_dir,
            check=False,
            capture_output=True,
        )
        if exit_code == 0 and "EXISTS" in stdout:
            return True
        return False
    except Exception:
        return False


def run_migrations(project_dir: Path, fake_initial: bool = False, python_exe: Optional[str] = None, retry_count: int = 0) -> bool:
    """
    Run Django migrations.
    
    Handles special cases:
    - Ensures django.contrib.sessions migrations run first to create django_session table
    - Handles case where game.0003 migration tries to create django_session table that already exists
    
    Args:
        project_dir: Project root directory
        fake_initial: If True, mark initial migrations as applied without running them
        python_exe: Python executable to use
        retry_count: Internal counter to prevent infinite recursion (max 1 retry)
    
    Returns:
        True if migrations succeeded, False otherwise
    """
    print_info("Running database migrations...")
    
    try:
        if python_exe is None:
            python_exe = get_python_executable(project_dir)
        
        # First, ensure Django built-in app migrations are run (especially sessions)
        # This is important because game.0003 might depend on django_session table existing
        if retry_count == 0:
            print_info("Ensuring Django built-in app migrations are applied...")
            builtin_apps = ['contenttypes', 'auth', 'sessions', 'admin', 'messages']
            for app in builtin_apps:
                builtin_command = [python_exe, 'manage.py', 'migrate', app]
                if fake_initial:
                    builtin_command.append('--fake-initial')
                
                builtin_exit_code, builtin_stdout, builtin_stderr = run_command(
                    builtin_command,
                    cwd=project_dir,
                    check=False,
                    capture_output=True
                )
                
                if builtin_exit_code != 0:
                    print_warning(f"Warning: Migration for {app} failed, but continuing...")
                    if builtin_stderr:
                        print_warning(f"  {builtin_stderr[:200]}")
        
        # Now run all migrations
        command = [python_exe, 'manage.py', 'migrate']
        if fake_initial:
            command.append('--fake-initial')
        
        exit_code, stdout, stderr = run_command(
            command,
            cwd=project_dir,
            check=False,
            capture_output=True
        )
        
        if exit_code == 0:
            print_success("Migrations completed successfully")
            if stdout:
                print(stdout)
            return True
        else:
            # Check if the error is about django_session table already existing
            error_output = (stderr or '').lower()
            if 'django_session' in error_output and 'already exists' in error_output and retry_count == 0:
                print_warning("Migration error: django_session table already exists")
                print_info("Attempting to mark problematic migration as fake...")
                
                # Try to fake the game.0003 migration if it exists
                fake_command = [python_exe, 'manage.py', 'migrate', 'game', '0003', '--fake']
                fake_exit_code, fake_stdout, fake_stderr = run_command(
                    fake_command,
                    cwd=project_dir,
                    check=False,
                    capture_output=True
                )
                
                if fake_exit_code == 0:
                    print_success("Marked game.0003 migration as fake")
                    # Try running migrations again (only once)
                    return run_migrations(project_dir, fake_initial=fake_initial, python_exe=python_exe, retry_count=1)
                else:
                    # If fake didn't work, try to fake all pending game migrations
                    print_info("Trying to fake all pending game migrations...")
                    fake_all_command = [python_exe, 'manage.py', 'migrate', 'game', '--fake']
                    fake_all_exit_code, fake_all_stdout, fake_all_stderr = run_command(
                        fake_all_command,
                        cwd=project_dir,
                        check=False,
                        capture_output=True
                    )
                    
                    if fake_all_exit_code == 0:
                        print_success("Marked pending game migrations as fake")
                        # Try running migrations again (only once)
                        return run_migrations(project_dir, fake_initial=fake_initial, python_exe=python_exe, retry_count=1)
            
            # Check if the error is about django_session table not existing
            if 'django_session' in error_output and ('no such table' in error_output or 'does not exist' in error_output) and retry_count == 0:
                print_warning("Migration error: django_session table does not exist")
                print_info("Ensuring sessions app migrations are applied first...")
                
                # Run sessions migrations explicitly
                sessions_command = [python_exe, 'manage.py', 'migrate', 'sessions']
                sessions_exit_code, sessions_stdout, sessions_stderr = run_command(
                    sessions_command,
                    cwd=project_dir,
                    check=False,
                    capture_output=True
                )
                
                if sessions_exit_code == 0:
                    print_success("Sessions app migrations applied")
                    # Try running migrations again (only once)
                    return run_migrations(project_dir, fake_initial=fake_initial, python_exe=python_exe, retry_count=1)
                else:
                    print_error(f"Failed to apply sessions migrations: {sessions_stderr}")
            
            print_error(f"Migrations failed with exit code {exit_code}")
            if stderr:
                print(stderr)
            return False
    except Exception as e:
        print_error(f"Error running migrations: {e}")
        return False


def sync_preset_auth_groups(project_dir: Path, python_exe: Optional[str] = None) -> bool:
    """
    Assign new model permissions to preset auth groups (minecraft_admin, luanti_admin, …).

    Migrations only create Permission rows; group membership is updated here.
    Non-critical: warnings on failure, deployment continues.
    """
    print_info("Syncing Minecraft/Luanti preset auth groups...")
    if python_exe is None:
        python_exe = get_python_executable(project_dir)
    if not python_exe:
        print_warning("Could not sync preset groups: no Python executable")
        return False
    ok = True
    for command_name in (
        "setup_minecraft_preset_groups",
        "setup_luanti_preset_groups",
    ):
        exit_code, stdout, stderr = run_command(
            [python_exe, "manage.py", command_name],
            cwd=project_dir,
            check=False,
            capture_output=True,
        )
        if exit_code == 0:
            print_success(f"{command_name} completed")
            if stdout.strip():
                for line in stdout.strip().splitlines()[:6]:
                    print_info(f"  {line}")
        else:
            ok = False
            print_warning(f"{command_name} failed (exit {exit_code})")
            if stderr.strip():
                print_warning(stderr.strip()[:500])
    return ok


def sync_luanti_mod(project_dir: Path) -> bool:
    """
    Rsync mod files from NAS dev into <project_dir>/luanti_mod (e.g. /data/appl/mcc/mcc-web/luanti_mod).
    """
    script = project_dir / "scripts" / "sync_luanti_mod.sh"
    if not script.is_file():
        print_warning(f"Luanti mod sync script missing: {script}")
        return True
    env = os.environ.copy()
    env["MCC_WEB_DIR"] = str(project_dir)
    try:
        result = subprocess.run(
            ["bash", str(script)],
            cwd=project_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.stdout.strip():
            for line in result.stdout.strip().splitlines():
                print_info(f"  {line}")
        if result.returncode == 0:
            print_success("Luanti mods synced into mcc-web/luanti_mod")
            return True
        print_warning(f"Luanti mod sync failed (exit {result.returncode})")
        if result.stderr.strip():
            print_warning(result.stderr.strip()[:800])
        return False
    except Exception as exc:
        print_warning(f"Luanti mod sync error: {exc}")
        return False


def apply_luanti_game_mod_overlays(project_dir: Path) -> bool:
    """Apply mcc_overlays from luanti_game onto live game mods (locale trees)."""
    script = project_dir / "scripts" / "apply_luanti_game_mod_overlays.sh"
    if not script.is_file():
        return True
    overlays_root = project_dir / "luanti_game" / "mycyclingcity" / "overlays"
    if not overlays_root.is_dir():
        return True
    env = os.environ.copy()
    env["MCC_WEB_DIR"] = str(project_dir)
    try:
        result = subprocess.run(
            ["bash", str(script)],
            cwd=project_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.stdout.strip():
            for line in result.stdout.strip().splitlines():
                print_info(f"  {line}")
        if result.returncode == 0:
            print_success("Luanti game mod locale overlays applied")
            return True
        print_warning(f"Luanti game mod overlays failed (exit {result.returncode})")
        if result.stderr.strip():
            print_warning(result.stderr.strip()[:800])
        return False
    except Exception as exc:
        print_warning(f"Luanti game mod overlays error: {exc}")
        return False


def link_luanti_mods(project_dir: Path) -> bool:
    """Deploy mods into games/mycyclingcity/mods (copy prod, symlink DEV)."""
    script = project_dir / "scripts" / "link_luanti_mods.sh"
    if not script.is_file():
        print_warning(f"Luanti mod linker missing: {script}")
        return True
    env = os.environ.copy()
    env["MCC_WEB_DIR"] = str(project_dir)
    try:
        result = subprocess.run(
            ["bash", str(script)],
            cwd=project_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.stdout.strip():
            for line in result.stdout.strip().splitlines():
                print_info(f"  {line}")
        if result.returncode == 0:
            print_success("Luanti mods linked into game directory")
            return True
        print_warning(f"Luanti mod linking failed (exit {result.returncode})")
        if result.stderr.strip():
            print_warning(result.stderr.strip()[:800])
        return False
    except Exception as exc:
        print_warning(f"Luanti mod linking error: {exc}")
        return False


def docker_cli_available() -> bool:
    """Return True when the docker CLI is on PATH."""
    return shutil.which("docker") is not None


def docker_manage_via_container(project_dir: Path) -> bool:
    """
    True when Django management commands must run inside the web container.

    On cbm-srv1 (docker-compose.prod.yml) Postgres has no host port; host manage.py
    would hit 127.0.0.1 and the wrong instance or fail auth.
    """
    flag = os.environ.get("MCC_DEPLOY_MANAGE_VIA_DOCKER", "").strip().lower()
    if flag in ("0", "false", "no"):
        return False
    if flag in ("1", "true", "yes"):
        return True
    if os.environ.get("MCC_DOCKER_PROD_OVERRIDE", "").strip() == "1":
        return True
    try:
        host = os.uname().nodename
    except AttributeError:
        host = ""
    if host == "cbm-srv1":
        return True
    if (project_dir / "docker-compose.prod.yml").is_file() and flag == "":
        # Prod override file present and Docker deploy — caller should set explicit flags on DEV.
        pass
    return False


def docker_deploy_enabled(project_dir: Path) -> bool:
    """
    Whether this deployment should start/restart the mcc-docker Compose stack.

    Default: enabled when docker-compose.yml is present and docker is installed.
    Set MCC_DEPLOY_USE_DOCKER=0 to force host-only (legacy mcc-web.sh).
    """
    flag = os.environ.get("MCC_DEPLOY_USE_DOCKER", "").strip().lower()
    compose_file = project_dir / "docker-compose.yml"
    has_stack = compose_file.is_file() and docker_cli_available()
    if flag in ("0", "false", "no"):
        return False
    if flag in ("1", "true", "yes"):
        return has_stack
    return has_stack


def _emit_subprocess_tail(output: str, max_lines: int = 40) -> None:
    lines = [ln for ln in (output or "").splitlines() if ln.strip()]
    for line in lines[-max_lines:]:
        print_info(f"  {line}")


def run_mcc_docker_sh(
    project_dir: Path,
    subcommand: str,
    *subargs: str,
    extra_env: Optional[dict[str, str]] = None,
    timeout: float = 600,
) -> bool:
    """Run scripts/mcc-docker.sh <subcommand> [args...] in project_dir."""
    script = project_dir / "scripts" / "mcc-docker.sh"
    if not script.is_file():
        print_error(f"mcc-docker.sh not found: {script}")
        return False
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    try:
        result = subprocess.run(
            ["bash", str(script), subcommand, *subargs],
            cwd=project_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        combined = (result.stdout or "") + (result.stderr or "")
        _emit_subprocess_tail(combined)
        if result.returncode == 0:
            print_success(f"mcc-docker.sh {subcommand}")
            return True
        print_error(f"mcc-docker.sh {subcommand} failed (exit {result.returncode})")
        if combined.strip():
            _emit_subprocess_tail(combined, max_lines=25)
        return False
    except subprocess.TimeoutExpired:
        print_error(f"mcc-docker.sh {subcommand} timed out after {timeout}s")
        return False
    except Exception as exc:
        print_error(f"mcc-docker.sh {subcommand}: {exc}")
        return False


def ensure_docker_infra(project_dir: Path) -> bool:
    """Start Postgres and Redis before host-side migrate/collectstatic."""
    print_info("Starting Docker services: postgres, redis")
    if not run_mcc_docker_sh(
        project_dir,
        "start",
        extra_env={"MCC_DOCKER_STACK_SERVICES": "postgres redis"},
        timeout=300,
    ):
        return False
    return run_mcc_docker_sh(project_dir, "wait-infra", timeout=150)


def run_mcc_docker_manage(
    project_dir: Path,
    *manage_args: str,
    timeout: float = 600,
) -> Tuple[int, str, str]:
    """Run mcc-docker.sh manage <manage.py args>."""
    script = project_dir / "scripts" / "mcc-docker.sh"
    if not script.is_file():
        return 1, "", f"mcc-docker.sh not found: {script}"
    try:
        result = subprocess.run(
            ["bash", str(script), "manage", *manage_args],
            cwd=project_dir,
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return result.returncode, result.stdout or "", result.stderr or ""
    except subprocess.TimeoutExpired:
        return 1, "", f"manage {' '.join(manage_args)} timed out"
    except Exception as exc:
        return 1, "", str(exc)


def check_database_exists_docker(project_dir: Path) -> bool:
    shell_cmd = (
        "from utils.backup_database import database_is_ready; "
        "from pathlib import Path; "
        "print('EXISTS' if database_is_ready(Path('/app')) else 'NOT_EXISTS')"
    )
    code, stdout, stderr = run_mcc_docker_manage(
        project_dir, "shell", "-c", shell_cmd, timeout=180
    )
    if code != 0:
        if stderr.strip():
            print_warning(stderr.strip()[:400])
        return False
    return "EXISTS" in stdout


def backup_database_docker(project_dir: Path) -> bool:
    print_info("Creating database backup via Docker (manage run_backup_mcc)...")
    code, stdout, stderr = run_mcc_docker_manage(
        project_dir, "run_backup_mcc", timeout=900
    )
    combined = (stdout or "") + (stderr or "")
    _emit_subprocess_tail(combined)
    if code == 0:
        print_success("Database backup completed (run_backup_mcc)")
        return True
    print_error(f"Docker backup failed: {stderr or stdout or 'unknown error'}")
    return False


def run_migrations_docker(
    project_dir: Path, fake_initial: bool = False
) -> bool:
    print_info("Running database migrations (mcc-docker.sh manage migrate)...")
    args = ["migrate", "--noinput"]
    if fake_initial:
        args.append("--fake-initial")
    code, stdout, stderr = run_mcc_docker_manage(project_dir, *args, timeout=900)
    combined = (stdout or "") + (stderr or "")
    _emit_subprocess_tail(combined, max_lines=35)
    if code == 0:
        print_success("Migrations completed successfully")
        return True
    print_error(f"Migrations failed with exit code {code}")
    if stderr.strip():
        _emit_subprocess_tail(stderr, max_lines=20)
    return False


def sync_preset_auth_groups_docker(project_dir: Path) -> bool:
    print_info("Syncing Minecraft/Luanti preset auth groups (Docker)...")
    ok = True
    for command_name in ("setup_minecraft_preset_groups", "setup_luanti_preset_groups"):
        code, stdout, stderr = run_mcc_docker_manage(
            project_dir, command_name, timeout=300
        )
        if code == 0:
            print_success(f"{command_name} completed")
            if stdout.strip():
                for line in stdout.strip().splitlines()[:6]:
                    print_info(f"  {line}")
        else:
            ok = False
            print_warning(f"{command_name} failed (exit {code})")
            if stderr.strip():
                print_warning(stderr.strip()[:500])
    return ok


def collect_static_files_docker(project_dir: Path, clear: bool = False) -> bool:
    print_info("Collecting static files (Docker)...")
    args = ["collectstatic", "--noinput"]
    if clear:
        args.append("--clear")
    code, stdout, stderr = run_mcc_docker_manage(project_dir, *args, timeout=600)
    if code == 0:
        print_success("Static files collected successfully")
        return True
    print_error(f"Static file collection failed with exit code {code}")
    if stderr:
        print(stderr[:1500])
    return False


def compile_messages_docker(project_dir: Path) -> bool:
    print_info("Compiling translation messages (Docker)...")
    code, stdout, stderr = run_mcc_docker_manage(
        project_dir,
        "compilemessages",
        "--locale",
        "de",
        "--locale",
        "en",
        timeout=300,
    )
    if code == 0:
        print_success("Translation messages compiled in container")
        return True
    if "no Django translation files found" in (stderr or "").lower():
        print_warning("No translation files to compile (non-critical)")
        return True
    err = (stderr or "") + (stdout or "")
    if "msgfmt" in err.lower() or "gettext" in err.lower():
        print_warning("msgfmt missing in web image — using .mo files baked into the image/archive")
        return True
    print_warning(f"compilemessages had issues: {stderr or stdout}")
    return True


def ensure_media_directories_docker(project_dir: Path) -> bool:
    shell_cmd = (
        "from pathlib import Path; from django.conf import settings; "
        "media_root = Path(settings.MEDIA_ROOT); "
        "required_dirs = ['firmware', 'group_logos', 'player_avatars', 'tracks']; "
        "created = []; "
        "[(dir_path.mkdir(parents=True, exist_ok=True), created.append(subdir)) "
        "for subdir in required_dirs "
        "for dir_path in [media_root / subdir] if not dir_path.exists()]; "
        "print('CREATED:' + ','.join(created) if created else 'EXISTS')"
    )
    code, stdout, stderr = run_mcc_docker_manage(
        project_dir, "shell", "-c", shell_cmd, timeout=120
    )
    if code != 0:
        print_warning(f"Could not ensure media directories: {stderr or stdout}")
        return True
    if "CREATED:" in stdout:
        created = stdout.split("CREATED:", 1)[1].strip()
        print_success(f"Created media directories: {created}")
    else:
        print_info("Media directories already exist")
    return True


def validate_deployment_docker(project_dir: Path) -> bool:
    print_info("Validating deployment (Docker)...")
    # One-liner only: ``with`` is invalid in ``shell -c`` (Python 3.11+).
    shell_cmd = (
        "from pathlib import Path; "
        "from django.conf import settings; "
        "from django.db import connection; "
        "cur = connection.cursor(); cur.execute('SELECT 1'); cur.close(); "
        "sr = Path(settings.STATIC_ROOT); "
        "print('STATIC_OK:' + str(sr) if sr.exists() else 'STATIC_MISSING:' + str(sr)); "
        "print('DB_OK')"
    )
    code, stdout, stderr = run_mcc_docker_manage(
        project_dir, "shell", "-c", shell_cmd, timeout=120
    )
    if code != 0:
        print_error(f"Deployment validation failed: {stderr or stdout}")
        return False
    if "DB_OK" in stdout:
        print_success("Database connection validated")
    if "STATIC_OK:" in stdout:
        static_path = stdout.split("STATIC_OK:", 1)[1].strip().splitlines()[0]
        print_success(f"Static files directory exists: {static_path}")
    elif "STATIC_MISSING:" in stdout:
        static_path = stdout.split("STATIC_MISSING:", 1)[1].strip().splitlines()[0]
        print_warning(f"Static files directory not found: {static_path}")
    return True


def deploy_docker_application(
    project_dir: Path, *, build: bool = False, images_already_built: bool = False
) -> bool:
    """Build (optional), bring stack up, restart web/asgi workers."""
    if build and not images_already_built:
        print_info("Building Docker images...")
        if not run_mcc_docker_sh(project_dir, "build", timeout=1800):
            print_warning("Docker build failed — continuing with start/restart")
    if not run_mcc_docker_sh(project_dir, "start", timeout=600):
        return False
    return run_mcc_docker_sh(project_dir, "restart", timeout=300)


def restart_luanti_game_server(project_dir: Path) -> bool:
    """Restart the host Luanti game server (picks up mod deploy)."""
    script = project_dir / "scripts" / "luanti_server.sh"
    if not script.is_file():
        print_warning(f"Luanti server script missing: {script}")
        return True
    print_info("Restarting Luanti game server...")
    try:
        result = subprocess.run(
            ["bash", str(script), "restart"],
            cwd=project_dir,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if result.stdout.strip():
            _emit_subprocess_tail(result.stdout, max_lines=20)
        if result.returncode == 0:
            print_success("Luanti game server restarted")
            return True
        print_warning(f"luanti_server.sh restart failed (exit {result.returncode})")
        if result.stderr.strip():
            _emit_subprocess_tail(result.stderr, max_lines=15)
        return False
    except subprocess.TimeoutExpired:
        print_warning("luanti_server.sh restart timed out")
        return False
    except Exception as exc:
        print_warning(f"luanti_server.sh restart error: {exc}")
        return False


def collect_static_files(project_dir: Path, clear: bool = False, python_exe: Optional[str] = None) -> bool:
    """
    Collect static files using Django's collectstatic command.
    
    Args:
        project_dir: Project root directory
        clear: If True, clear existing files before collecting
        python_exe: Python executable to use
    
    Returns:
        True if collection succeeded, False otherwise
    """
    print_info("Collecting static files...")
    
    try:
        if python_exe is None:
            python_exe = get_python_executable(project_dir)
        
        command = [python_exe, 'manage.py', 'collectstatic', '--noinput']
        if clear:
            command.append('--clear')
        
        exit_code, stdout, stderr = run_command(
            command,
            cwd=project_dir,
            check=False,
            capture_output=True
        )
        
        if exit_code == 0:
            print_success("Static files collected successfully")
            return True
        else:
            print_error(f"Static file collection failed with exit code {exit_code}")
            if stderr:
                print(stderr)
            return False
    except Exception as e:
        print_error(f"Error collecting static files: {e}")
        return False


def compile_messages(project_dir: Path, python_exe: Optional[str] = None) -> bool:
    """
    Verify that pre-compiled translation messages from archive are present.
    If .mo files are missing, compile them as fallback.
    
    Note: .mo files are part of the software and remain in CODE_DIR/locale/,
    they are NOT copied to DATA_DIR. This ensures consistency between dev and production.
    
    Args:
        project_dir: Project root directory
        python_exe: Python executable to use
    
    Returns:
        True if messages are available, False otherwise
    """
    print_info("Verifying translation messages...")
    
    try:
        if python_exe is None:
            python_exe = get_python_executable(project_dir)
        
        # Locale directory is in the code directory (part of software)
        locale_dir = project_dir / 'locale'
        
        # Check if pre-compiled .mo files exist in archive
        mo_files_found = 0
        needs_compilation = False
        
        for locale_name in ['de', 'en']:
            mo_file = locale_dir / locale_name / 'LC_MESSAGES' / 'django.mo'
            if mo_file.exists():
                mo_files_found += 1
                print_info(f"Pre-compiled .mo file found: {mo_file}")
            else:
                needs_compilation = True
                print_warning(f"Pre-compiled .mo file not found: {mo_file}, will compile as fallback")
        
        if mo_files_found > 0:
            print_success(f"Translation messages verified ({mo_files_found} files from archive)")
        
        # Fallback: Compile if .mo files are missing
        if needs_compilation:
            print_info("Compiling missing translation messages (fallback)...")
            exit_code, stdout, stderr = run_command(
                [python_exe, 'manage.py', 'compilemessages', '--locale', 'de', '--locale', 'en'],
                cwd=project_dir,
                check=False,
                capture_output=True
            )
            
            if exit_code == 0:
                print_success("Missing translation messages compiled successfully")
            else:
                if "no Django translation files found" in stderr.lower():
                    print_warning("No translation files found (this is OK if not using i18n)")
                else:
                    print_warning(f"Translation compilation had issues: {stderr}")
        
        return True  # Not critical, continue anyway
    except Exception as e:
        print_warning(f"Error verifying messages (non-critical): {e}")
        return True  # Not critical, continue anyway


def ensure_media_directories(project_dir: Path, python_exe: Optional[str] = None) -> bool:
    """
    Ensure required media directories exist.
    
    Args:
        project_dir: Project root directory
        python_exe: Python executable to use
    
    Returns:
        True if directories were created/verified, False otherwise
    """
    try:
        if python_exe is None:
            python_exe = get_python_executable(project_dir)
        
        # Use Python to ensure media directories
        # Clear sys.path to avoid conflicts with old installations
        ensure_script = f"""
import os
import sys
from pathlib import Path
{django_subprocess_sys_path_snippet(project_dir)}
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()
from django.conf import settings
media_root = Path(settings.MEDIA_ROOT)
required_dirs = ['firmware', 'group_logos', 'player_avatars', 'tracks']
created_dirs = []
for subdir in required_dirs:
    dir_path = media_root / subdir
    if not dir_path.exists():
        dir_path.mkdir(parents=True, exist_ok=True)
        created_dirs.append(subdir)
if created_dirs:
    print('CREATED:' + ','.join(created_dirs))
else:
    print('EXISTS')
"""
        exit_code, stdout, stderr = run_command(
            [python_exe, '-c', ensure_script],
            cwd=project_dir,
            check=False,
            capture_output=True
        )
        
        if exit_code == 0:
            if 'CREATED:' in stdout:
                created = stdout.split('CREATED:')[1].strip()
                print_success(f"Created media directories: {created}")
            else:
                print_info("Media directories already exist")
            return True
        else:
            print_warning(f"Could not ensure media directories: {stderr}")
            return True  # Non-critical, continue anyway
    except Exception as e:
        print_warning(f"Could not ensure media directories: {e}")
        return True  # Non-critical, continue anyway


def validate_deployment(project_dir: Path, python_exe: Optional[str] = None) -> bool:
    """
    Run basic validation checks after deployment.
    
    Args:
        project_dir: Project root directory
        python_exe: Python executable to use
    
    Returns:
        True if validation passed, False otherwise
    """
    print_info("Validating deployment...")
    
    try:
        if python_exe is None:
            python_exe = get_python_executable(project_dir)
        
        # Use Python to validate deployment
        # Clear sys.path to avoid conflicts with old installations
        validate_script = f"""
import os
import sys
from pathlib import Path
{django_subprocess_sys_path_snippet(project_dir)}
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()
from django.conf import settings
from django.db import connection
with connection.cursor() as cursor:
    cursor.execute("SELECT 1")
static_root = Path(settings.STATIC_ROOT)
if static_root.exists():
    print('STATIC_OK:' + str(static_root))
else:
    print('STATIC_MISSING:' + str(static_root))
print('DB_OK')
"""
        exit_code, stdout, stderr = run_command(
            [python_exe, '-c', validate_script],
            cwd=project_dir,
            check=False,
            capture_output=True
        )
        
        if exit_code == 0:
            if 'DB_OK' in stdout:
                print_success("Database connection validated")
            
            if 'STATIC_OK:' in stdout:
                static_path = stdout.split('STATIC_OK:')[1].strip()
                print_success(f"Static files directory exists: {static_path}")
            elif 'STATIC_MISSING:' in stdout:
                static_path = stdout.split('STATIC_MISSING:')[1].strip()
                print_warning(f"Static files directory not found: {static_path}")
            
            return True
        else:
            print_error(f"Deployment validation failed: {stderr}")
            return False
    except Exception as e:
        print_error(f"Deployment validation failed: {e}")
        return False


def deploy(
    project_dir: Path,
    skip_backup: bool = False,
    skip_static: bool = False,
    skip_compilemessages: bool = False,
    clear_static: bool = False,
    fake_initial: bool = False,
    skip_luanti_mods: bool = False,
    skip_luanti_mod_sync: bool = False,
    skip_pip_install: bool = False,
    skip_docker: bool = False,
    docker_build: bool = False,
    skip_luanti_server_restart: bool = False,
) -> bool:
    """
    Main deployment function.
    
    Args:
        project_dir: Project root directory
        skip_backup: Skip database backup
        skip_static: Skip static file collection
        skip_compilemessages: Skip message compilation
        clear_static: Clear static files before collecting
        fake_initial: Fake initial migrations
    
    Returns:
        True if deployment succeeded, False otherwise
    """
    project_dir = Path(project_dir).resolve()
    
    if not project_dir.exists():
        print_error(f"Project directory does not exist: {project_dir}")
        return False
    
    print(f"\n{Colors.BOLD}=== MCC-Web Production Deployment ==={Colors.RESET}\n")
    print_info(f"Project directory: {project_dir}")

    use_docker = docker_deploy_enabled(project_dir) and not skip_docker
    manage_in_docker = use_docker and docker_manage_via_container(project_dir)
    docker_images_built = False
    if skip_docker:
        print_info("Docker steps disabled (--skip-docker)")
    elif manage_in_docker:
        print_info(
            "Runtime: Docker Compose; Django DB/static via mcc-docker.sh manage "
            "(MCC Postgres not on host 127.0.0.1)"
        )
    elif use_docker:
        print_info("Runtime: Docker Compose (scripts/mcc-docker.sh)")
    else:
        print_info(
            "Runtime: host (no docker-compose.yml or docker CLI); "
            "restart app manually via scripts/mcc-web.sh"
        )

    total = DEPLOY_STEP_COUNT

    # Find Python executable early
    print_info("Searching for Python executable...")
    try:
        python_exe = get_python_executable(project_dir, verbose=True)
        print_info(f"✓ Using Python executable: {python_exe}")
        
        # Verify it's actually executable
        if not Path(python_exe).exists() and python_exe not in ['python', 'python3']:
            print_error(f"Python executable not found: {python_exe}")
            return False
    except RuntimeError as e:
        print_error(str(e))
        return False
    
    # Step 1: Python dependencies (psycopg, redis, …)
    print_step(1, total, "Installing Python dependencies")
    if not skip_pip_install:
        if not install_python_dependencies(project_dir, python_exe):
            print_error("Dependency install failed — fix pip output above and retry")
            return False
    else:
        print_info("Skipping pip install (--skip-pip-install)")

    # Step 2: Check Django environment
    print_step(2, total, "Checking Django environment")
    if not check_django_environment(project_dir, python_exe=python_exe):
        print_error("\n" + "="*60)
        print_error("Django environment check failed!")
        print_error("="*60)
        print_info(f"Python executable used: {python_exe}")
        print_info(f"Project directory: {project_dir}")
        venv_path = project_dir / 'venv'
        if venv_path.exists():
            print_warning(f"Virtual environment directory exists: {venv_path}")
            print_warning("But Django is not installed in it.")
            print_info("To fix this, run:")
            print_info(f"  cd {project_dir}")
            print_info(f"  source venv/bin/activate")
            print_info(f"  pip install -r requirements.txt")
        else:
            print_warning(f"Virtual environment not found at: {venv_path}")
            print_info("To create it, run:")
            print_info(f"  cd {project_dir}")
            print_info(f"  python3 -m venv venv")
            print_info(f"  source venv/bin/activate")
            print_info(f"  pip install -r requirements.txt")
        return False

    # Step 3: Docker infrastructure (before DB backup / migrate)
    print_step(3, total, "Docker infrastructure (PostgreSQL / Redis)")
    if use_docker:
        if not ensure_docker_infra(project_dir):
            print_error("Docker infrastructure failed — cannot reach PostgreSQL for migrations")
            return False
        if manage_in_docker:
            print_info("Building web/asgi images before migrate (code from image, no bind-mount)...")
            if not run_mcc_docker_sh(project_dir, "build", timeout=1800):
                print_error("Docker build failed before migrate — fix build output and retry")
                return False
            docker_images_built = True
    else:
        print_info("Skipped (host runtime or --skip-docker)")

    # Step 4: Database backup
    print_step(4, total, "Database backup")
    if manage_in_docker:
        db_exists = check_database_exists_docker(project_dir)
    else:
        db_exists = check_database_exists(project_dir, python_exe=python_exe)
    
    if db_exists and not skip_backup:
        try:
            if manage_in_docker:
                backup_ok = backup_database_docker(project_dir)
                if not backup_ok:
                    print_warning("Backup failed, but continuing...")
            else:
                backup_path = backup_database(project_dir, python_exe=python_exe)
                if backup_path is None and db_exists:
                    print_warning("Backup failed, but continuing...")
        except Exception as e:
            print_warning(f"Could not create backup: {e}")
            response = input("Continue without backup? (yes/no): ")
            if response.lower() != 'yes':
                print_error("Deployment aborted by user")
                return False
    elif skip_backup:
        print_info("Skipping backup (--skip-backup flag)")
    else:
        print_info("No existing database - initial deployment")
    
    # Step 5: Run migrations
    print_step(5, total, "Running database migrations")
    if manage_in_docker:
        if not run_migrations_docker(project_dir, fake_initial=fake_initial):
            print_error("Migration failed - deployment aborted")
            return False
        sync_preset_auth_groups_docker(project_dir)
    else:
        if not run_migrations(project_dir, fake_initial=fake_initial, python_exe=python_exe):
            print_error("Migration failed - deployment aborted")
            return False
        sync_preset_auth_groups(project_dir, python_exe=python_exe)

    # Step 6: Collect static files
    print_step(6, total, "Collecting static files")
    if not skip_static:
        if manage_in_docker:
            ok_static = collect_static_files_docker(project_dir, clear=clear_static)
        else:
            ok_static = collect_static_files(
                project_dir, clear=clear_static, python_exe=python_exe
            )
        if not ok_static:
            print_error("Static file collection failed - deployment aborted")
            return False
    else:
        print_info("Skipping static file collection (--skip-static flag)")
    
    # Step 7: Ensure media directories
    print_step(7, total, "Ensuring media directories")
    if manage_in_docker:
        ensure_media_directories_docker(project_dir)
    else:
        ensure_media_directories(project_dir, python_exe=python_exe)

    # Step 8: Compile messages
    print_step(8, total, "Compiling translation messages")
    if not skip_compilemessages:
        if manage_in_docker:
            compile_messages_docker(project_dir)
        else:
            compile_messages(project_dir, python_exe=python_exe)
    else:
        print_info("Skipping message compilation (--skip-compilemessages flag)")
    
    # Step 9–10: Luanti mods — files to mcc-web/luanti_mod, symlinks in game mods dir
    print_step(9, total, "Syncing Luanti mod files from NAS dev")
    if skip_luanti_mods or skip_luanti_mod_sync:
        print_info("Skipping Luanti mod file sync")
    else:
        sync_luanti_mod(project_dir)  # non-critical

    print_step(10, total, "Linking Luanti mods (game symlinks)")
    if skip_luanti_mods:
        print_info("Skipping Luanti mod symlinks (--skip-luanti-mods flag)")
    else:
        link_luanti_mods(project_dir)  # non-critical
        apply_luanti_game_mod_overlays(project_dir)  # non-critical

    # Step 11: Docker application workers
    print_step(11, total, "Docker application (Gunicorn / ASGI)")
    if use_docker:
        need_build = docker_build and not docker_images_built
        if not deploy_docker_application(
            project_dir, build=need_build, images_already_built=docker_images_built
        ):
            print_error("Docker application start/restart failed")
            return False
    else:
        print_info("Run manually: ./scripts/mcc-web.sh restart (or start)")

    # Step 12: Luanti game server on host
    print_step(12, total, "Luanti game server restart")
    if skip_luanti_mods or skip_luanti_server_restart:
        print_info("Skipped (--skip-luanti-mods or --skip-luanti-server-restart)")
    else:
        restart_luanti_game_server(project_dir)  # non-critical

    # Step 13: Validate deployment
    print_step(13, total, "Validating deployment")
    if manage_in_docker:
        valid = validate_deployment_docker(project_dir)
    else:
        valid = validate_deployment(project_dir, python_exe=python_exe)
    if not valid:
        print_warning("Validation had issues, but deployment completed")

    print(f"\n{Colors.GREEN}{Colors.BOLD}=== Deployment completed successfully! ==={Colors.RESET}\n")

    # Print summary
    print(f"{Colors.BOLD}Summary:{Colors.RESET}")
    print(f"  - Database: {'Migrated' if db_exists else 'Initialized'}")
    if use_docker:
        print("  - Docker: postgres/redis + web/asgi (mcc-docker.sh)")
    if not skip_static:
        print(f"  - Static files: Collected")
    if not skip_compilemessages:
        print(f"  - Translations: Compiled")
    if not skip_luanti_mods:
        print(f"  - Luanti mods: Files in {project_dir / 'luanti_mod'}; symlinks in game mods dir")
    if not skip_luanti_mods and not skip_luanti_server_restart:
        print("  - Luanti server: restart attempted")
    
    return True


def main() -> int:
    """Main entry point for the script."""
    parser = argparse.ArgumentParser(
        description='Deploy MCC-Web application to production',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Full deployment after unpacking the release tarball (Docker + Luanti)
  cd /data/appl/mcc/mcc-web
  /data/appl/mcc/venv/bin/python utils/deploy_production.py

  # Production image rebuild (no dev bind-mount; e.g. cbm-srv1)
  /data/appl/mcc/venv/bin/python utils/deploy_production.py --docker-build

  # Host-only legacy (no Docker steps)
  python utils/deploy_production.py --skip-docker

  # Skip backup (not recommended)
  python utils/deploy_production.py --skip-backup
        """
    )
    
    parser.add_argument(
        '--project-dir',
        type=str,
        default=None,
        help='Project root directory (default: auto-detect from script location)'
    )
    
    parser.add_argument(
        '--skip-backup',
        action='store_true',
        help='Skip database backup (not recommended for production)'
    )
    
    parser.add_argument(
        '--skip-static',
        action='store_true',
        help='Skip static file collection'
    )
    
    parser.add_argument(
        '--skip-compilemessages',
        action='store_true',
        help='Skip translation message compilation'
    )
    
    parser.add_argument(
        '--clear-static',
        action='store_true',
        help='Clear existing static files before collecting'
    )
    
    parser.add_argument(
        '--fake-initial',
        action='store_true',
        help='Mark initial migrations as applied without running them'
    )

    parser.add_argument(
        '--skip-luanti-mods',
        action='store_true',
        help='Skip Luanti mod sync and symlinks under games/mycyclingcity/mods',
    )

    parser.add_argument(
        '--skip-luanti-mod-sync',
        action='store_true',
        help='Skip rsync of luanti_mod from NAS dev (still link symlinks unless --skip-luanti-mods)',
    )

    parser.add_argument(
        '--skip-pip-install',
        action='store_true',
        help='Skip pip install -r requirements.txt',
    )

    parser.add_argument(
        '--skip-docker',
        action='store_true',
        help='Skip Docker infrastructure and mcc-docker.sh start/restart (host Gunicorn only)',
    )

    parser.add_argument(
        '--docker-build',
        action='store_true',
        help='Run mcc-docker.sh build before start/restart (required on prod without code bind-mount)',
    )

    parser.add_argument(
        '--skip-luanti-server-restart',
        action='store_true',
        help='Skip scripts/luanti_server.sh restart after mod deploy',
    )

    args = parser.parse_args()
    
    # Default to project root
    if args.project_dir:
        project_dir = Path(args.project_dir).resolve()
    else:
        # Try to use current working directory first (for production deployments)
        # If we're in a project directory with manage.py, use it
        cwd = Path.cwd().resolve()
        if (cwd / 'manage.py').exists():
            project_dir = cwd
            print_info(f"Using current working directory as project directory: {project_dir}")
        else:
            # Fallback to parent of script location (for development)
            # But resolve symlinks to get actual location
            script_path = Path(__file__).resolve()
            project_dir = script_path.parent.parent
            print_info(f"Using script location as project directory: {project_dir}")
    
    try:
        success = deploy(
            project_dir=project_dir,
            skip_backup=args.skip_backup,
            skip_static=args.skip_static,
            skip_compilemessages=args.skip_compilemessages,
            clear_static=args.clear_static,
            fake_initial=args.fake_initial,
            skip_luanti_mods=args.skip_luanti_mods,
            skip_luanti_mod_sync=args.skip_luanti_mod_sync,
            skip_pip_install=args.skip_pip_install,
            skip_docker=args.skip_docker,
            docker_build=args.docker_build,
            skip_luanti_server_restart=args.skip_luanti_server_restart,
        )
        return 0 if success else 1
    except KeyboardInterrupt:
        print_error("\nDeployment interrupted by user")
        return 1
    except Exception as e:
        print_error(f"Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        return 1


if __name__ == '__main__':
    sys.exit(main())

