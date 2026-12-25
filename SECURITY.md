# Security policy

Tenaxo is experimental and **has not been audited by a human security expert**. Don't rely on it as a sandbox for untrusted code.

## Reporting a vulnerability

Please report it privately, not in a public issue: open the **Security** tab of this repository and choose **Report a vulnerability**.

Include a minimal program or steps, the command you ran, and the Tenaxo, `gcc` and Python versions. This is a volunteer project, so there is no guaranteed response time and no bounty.

Only the latest version on `main` gets fixes.

## What counts

- memory corruption in a compiled Tenaxo program
- a program doing I/O without the matching `--allow`, or outside the granted directory
- `check`, `fmt`, `build` or `test` running code or reading files that they shouldn't
- terminal escape sequences or C code injected from a source file
- a small source file that makes the compiler use unbounded time or memory

`run` and `test` execute the program you give them. That is expected.

The full security model, with what is and isn't guaranteed, is in [`SPEC.md`](SPEC.md), section 5 (Spanish).
