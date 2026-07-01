"""
Code Analysis System — CLI entry point.

Usage:
  code-analysis gui      [--host 127.0.0.1] [--port 9595]
  code-analysis explore  --ir <file> [--local <file>] [--port 9696]
  code-analysis generate --project <dir> [--backend treesitter|compiler] [--output <file>]
  code-analysis serve    --ir <file> [--host 127.0.0.1] [--port 9595]
  code-analysis verify   [--project <dir>]
"""

import sys
from pathlib import Path

# Ensure the project root is on sys.path so imports work both
# in development and when packaged by PyInstaller
_PROJECT_ROOT = Path(__file__).resolve().parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def cmd_generate():
    """Run IR generation pipeline."""
    # Import here so PyInstaller can trace the dependency
    from ir_generator import main as gen_main
    # Forward all remaining args
    sys.argv = [sys.argv[0]] + sys.argv[2:]  # skip "code-analysis generate"
    gen_main()


def cmd_gui():
    """Launch web-based GUI for analysis (browser)."""
    from mcp.gui_server import start_gui
    args = sys.argv[2:]
    host = "127.0.0.1"
    port = 9595
    for i, a in enumerate(args):
        if a == "--host" and i+1 < len(args):
            host = args[i+1]
        elif a == "--port" and i+1 < len(args):
            port = int(args[i+1])
    start_gui(host, port)


def cmd_explore():
    """Explore an existing IR file with interactive visualizations."""
    from mcp.ir_explorer import start_explorer
    args = sys.argv[2:]
    ir_file = None
    local_file = None
    port = 9696
    for i, a in enumerate(args):
        if a == "--ir" and i+1 < len(args):
            ir_file = args[i+1]
        elif a == "--local" and i+1 < len(args):
            local_file = args[i+1]
        elif a == "--port" and i+1 < len(args):
            port = int(args[i+1])
    if not ir_file:
        print("Usage: code-analysis explore --ir <file> [--local <file>]")
        sys.exit(1)
    start_explorer(ir_file, local_file, port=port)


def cmd_serve():
    """Start MCP server for LLM interaction."""
    from mcp.server import main as serve_main
    sys.argv = [sys.argv[0]] + sys.argv[2:]
    serve_main()


def cmd_verify():
    """Run end-to-end verification."""
    import subprocess
    verify_script = _PROJECT_ROOT / "verify.py"
    result = subprocess.run(
        [sys.executable, str(verify_script)],
        cwd=str(_PROJECT_ROOT),
    )
    sys.exit(result.returncode)


COMMANDS = {
    "gui": cmd_gui,
    "explore": cmd_explore,
    "generate": cmd_generate,
    "serve": cmd_serve,
    "verify": cmd_verify,
}


def main():
    # 双击启动 → 自动开 GUI
    if len(sys.argv) < 2:
        print("No command specified, launching GUI...")
        print("Use --help for CLI usage.\n")
        cmd_gui()
        return

    if sys.argv[1] not in COMMANDS:
        print(f"Unknown command: {sys.argv[1]}")
        print("Available: " + ", ".join(COMMANDS.keys()))
        print("No arguments = launch GUI\n")
        # 如果是交互式终端, 给出选择; 否则直接开 GUI
        if not sys.stdin.isatty():
            print("(non-interactive terminal — launching GUI)")
            cmd_gui()
        else:
            input("Press Enter to launch GUI, or Ctrl+C to exit...")
            cmd_gui()
        return

    cmd = sys.argv[1]
    COMMANDS[cmd]()


if __name__ == "__main__":
    main()
