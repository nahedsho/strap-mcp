# Contributing

Thanks for helping. A few rules keep this project safe to publish and use.

## Hard rules

1. **No licence circumvention, ever.** Never read, write or reason about licence
   or protection files, the registry, or ATIR's licence components. Tools that run
   ATIR programs require a *declaration* (`STRAP_MCP_LICENCE` /
   `atir_confirm_licence`) and never verify it. `tests/test_licence.py` enforces
   part of this; do not weaken it.
2. **No decompiling.** Do not disassemble, decompile, debug, hook or patch ATIR
   executables or DLLs. Undocumented data formats are out of scope for now
   (pending a licence-terms review); please open an issue before working on them.
3. **No ATIR files in the repository** — help files, demo models, templates or
   your project saves. Tests build synthetic files; checks against real files are
   opt-in via `STRAP_DEMO_DIR` / `STRAP_MCP_DXF_DIR`.
4. **No GUI automation.** Everything goes through documented files and STBatch.
5. **Don't guess formats.** A field is implemented only after two independent
   confirmations. Readers before writers; writers must reproduce samples
   byte-for-byte.

## Workflow

```bash
pip install -e ".[dxf,dev]"
pytest
```

- Every tool honours `STRAP_MCP_READ_ONLY` / `STRAP_MCP_DRY_RUN`.
- Every file path from a tool argument goes through `licence.guard_path`.
- Write files with an explicit encoding (`latin-1` for ATIR text formats;
  `utf-8` for our own) and never use `str.splitlines()` on ATIR files (byte 0x85
  occurs in real files).
- Cite the help topic (or the demo evidence) in the docstring of every format
  rule you implement.

## Most wanted

- Run `strap_verify_install` on a licensed/trial STRAP and share
  `verification_report.json` (it contains only our test model).
- Slab meshing for `autostrap_convert`.
