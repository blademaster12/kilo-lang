// Copies the language server from the repository into the extension before packaging.
const fs = require("fs");
const path = require("path");
const src = path.join(__dirname, "..", "..", "..", "tools", "lsp", "tenaxo_lsp.py");
fs.mkdirSync(path.join(__dirname, "..", "server"), { recursive: true });
fs.copyFileSync(src, path.join(__dirname, "..", "server", "tenaxo_lsp.py"));
