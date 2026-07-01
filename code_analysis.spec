# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for Code Analysis System.
Produces a single-directory bundle at dist/code_analysis/.
"""

from pathlib import Path

_PROJECT = Path(SPECPATH)  # directory containing this .spec file

a = Analysis(
    [str(_PROJECT / 'main.py')],
    pathex=[str(_PROJECT)],
    binaries=[],
    datas=[
        # Config files
        (str(_PROJECT / 'config.yaml'), '.'),
        (str(_PROJECT / 'config' / 'privacy_rules.yaml'), 'config'),
        # Main script (needed at runtime by GUI)
        (str(_PROJECT / 'ir_generator.py'), '.'),
    ],
    hiddenimports=[
        # tree-sitter native bindings
        'tree_sitter',
        'tree_sitter._binding',
        'tree_sitter_cpp',
        'tree_sitter_cpp._binding',
        # Project modules (PyInstaller may miss these)
        'ir_schema',
        'ir_schema.models',
        'ir_schema.validator',
        'parsers',
        'parsers.cpp_qt_parser',
        'parsers.treesitter_base',
        'parsers.qt_patterns',
        'parsers.clang_symbol_table',
        'parsers.compiler_sym_extractor',
        'deidentifier',
        'deidentifier.deidentifier',
        'mcp',
        'mcp.server',
        'mcp.gui_server',
        'mcp.ir_explorer',
        'llm_local',
        'llm_local.summarizer',
        'utils',
        'utils.file_walker',
        'utils.call_graph',
        'utils.data_flow',
        'utils.header_resolver',
        # Third-party deps
        'loguru',
        'click',
        'rich',
        'tqdm',
        'orjson',
        'pydantic',
        'starlette',
        'uvicorn',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='code-analysis',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

# Also create a directory bundle for easier debugging
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='code-analysis',
)
