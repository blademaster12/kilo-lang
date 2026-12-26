# Tenaxo editor support

This folder holds a small VS Code extension for Tenaxo. It gives `.tnax` files syntax highlighting and basic bracket and comment behaviour.

The grammar covers comments, strings and interpolation, numbers, keywords, types, built in names and function calls.

## Try it in VS Code

1. Open this folder in VS Code.
2. Press `F5`. A second VS Code window opens with the extension loaded.
3. In that window, open any file from `ejemplos` and check the colours.

Editors that read TextMate grammars can use `syntaxes/tenaxo.tmLanguage.json` on its own.

## Live errors (language server)

Version 0.2 also starts the Tenaxo language server (`tools/lsp/tenaxo_lsp.py`): errors as you save, `Format Document`
and the outline of functions, structs and enums. It needs Python 3 and `tenaxo.py`: either open the Tenaxo repository
as the workspace, or set `tenaxo.compilerPath`. Set `tenaxo.languageServer` to `false` to keep only the colours.
The server only runs `tenaxo.py check` and `fmt`; it never runs your program.

## Build the package

    npm install --omit=dev
    npx @vscode/vsce package     # tenaxo-0.2.0.vsix

Install it with `code --install-extension tenaxo-0.2.0.vsix`.
